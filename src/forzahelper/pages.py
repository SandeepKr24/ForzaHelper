"""Server-rendered pages for search engines.

The app itself is a single page whose car details open without a URL of their
own, so a search engine could only ever index the homepage. These routes give
every car a real, crawlable page with its specifications in the HTML:

  /cars                  the three games, with links to their car lists
  /cars/{game}           every car in one game, grouped by make
  /cars/{car_id}         one car: specs, performance, upgrades, related cars
  /sitemap.xml           every URL above, for Google Search Console

Each page links into the app (/?car=<id>) for filtering and comparing.
Responses are cached by Vercel's CDN, so crawlers rarely reach the database.

Every value from the database is HTML-escaped (or JSON-encoded inside the
JSON-LD blocks) before it is written into a page.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from html import escape
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .config import Settings, get_settings
from .db import fetch_all
from .games import BY_ID, GAME_IDS, GAMES
from .models import CarResult, OtherGame
from .search import game_counts, get_car

router = APIRouter()

# A day at the CDN, then up to a week of serving the old copy while it
# refreshes. The car data changes a few times a month at most.
_CACHE = "public, max-age=3600, s-maxage=86400, stale-while-revalidate=604800"
_STATS = (
    ("stat_speed", "Speed"),
    ("stat_handling", "Handling"),
    ("stat_acceleration", "Acceleration"),
    ("stat_launch", "Launch"),
    ("stat_braking", "Braking"),
    ("stat_offroad", "Offroad"),
)


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def _e(value: Any) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _num(value: Any, digits: int = 0) -> str | None:
    if value is None:
        return None
    return f"{value:,.{digits}f}"


def _site(settings: Settings) -> str:
    return settings.site_url.rstrip("/")


def _car_title(car: CarResult | OtherGame | dict[str, Any]) -> str:
    fields = car if isinstance(car, dict) else vars(car)
    year, name = fields["year"], fields["full_name"]
    return f"{year} {name}" if year else str(name)


def _json_ld(data: dict[str, Any]) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # "</script>" inside a string must not end the block early.
    text = text.replace("<", "\\u003c")
    return f'<script type="application/ld+json">{text}</script>'


def _breadcrumbs(site: str, items: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "name": name, "item": site + path}
            for i, (name, path) in enumerate(items, start=1)
        ],
    }


# ---------------------------------------------------------------------------
# Page shell
# ---------------------------------------------------------------------------

# Colours, type and spacing come from ui/tokens.css, shared with the app.
_CSS = """
*{box-sizing:border-box}
html,body{overflow-x:clip}
body{margin:0;background:var(--color-paper);color:var(--color-ink);font:16px/1.55 var(--font-body)}
a{color:inherit;text-decoration-color:var(--color-accent-2);text-decoration-thickness:2px;text-underline-offset:.16em}
a:hover{text-decoration-color:currentColor}
:focus-visible{outline:3px solid var(--color-focus);outline-offset:2px}
main,footer>div{max-width:var(--container);margin:0 auto;padding:0 var(--gutter)}
header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0 24px;min-height:72px;padding:8px var(--gutter);border-bottom:2px solid var(--color-ink)}
.brand,h1,h2,h3,.cta,.badge.pi,.games b,.bar b{font-family:var(--font-display);font-weight:800;text-transform:uppercase;letter-spacing:.015em;line-height:1}
.brand{display:flex;align-items:center;gap:.22em;font-size:var(--text-3xl);text-decoration:none}
.logo{width:.9em;height:.9em;fill:none;stroke:currentColor;stroke-width:9}
.logo circle{fill:currentColor;stroke:none}
.logo__needle{stroke-width:7}
.logo__red{stroke:var(--color-accent-2)}
header nav{display:flex;flex-wrap:wrap;gap:0 24px}
header nav a{display:inline-flex;align-items:center;min-height:44px;font-weight:500}
main{padding-top:40px;padding-bottom:96px}
.crumbs{font-size:14px;color:var(--color-muted)}
h1{margin:16px 0 12px;max-width:20ch;font-size:var(--text-poster);overflow-wrap:break-word}
h2{margin:56px 0 12px;font-size:var(--text-2xl);scroll-margin-top:24px}
h2 small{font:400 14px/1 var(--font-body);letter-spacing:0;color:var(--color-muted)}
h3{margin:28px 0 8px;font-size:var(--text-xl)}
.lede{max-width:65ch;margin:12px 0 0}
.badges{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}
.badge{display:inline-flex;align-items:center;min-height:32px;padding:0 10px;border:2px solid var(--color-ink);border-radius:2px;font-size:14px;font-weight:500}
.badge.pi{background:var(--color-ink);color:var(--color-paper);font-size:18px}
.cta{display:inline-flex;align-items:center;min-height:52px;margin-top:24px;padding:0 24px;border:2px solid var(--color-ink);border-radius:2px;box-shadow:var(--shadow-card);background:var(--color-accent);color:var(--color-accent-ink);font-size:20px;text-decoration:none}
.cta:hover{background:var(--color-ink);color:var(--color-paper)}
.cta:active{transform:translate(3px,3px);box-shadow:var(--shadow-press)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:0 48px}
table{width:100%;border-collapse:collapse;border-top:2px solid var(--color-ink)}
th,td{text-align:left;padding:10px 0;border-bottom:1px solid var(--color-accent-2);vertical-align:top}
th{width:45%;color:var(--color-muted);font-weight:400}
td{font-weight:500}
.swaps th,.swaps td{width:auto;padding-right:12px}
.swaps thead th{font-size:14px}
.scroll{position:relative;overflow-x:auto}
.bar{display:flex;align-items:center;gap:12px}
.bar span{position:relative;flex:1;height:12px;border:2px solid var(--color-ink)}
.bar span i{position:absolute;inset:0 auto 0 0;background:var(--color-accent)}
.bar b{min-width:2.5em;text-align:right;font-size:20px}
ul.links{list-style:none;margin:0;padding:0;columns:2 280px;column-gap:48px}
ul.links li{padding:6px 0;break-inside:avoid}
ul.links small{color:var(--color-muted)}
.makes{display:flex;flex-wrap:wrap;gap:4px 16px;margin:24px 0 0}
.games{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:16px;margin-top:32px}
.games a{display:block;padding:24px;border:2px solid var(--color-ink);border-radius:2px;box-shadow:var(--shadow-card);text-decoration:none}
.games a:hover{background:var(--color-accent);color:var(--color-accent-ink)}
.games b{display:block;font-size:var(--text-2xl)}
footer{padding:40px 0;border-top:2px solid var(--color-ink);background:var(--color-foot);color:var(--color-foot-ink);font-size:14px}
footer a{text-decoration-color:currentColor}
"""


def _page(
    *,
    settings: Settings,
    path: str,
    title: str,
    description: str,
    body: str,
    json_ld: Sequence[dict[str, Any]] = (),
    status: int = 200,
    index: bool = True,
) -> HTMLResponse:
    site = _site(settings)
    url = site + path
    robots = "index, follow" if index else "noindex, follow"
    head_ld = "".join(_json_ld(block) for block in json_ld)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title>
<meta name="description" content="{_e(description)}">
<meta name="robots" content="{robots}, noai, noimageai">
<meta name="tdm-reservation" content="1">
<link rel="canonical" href="{_e(url)}">
<meta name="theme-color" content="#f7ead2">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Forza Helper">
<meta property="og:url" content="{_e(url)}">
<meta property="og:title" content="{_e(title)}">
<meta property="og:description" content="{_e(description)}">
<meta property="og:image" content="{site}/og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{_e(title)}">
<meta name="twitter:description" content="{_e(description)}">
<meta name="twitter:image" content="{site}/og-image.png">
<link rel="icon" type="image/png" sizes="32x32" href="/icons/favicon-32.png">
<link rel="icon" type="image/png" sizes="32x32" href="/icons/favicon-32-dark.png" media="(prefers-color-scheme: dark)">
<link rel="icon" type="image/svg+xml" sizes="any" href="/icons/logo.svg">
<link rel="apple-touch-icon" sizes="180x180" href="/icons/apple-touch-icon.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Big+Shoulders+Display:wght@800&family=Golos+Text:wght@400;500&display=swap" rel="stylesheet">
<script>try{{if(localStorage.getItem("fh6-theme")==="dark")document.documentElement.setAttribute("data-theme","dark")}}catch(e){{}}</script>
<link rel="stylesheet" href="/tokens.css">
<style>{_CSS}</style>
{head_ld}
</head>
<body>
<header>
  <a class="brand" href="/"><svg class="logo" viewBox="6 6 52 52" aria-hidden="true"><path d="M17.2 50.8A21 21 0 0 1 43.7 18.6"></path><path class="logo__needle" d="M32 36L44 24"></path><path class="logo__red" d="M48.1 22.5A21 21 0 0 1 46.8 50.8"></path><circle cx="32" cy="36" r="6.5"></circle></svg>Forza Helper</a>
  <nav><a href="/">Explorer</a><a href="/cars">All cars</a><a href="/?view=chat">Car Finder</a></nav>
</header>
<main>
{body}
</main>
<footer><div>
  Car data from <a href="https://www.manteomax.com/" rel="noreferrer">ManteoMax's Forza Spreadsheets</a>.
  Forza Helper is a fan-made site and is not affiliated with Microsoft, Xbox Game Studios or Playground Games.
  Forza and Forza Horizon are trademarks of Microsoft.
</div></footer>
</body>
</html>"""
    response = HTMLResponse(html, status_code=status)
    if status == 200:
        response.headers["Cache-Control"] = _CACHE
    return response


def _not_found(settings: Settings, path: str) -> HTMLResponse:
    body = """<h1>Car not found</h1>
<p class="lede">There is no car at this address. It may have been renamed when the car list was updated.</p>
<a class="cta" href="/cars">Browse all cars</a>"""
    return _page(
        settings=settings,
        path=path,
        title="Car not found | Forza Helper",
        description="This car could not be found.",
        body=body,
        status=404,
        index=False,
    )


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def _game_cars(game: str, settings: Settings) -> list[dict[str, Any]]:
    return fetch_all(
        f"SELECT id, make, model, full_name, year, pi, pi_class"
        f" FROM {settings.cars_relation} WHERE game = %(game)s"
        f" ORDER BY make, model, year",
        {"game": game},
    )


def _similar(car: CarResult, settings: Settings) -> list[dict[str, Any]]:
    """Cars in the same game and class, nearest in PI."""
    if car.pi is None or car.pi_class is None:
        return []
    return fetch_all(
        f"SELECT id, full_name, year, pi, pi_class, horsepower, drivetrain"
        f" FROM {settings.cars_relation}"
        f" WHERE game = %(game)s AND pi_class = %(cls)s AND id <> %(id)s AND pi IS NOT NULL"
        f" ORDER BY abs(pi - %(pi)s), id LIMIT 8",
        {"game": car.game, "cls": car.pi_class, "id": car.id, "pi": car.pi},
    )


def _same_make(car: CarResult, settings: Settings) -> list[dict[str, Any]]:
    return fetch_all(
        f"SELECT id, full_name, year, pi, pi_class FROM {settings.cars_relation}"
        f" WHERE game = %(game)s AND make = %(make)s AND id <> %(id)s"
        f" ORDER BY year DESC NULLS LAST, model LIMIT 12",
        {"game": car.game, "make": car.make, "id": car.id},
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _rows(pairs: list[tuple[str, str | None]]) -> str:
    return "".join(
        f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in pairs if v
    )


def _car_link(row: dict[str, Any], extra: str = "") -> str:
    pi = f" · {row['pi_class']} {row['pi']}" if row.get("pi") is not None else ""
    return (
        f'<li><a href="/cars/{_e(row["id"])}">{_e(_car_title(row))}</a>'
        f" <small>{_e(pi + extra)}</small></li>"
    )


def _links(title: str, items: list[str]) -> str:
    """A headed list of car links, or nothing when there are none."""
    if not items:
        return ""
    return f"<h2>{_e(title)}</h2><ul class='links'>{''.join(items)}</ul>"


def _upgrades(car: CarResult) -> str:
    out: list[str] = []
    swaps = car.engine_swaps or []
    if any(s.name for s in swaps):
        rows = []
        for s in swaps:
            name = (s.name or "") + (" (stock)" if s.stock else "")
            torque = f"{s.torque_lbft:,} lb-ft" if s.torque_lbft else ""
            rows.append(
                "<tr>"
                f"<td>{_e(name)}</td>"
                f"<td>{_e(f'{s.hp:,} hp' if s.hp else '')}</td>"
                f"<td>{_e(torque)}</td>"
                f"<td>{_e(s.aspiration)}</td>"
                f"<td>{_e(f'{s.price_cr:,} CR' if s.price_cr else '')}</td>"
                f"<td>{_e(s.source)}</td>"
                "</tr>"
            )
        out.append(
            "<h3>Engine swaps</h3><div class='scroll'><table class='swaps'><thead><tr>"
            "<th>Engine</th><th>Power</th><th>Torque</th><th>Aspiration</th>"
            "<th>Price</th><th>From</th></tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table></div>"
        )
    elif swaps:
        labels = ", ".join(f"{s.hp:,} hp" for s in swaps if s.hp)
        if labels:
            out.append(f"<h3>Engine swaps</h3><p>{_e(len(swaps))} available ({_e(labels)}).</p>")
    for title, items in (
        ("Aspiration swaps", car.aspiration_swaps),
        ("Body kits", car.body_kits),
        ("Aero &amp; appearance", car.aero_options),
    ):
        if items:
            li = "".join(f"<li>{_e(i)}</li>" for i in items)
            out.append(f"<h3>{title}</h3><ul>{li}</ul>")
    if not out:
        return ""
    return "<h2>Upgrades</h2>" + "".join(out)


def _render_car(car: CarResult, settings: Settings) -> HTMLResponse:
    site = _site(settings)
    game = BY_ID[car.game]
    name = _car_title(car)
    path = f"/cars/{car.id}"

    facts = [
        ("Performance Index", f"{car.pi_class} {car.pi}" if car.pi is not None else None),
        ("Price", f"{car.price_cr:,} CR" if car.price_cr is not None else None),
        ("Power", f"{car.horsepower:,} hp" if car.horsepower is not None else None),
        (
            "Torque",
            f"{car.torque_lbft:,} lb-ft ({_num(car.torque_nm)} Nm)"
            if car.torque_lbft is not None
            else None,
        ),
        (
            "Weight",
            f"{car.weight_lb:,} lb ({_num(car.weight_kg)} kg)"
            if car.weight_lb is not None
            else None,
        ),
        ("Drivetrain", car.drivetrain),
        ("Power to weight", f"{_num(car.hp_per_tonne, 1)} hp per tonne" if car.hp_per_tonne else None),
    ]
    about = [
        ("Make", car.make),
        ("Model", car.model),
        ("Year", str(car.year) if car.year else None),
        ("Country", car.country),
        ("Car type", car.car_type),
        ("Rarity", car.rarity),
        ("How to get it", ", ".join(car.acquisition_methods or []) or None),
    ]

    stats = ""
    stat_rows = [(label, getattr(car, key)) for key, label in _STATS if getattr(car, key) is not None]
    if stat_rows:
        bars = "".join(
            f"<tr><th>{label}</th><td><div class='bar'><span><i style='width:{min(v, 10) * 10:.0f}%'></i></span>"
            f"<b>{v:.1f}</b></div></td></tr>"
            for label, v in stat_rows
        )
        stats = f"<h2>Performance stats</h2><table>{bars}</table><p class='lede'><small>In-game ratings out of 10, stock.</small></p>"

    also = _links(
        "Also in",
        [
            f'<li><a href="/cars/{_e(o.id)}">{_e(_car_title(o))} in {_e(BY_ID[o.game].name)}</a></li>'
            for o in car.also_in
            if o.game in BY_ID
        ],
    )
    similar = _links(
        f"Similar {car.pi_class} class cars in {game.label}",
        [
            _car_link(r, f" · {r['horsepower']:,} hp" if r.get("horsepower") else "")
            for r in _similar(car, settings)
        ],
    )
    more = _links(
        f"More {car.make} cars in {game.label}",
        [_car_link(r) for r in _same_make(car, settings)],
    )

    badges = [f"<span class='badge'>{_e(game.name)}</span>"]
    if car.pi is not None:
        badges.insert(0, f"<span class='badge pi'>{_e(car.pi_class)} {_e(car.pi)}</span>")
    badges += [
        f"<span class='badge'>{_e(extra)}</span>"
        for extra in (car.drivetrain, car.car_type, car.rarity)
        if extra
    ]

    summary_bits = [
        f"{car.horsepower:,} hp" if car.horsepower else None,
        f"{car.torque_lbft:,} lb-ft" if car.torque_lbft else None,
        f"{car.weight_lb:,} lb" if car.weight_lb else None,
        car.drivetrain,
    ]
    summary = ", ".join(b for b in summary_bits if b)
    lede = f"The {name} in {game.name}"
    if car.pi is not None:
        lede += f" is a {car.pi_class} class car with a stock PI of {car.pi}"
    if summary:
        lede += f": {summary}"
    if car.price_cr is not None:
        lede += f". It costs {car.price_cr:,} CR"
    lede += "."

    body = f"""
<div class="crumbs"><a href="/">Home</a> › <a href="/cars">Cars</a> › <a href="/cars/{car.game}">{_e(game.name)}</a> › {_e(name)}</div>
<h1>{_e(name)}</h1>
<div class="badges">{''.join(badges)}</div>
<p class="lede">{_e(lede)}</p>
<a class="cta" href="/?car={_e(car.id)}">Open in Forza Helper to compare</a>
<div class="grid">
  <section><h2>Specifications</h2><table>{_rows(facts)}</table></section>
  <section><h2>About this car</h2><table>{_rows(about)}</table></section>
</div>
{stats}
{_upgrades(car)}
{also}
{similar}
{more}
"""

    description = (
        f"{name} in {game.name}: "
        + (f"PI {car.pi_class} {car.pi}, " if car.pi is not None else "")
        + summary
        + (f", {car.price_cr:,} CR" if car.price_cr is not None else "")
        + ". Stock stats, upgrades, engine swaps and similar cars."
    )
    title = f"{name} – {game.name} Stats, PI & Price | Forza Helper"

    car_ld: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Car",
        "name": name,
        "url": site + path,
        "brand": {"@type": "Brand", "name": car.make},
        "model": car.model,
        "description": description,
    }
    if car.year:
        car_ld["vehicleModelDate"] = str(car.year)
    if car.drivetrain:
        car_ld["driveWheelConfiguration"] = car.drivetrain
    if car.weight_kg:
        car_ld["weight"] = {"@type": "QuantitativeValue", "value": car.weight_kg, "unitCode": "KGM"}
    if car.horsepower:
        car_ld["vehicleEngine"] = {
            "@type": "EngineSpecification",
            "enginePower": {"@type": "QuantitativeValue", "value": car.horsepower, "unitCode": "BHP"},
        }
    crumbs = _breadcrumbs(
        site,
        [("Home", "/"), ("Cars", "/cars"), (game.name, f"/cars/{car.game}"), (name, path)],
    )
    return _page(
        settings=settings,
        path=path,
        title=title,
        description=description,
        body=body,
        json_ld=[crumbs, car_ld],
    )


def _render_game(game_id: str, settings: Settings) -> HTMLResponse:
    site = _site(settings)
    game = BY_ID[game_id]
    rows = _game_cars(game_id, settings)
    by_make: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_make.setdefault(r["make"], []).append(r)

    def anchor(make: str) -> str:
        return "make-" + "".join(ch if ch.isalnum() else "-" for ch in make.lower())

    jump = "".join(f'<a href="#{anchor(m)}">{_e(m)}</a>' for m in by_make)
    sections = "".join(
        f'<h2 id="{anchor(make)}">{_e(make)} <small>({len(cars)})</small></h2>'
        f"<ul class='links'>{''.join(_car_link(c) for c in cars)}</ul>"
        for make, cars in by_make.items()
    )
    others = " · ".join(
        f'<a href="/cars/{g.id}">{_e(g.name)}</a>' for g in GAMES if g.id != game_id
    )
    body = f"""
<div class="crumbs"><a href="/">Home</a> › <a href="/cars">Cars</a> › {_e(game.name)}</div>
<h1>{_e(game.name)} car list</h1>
<p class="lede">All {len(rows):,} cars in {_e(game.name)}, grouped by make, with their stock class and PI.
Open any car for its full specifications, performance stats and upgrades. Other games: {others}.</p>
<a class="cta" href="/?games={game_id}">Filter and sort in the Explorer</a>
<nav class="makes" aria-label="Makes">{jump}</nav>
{sections}
"""
    path = f"/cars/{game_id}"
    return _page(
        settings=settings,
        path=path,
        title=f"{game.name} Car List – All {len(rows):,} Cars with Stats | Forza Helper",
        description=(
            f"Every car in {game.name}: all {len(rows):,} cars by make, with class, PI, "
            "power, weight, price, performance stats and upgrades."
        ),
        body=body,
        json_ld=[_breadcrumbs(site, [("Home", "/"), ("Cars", "/cars"), (game.name, path)])],
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.api_route("/cars", methods=["GET", "HEAD"], include_in_schema=False)
def cars_index() -> HTMLResponse:
    settings = get_settings()
    site = _site(settings)
    counts = game_counts(settings)
    cards = "".join(
        f'<a href="/cars/{g.id}"><b>{_e(g.name)}</b><small>{counts.get(g.id, 0):,} cars</small></a>'
        for g in GAMES
    )
    total = sum(counts.values())
    body = f"""
<div class="crumbs"><a href="/">Home</a> › Cars</div>
<h1>Forza Horizon car lists</h1>
<p class="lede">{total:,} cars across Forza Horizon 6, 5 and 4, with stock specifications,
performance stats and upgrade options for every one. Pick a game to see its full car list.</p>
<div class="games">{cards}</div>
"""
    return _page(
        settings=settings,
        path="/cars",
        title="Forza Horizon 6, 5 & 4 Car Lists | Forza Helper",
        description=(
            f"Full car lists for Forza Horizon 6, 5 and 4: {total:,} cars with class, PI, "
            "power, weight, price, performance stats and upgrades."
        ),
        body=body,
        json_ld=[_breadcrumbs(site, [("Home", "/"), ("Cars", "/cars")])],
    )


@router.api_route("/cars/{car_id}", methods=["GET", "HEAD"], include_in_schema=False)
def car_page(car_id: str) -> Response:
    settings = get_settings()
    if car_id in GAME_IDS:
        return _render_game(car_id, settings)
    if len(car_id) > 120:
        return _not_found(settings, f"/cars/{car_id}")
    car = get_car(car_id, settings)
    if car is None or car.game not in BY_ID:
        return _not_found(settings, f"/cars/{car_id}")
    if car.id != car_id:
        # An old id without its game prefix: send it to the current address.
        return RedirectResponse(f"/cars/{car.id}", status_code=301)
    return _render_car(car, settings)


@router.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
def sitemap() -> Response:
    settings = get_settings()
    site = _site(settings)
    rows = fetch_all(f"SELECT id FROM {settings.cars_relation} ORDER BY game, id")
    paths = ["/", "/cars", *(f"/cars/{g}" for g in GAME_IDS)]
    paths += [f"/cars/{r['id']}" for r in rows]
    urls = "".join(f"<url><loc>{escape(site + p)}</loc></url>" for p in paths)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls}</urlset>"
    )
    return Response(
        xml, media_type="application/xml", headers={"Cache-Control": _CACHE}
    )
