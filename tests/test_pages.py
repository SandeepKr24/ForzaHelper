"""The server-rendered car pages, game lists and sitemap (pages.py)."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from forzahelper.api import app
from forzahelper.pages import _json_ld

from .conftest import requires_db

CAR = "fh6-jaguar-xj220-1993"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _ld_blocks(html: str) -> list[dict]:
    return [
        json.loads(m)
        for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    ]


def test_json_ld_cannot_close_its_script_tag():
    block = _json_ld({"name": "</script><script>alert(1)</script>"})
    assert block.count("</script>") == 1
    assert json.loads(block.removeprefix('<script type="application/ld+json">').removesuffix("</script>"))[
        "name"
    ] == "</script><script>alert(1)</script>"


@requires_db
def test_car_page(client):
    r = client.get(f"/cars/{CAR}")
    assert r.status_code == 200
    html = r.text
    assert "<h1>1993 Jaguar XJ220</h1>" in html
    assert f'<link rel="canonical" href="https://forzahelper-fh6.vercel.app/cars/{CAR}">' in html
    assert "Forza Horizon 6" in html and "542 hp" in html
    assert f'href="/?car={CAR}"' in html
    # Links to the same car in the other games, and to related cars.
    assert 'href="/cars/fh5-jaguar-xj220-1993"' in html
    assert "Similar A class cars in FH6" in html
    types = {b["@type"] for b in _ld_blocks(html)}
    assert types == {"BreadcrumbList", "Car"}
    assert "s-maxage" in r.headers["cache-control"]


@requires_db
def test_unknown_car_is_404_and_not_indexed(client):
    r = client.get("/cars/fh6-no-such-car-1900")
    assert r.status_code == 404
    assert "noindex" in r.text
    assert "cache-control" not in r.headers


@requires_db
def test_unprefixed_id_redirects_to_current_address(client):
    r = client.get("/cars/jaguar-xj220-1993", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == f"/cars/{CAR}"


@requires_db
def test_game_list_and_index(client):
    r = client.get("/cars/fh5")
    assert r.status_code == 200
    assert "Forza Horizon 5 car list" in r.text
    assert 'href="/cars/fh5-' in r.text
    assert 'href="/cars/fh6-' not in r.text

    r = client.get("/cars")
    assert r.status_code == 200
    for game in ("fh6", "fh5", "fh4"):
        assert f'href="/cars/{game}"' in r.text


@requires_db
def test_sitemap_lists_every_car(client):
    r = client.get("/sitemap.xml")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/xml")
    total = client.get("/api/metadata").json()["car_count"]
    # Home, /cars, three game lists, then one URL per car.
    assert r.text.count("<url>") == total + 5
    assert f"<loc>https://forzahelper-fh6.vercel.app/cars/{CAR}</loc>" in r.text


@requires_db
def test_api_and_frontend_still_served(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/robots.txt").status_code == 200
