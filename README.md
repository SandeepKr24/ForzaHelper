# ForzaHelper

Search and compare 2,347 cars from Forza Horizon 6, 5 and 4, either with filters or by typing what you want in plain English. Built for players who need to find a car that fits a challenge's rules quickly.

[![Live demo](https://img.shields.io/badge/demo-forzahelper--fh6.vercel.app-e8622a)](https://forzahelper-fh6.vercel.app)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776ab)
![FastAPI](https://img.shields.io/badge/FastAPI-PostgreSQL-009688)

- Nearly 100 users in India, the USA, the UK, Japan and Greece (Vercel Web Analytics)
- Response time cut from about 1.2 s to under 200 ms by reducing 14 database round trips to 2
- The language model only fills in a validated filter object; it never writes SQL, and the app works without it

## Demo

Live: **https://forzahelper-fh6.vercel.app**

**Car Finder**

![The Car Finder showing the request "RWD, American or German, 500 hp or more", the filters applied and a list of matching cars](car_finder.png)

**The map**

![The map plotting FH6 cars by value and Performance Index, zoomed in, with the Koenigsegg Agera selected and its figures beside the map](themap.png)

**Race Picks**

![Race Picks showing the top five stock S2 class cars for a drag race in Forza Horizon 6, each with its stats and the reason it was picked](car_picks.png)

## The problem

I take part in Forza Discord challenges such as "a lightweight, realistic Japanese car under 35K credits." The in-game filters are basic and slow to scroll. ForzaHelper puts every car's stock specifications in one database, and the Car Finder turns a request like that into filters and returns matching cars.

## Key features

- **Explorer:** filter on 13 fields across any mix of FH6, FH5 and FH4, sort the table by its columns, and share the result as a link. Start from the filters, a typo-tolerant search, or the sentence at the top of the page ("Show me *Japanese* cars with *rear-wheel drive*..."), where each blank sets a filter.
- **Map:** every car as a dot on any two of power, value, weight, PI and year. Matching cars are lit; zoom in, or drag a box to filter to the cars inside it.
- **Car Finder:** plain-English search with follow-ups. "Around 500 hp" becomes 450–550 hp, and the response says so. In a follow-up, filters carried over from earlier messages are listed under "Kept from your last search", where you can remove them one at a time.
- **Race Picks:** choose Road, Dirt, Cross Country, Drag, Drift or Street and a class, and get the top 5, 10 or 15 stock cars in each selected game, each with a short reason. The link keeps your race and class.
- **Compare:** up to four cars side by side, differences marked.
- **Car details:** specifications, in-game performance stats, upgrade options and the same car in other games.
- **Walkthroughs:** short, skippable guides to the map and Race Picks. "How it works" replays them.
- **Server-rendered car pages** at `/cars/<id>` with a sitemap, for search engines.
- **Imperial and metric units**, light and dark themes.

## Tech stack

Python 3.13, FastAPI, Pydantic, PostgreSQL (Supabase) with psycopg, LangChain, plain HTML/JavaScript frontend, hosted on Vercel.

## How it works

The browser only talks to the API. The model turns a message into a `CarFilters` object, which Pydantic validates. Tolerance rules are applied, then a query builder writes parameterised SQL from whitelisted column names. The Explorer and the map send their filters straight to the same query builder.

```mermaid
flowchart LR
    B[Browser] -->|JSON| API[FastAPI on Vercel]
    API -->|message| X{LLM configured?}
    X -->|yes| L[LLM via LangChain]
    X -->|no, or LLM fails| R[Rule-based extractor]
    L --> V[Pydantic validation]
    R --> V
    V --> T[Tolerance rules]
    T --> Q[Query builder]
    Q -->|parameterised SQL| DB[(PostgreSQL on Supabase)]
```

Race Picks doesn't use the model. Each race type weights the stock stats that matter for it (Road is 40% handling, for example), and every car is scored against the others of its class in the same game. Dirt and Cross Country add a small bonus for AWD; Drift only considers RWD cars and favours those built for drifting. The weights are in [recommend.py](src/forzahelper/recommend.py).

### Interface

The frontend has no build step. The app and the server-rendered car pages share one set of colours, type and spacing in [ui/tokens.css](ui/tokens.css), with a light theme (cream, dark green, lime and magenta) and a dark one. The map is drawn on a canvas by [ui/map.js](ui/map.js), without a charting library.

## Key design decisions

| Decision | Alternative | Trade-off |
| --- | --- | --- |
| The model outputs a filter object, never SQL | Text-to-SQL | Limited to what the filters support, but safe from injection and easy to test |
| Rule-based extractor as fallback | Return an error | Two parsers to maintain, but the Car Finder survives model outages and tests need no API key |
| Store imperial only and calculate metric, mostly in a database view | Store both units | Conversions happen in a few places (view, browser, Car Finder), but there is one source of truth and the source data is imperial anyway |
| Race Picks scores cars with fixed weights | Ask the model for recommendations | The weights are my judgement, but picks are repeatable, explainable and need no API key |
| Race Picks ranks each game separately | One combined list | Longer page, but a class covers a different PI range in FH6 than in FH5 and FH4 |
| The map loads every matching car at once in a compact form | Page through results | One larger response, but the whole roster is only a few thousand short rows |
| Unused fields kept in one JSONB column | A column per spreadsheet header | Not typed or indexed, but three different spreadsheets fit one table |
| Car pages rendered on the server | Single-page app only | Car data rendered in two places, but every car is indexable |
| One FastAPI app on Vercel for API and frontend | Separate frontend host | No CORS, but serverless limits the connection pool and disables prepared statements |

## Results

- **Latency.** Tracing a request with OpenTelemetry showed it made one database round trip per column, 14 in total, each costing about 110 ms of network time against 0.2 ms of database work. Combining them into one query and batching the remaining lookups cut it to 2 round trips, and the response time from about 1.2 s to under 200 ms.
- **Usage.** Nearly 100 users in India, the USA, the UK, Japan and Greece, counted with Vercel Web Analytics.
- **Feedback.** Discord users asked for typed-in values on numeric filters and for a distracting custom cursor to be removed. Both shipped.

## Setup

Prerequisites: [uv](https://docs.astral.sh/uv/), Python 3.13 and a PostgreSQL database (Supabase was used).

```bash
git clone https://github.com/SandeepKr24/ForzaHelper.git
cd ForzaHelper
uv sync
cp .env.example .env    # then fill in the values
```

Load the data in the Supabase SQL editor: run `db/games_schema.sql`, then every `db/fh6_load_*`, `db/fh5_load_*` and `db/fh4_load_*` part, in any order. See [db/database_architecture.md](db/database_architecture.md) for the schema and how the data is built.

Environment variables (see `.env.example`):

- `host`, `port`, `database`, `user`, `password`, or `FH_DATABASE_URL` instead
- `FH_LLM_PROVIDER`, `FH_LLM_MODEL`, `FH_LLM_API_KEY`: leave `FH_LLM_MODEL` empty to use the rule-based extractor
- `FH_ALLOWED_ORIGINS`, `FH_ENVIRONMENT` (optional)

## Usage

```bash
uv run forzahelper    # serves the app at http://127.0.0.1:8000, API docs at /docs
```

```bash
curl -X POST http://127.0.0.1:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "AWD cars around 500 hp under 100k"}'
```

Expected output (shortened; counts change as the data is updated):

```json
{
  "message": "I found 19 cars matching your requirements.",
  "filters": {"price_cr_max": 100000, "horsepower_min": 450, "horsepower_max": 550,
              "horsepower_target": 500, "drivetrain": ["AWD"]},
  "interpretations": ["Around 500 HP was interpreted as 450-550 HP (+/-10%)."],
  "count": 19,
  "game_totals": {"fh6": 8, "fh5": 6, "fh4": 5},
  "results": [{"id": "fh6-bmw-ix-xdrive50-2022", "full_name": "BMW iX xDrive50", "horsepower": 516, "...": "..."}]
}
```

## Tests

```bash
uv run pytest
```

226 tests cover filters, race picks, "around" ranges, follow-ups, malformed model output and SQL injection. Database tests skip without a database. The model is only called on request:

```bash
FH_LIVE_LLM=1 uv run pytest tests/test_llm_live.py -v
```

## Limitations and next steps

- Stock values only; upgrades and tunes aren't reflected, including in Race Picks.
- FH4 has no offroad stat, so its Dirt and Cross Country picks borrow the same car's figure from FH5 or FH6. Cars in neither are left out.
- The data is only as accurate as the community spreadsheets it comes from.
- The source spreadsheets aren't in the repo, so the SQL can't be rebuilt from a clone.
- Car Finder requests wait on the model, so they're slower than filter searches.
- Future work: expanding to other Forza titles.

## Credits

The frontend was designed with Claude Design. The backend, database and all APIs were built by Sandeep Kumar. Car data comes from [ManteoMax's Forza Spreadsheets](https://www.manteomax.com/).

Forza Horizon is a trademark of Microsoft. This is an unofficial fan project, not affiliated with or endorsed by Microsoft or Playground Games.

## License

MIT. See [LICENSE](LICENSE).
