# ForzaHelper

Car search and comparison for Forza Horizon 6, 5 and 4. Browse and filter 2,347 cars (692 in FH6, 902 in FH5, 753 in FH4; I am updating the carlist regularly) on their stock specifications, compare up to four side by side, or describe what you want in plain English and let the Car Finder pick the suggestions for you.

## Features

* **Game selector.** Pick FH6, FH5 and FH4 in any combination from the header. With several selected, each game's cars stay together (FH6, then FH5, then FH4), opening with a header row and marked by a stripe in the game's colour. Turn off "Group by game" to sort every game into one list instead. The choice is kept in the share URL and remembered for the next visit.
* **Explorer.** Filter by make, model, class, PI, drivetrain, country, year, price, power, torque and weight. Every column is sortable, and the view can be shared as a URL. Dropdowns only offer values the selected games have.
* **Car Finder.** Type a request such as "AWD cars around 500 hp under 100k" and it is turned into structured filters. Follow-up messages refine the current search instead of starting over. It searches the selected games; naming a game ("FH5 Japanese cars") switches the selector to it. Explicit ranges such as "450-550 hp", "PI 600-700", "50k-100k CR" or "400-500 lb-ft" are read exactly as written.
* **Compare.** Put up to four cars side by side, from any game. Differences are marked. A car that is in other games offers its other versions with one click.
* **Car detail.** The full specification for a single car. Access by clicking the row. Lists the other games the same car is in. A Performance table on the right shows the in-game stats out of 10: Speed, Handling, Acceleration, Launch, Braking and Offroad (FH4 has no Offroad stat). "Find similar with Car Finder" opens the Car Finder with a new search typed in for the car's drivetrain and its weight, power and torque within 10%, such as "RWD, 1080-1320 kg, 450-550 hp, 540-660 Nm", ready to send or edit. The weight and torque use whichever units are selected. A "Back to" link on the Car Finder returns to the car you started from.
* **Upgrade options.** The car detail page has buttons for the car's Engine Swaps, Aspiration Swaps, Body Kits and Aero & Appearance parts, named the same way in every game. Body Kits are the presets and widebodies from the game's Conversions menu; Aero & Appearance are the separate aero and appearance parts. The Body Kits button only appears for cars that have one. In FH6, each engine swap shows the engine's name, power, torque, aspiration, the aspiration swaps it allows, the conversion's price and the car it comes from, with the car's stock engine listed first. FH4 and FH5 do not name their upgrades, so for those games each one is a plain label saying whether it is available, rather than a button.
* **Car pages.** Every car also has its own page at `/cars/<id>`, such as `/cars/fh6-jaguar-xj220-1993`, built on the server so search engines can index it: specifications, performance stats, upgrades, the same car in the other games, similar cars in its class and more from its make. `/cars/fh6`, `/cars/fh5` and `/cars/fh4` list every car in a game by make, and `/sitemap.xml` lists every page. The car detail view links to the car's page, and a car's page opens it in the app (`/?car=<id>`).
* **Units.** Switch between imperial (Freedom) and Metric without another request to the server. A joke, I do not intend to insult anyone. Imperial and metric are separate columns in the database, not conversions in the browser.
* **Light and dark themes**, and a layout that works on phones (android and ios both).
* **Wheel cursor.** With a mouse, the pointer is a small five-spoke wheel that rolls as it moves, grows over anything clickable and shrinks on click. Text fields keep the normal text cursor. Touch screens and anyone who asks for reduced motion keep the system pointer.
* **About page.** How the data was gathered, the car count for each game read from the database, and links to the sources.

## How it works

The language model interprets requests. PostgreSQL answers them.

```
message -> model extraction -> validation -> tolerance policy
        -> query builder -> PostgreSQL -> ranked results
```

The model never writes SQL, never sees database credentials and never decides which cars match. It turns a message into a validated filter object, and a deterministic query builder turns that into parameterised SQL. Column and sort names come from fixed whitelists, and every user value is a bound parameter.

A few rules the search follows:

* **"Around 450 hp" is a range, not an exact match.** It expands to plus or minus 10%, and the range used is always reported back. A range you type yourself, such as "450-550 hp", is used as written, whatever the model made of it.
* **Vague words get no invented numbers.** "Cheap" or "fast" applies no filter. The response asks what you meant instead.
* **Missing data is excluded, and says so.** A car with no torque figure never matches a torque filter, and the response states how many cars were dropped for that reason.
* **Nothing is silently ignored.** A request the data cannot satisfy, such as a country with no cars, returns no results along with the reason, rather than a list that looks right but is not. If another game does have it, the reason says which.
* **PI is compared within a game.** FH6 moved every class band down by 100 PI, so a PI filter, or a PI sort across mixed games, comes with a note saying so.
* **The game selection is never guessed.** Which games the Car Finder searches comes from the selector, or from games the message names, matched by a fixed pattern. The model cannot change it.
* **No silent relaxation.** An empty search returns alternatives, each changing exactly one constraint, with a threshold the database has confirmed will produce results.
* **Accent-insensitive search.** "Huracan" finds "Huracán".

If no model is configured, or the model fails or returns something invalid, a rule-based extractor takes over. The whole app works without an API key.

## Tech stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.13, FastAPI, Pydantic |
| Database | PostgreSQL on Supabase, accessed with psycopg |
| LLM | Anthropic, through LangChain |
| Frontend | Single-page HTML and JavaScript, served by the backend |
| Hosting | Vercel |

FastAPI serves both the API and the frontend from one deployment, so everything is on a single origin. The browser only talks to the API and never touches the database.

## Getting started

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13.

```bash
uv sync
cp .env.example .env    # fill in the database and model settings
uv run forzahelper      # http://127.0.0.1:8000
```

The app is at <http://127.0.0.1:8000> and interactive API docs are at <http://127.0.0.1:8000/docs>.

### Environment variables

| Variable | Purpose |
| --- | --- |
| `host`, `port`, `database`, `user`, `password` | Supabase Postgres connection |
| `FH_DATABASE_URL` | A single connection URL instead of the five keys above |
| `FH_LLM_PROVIDER`, `FH_LLM_MODEL`, `FH_LLM_API_KEY` | Model for the Car Finder. Leave `FH_LLM_MODEL` empty to use the rule-based extractor |
| `FH_ALLOWED_ORIGINS` | CORS origins, only needed if the frontend is served from somewhere else |
| `FH_ENVIRONMENT` | `development` enables auto-reload |

When deploying, set these in the hosting provider. `.env` is not deployed.

### Database

The car data comes from the three workbooks in [`carlist/`](carlist/). `python tools/build_games_sql.py` turns them into SQL; run the files in the Supabase SQL editor:

| File | Purpose |
| --- | --- |
| `05_games_schema.sql` | Run first. Creates the `games` and `car_entries` tables and the `car_entries_api` view |
| `06_load_fh6_part1.sql` ... `part7` | Loads the FH6 cars |
| `07_load_fh5_part1.sql` ... `part6` | Loads the FH5 cars |
| `08_load_fh4_part1.sql` ... `part5` | Loads the FH4 cars |

Each load is split into parts under 200 KB, because the Supabase SQL editor rejects larger queries. The parts can run in any order, and every file is safe to run again. After a workbook changes, rerun the script and then that game's parts. See [`db/DB_CHANGES.md`](db/DB_CHANGES.md) for what the loader does with the data.

`car_entries` holds one row per car per game. The fields the app uses are columns; every other field in the workbook row is kept in its `extra` JSONB column under the original header. `car_key` is shared by the same car across games. The upgrade lists are columns too, with the same names in every game: `engine_swaps` (JSONB: one object per engine, named from FH6's Engines and EngRef tabs), `aspiration_swaps`, and `body_kits` plus `aero_options`, which the build script splits out of the workbook's single aero and kit column. In each, NULL means the workbook has no entry and an empty list means it says there are none.

The app only reads from `car_entries_api`. Files `01` to `04` built the earlier FH6-only `cars` table and `cars_api` view, which the app no longer uses.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Liveness and database reachability |
| GET | `/api/metadata` | Car counts per game, data sources and tolerance policy |
| GET | `/api/filters` | Available filter values and numeric bounds for the selected games, read from the data |
| GET | `/api/cars` | Paginated browsing with query-parameter filters |
| GET | `/api/cars/{id}` | A single car, with the other games it is in |
| POST | `/api/cars/search` | Structured search |
| POST | `/api/compare` | Side-by-side comparison |
| POST | `/api/chat` | Conversational search for the Car Finder |

Games are chosen with `games` (`?games=fh6&games=fh5` on GET endpoints, `"filters": {"games": ["fh6", "fh5"]}` in request bodies). Leaving it out means every game. Car ids start with the game, as in `fh6-audi-rs-6-2003`; an id without a game prefix, from before the multi-game data, finds the FH6 car.

Errors always have the same shape and never expose internals:

```json
{ "error": { "code": "INVALID_FILTER",
             "message": "filters: horsepower_min cannot be greater than horsepower_max" } }
```

## Tests

```bash
uv run pytest
```

The suite covers exact, range and categorical filters, "around" interpretation, missing data, follow-up messages, no-result recovery, malformed model output, and SQL injection attempts against both the query builder and the live database. Database tests are skipped when no database is configured.

Tests never call the model by default, so they are free and deterministic. To test against the real model:

```bash
FH_LIVE_LLM=1 uv run pytest tests/test_llm_live.py -v
```

## Project layout

```
main.py                 entry point for Vercel
src/forzahelper/
  api.py                routes, error handling, serves the frontend
  config.py             settings
  db.py                 connection pool
  models.py             request and response models
  games.py              the games, and recognising game names in messages
  search.py             query builder
  interpret.py          tolerance rules and no-result alternatives
  chat/
    extraction.py       model and rule-based extractors
    orchestrator.py     one conversational turn
carlist/                the source workbooks, one per game
db/                     SQL to run against the database
tools/build_games_sql.py  builds the db/05 to db/08 files from carlist/
ui/                     the frontend
tests/
```

## Notes on the data

* The car data for all three games comes from [ManteoMax's Forza Spreadsheets](https://www.manteomax.com/), a community resource transcribed from the games. Each game's sheet was loaded into the database with the spelling and naming tidied up and the same field names used for every game. FH4 is no longer on sale and has no official car list online, so its roster comes from the spreadsheet too.
* Stock values only. Upgrades and tunes are not reflected.
* PI class bands are read from the data rather than hard-coded. FH6's bands are 100 PI lower than FH5's and FH4's (class A is 601-700 in FH6, 701-800 before) and FH6 adds class R, so the same car has a lower PI in FH6.
* The year 2554 on the M12S Warthog is correct. It is the Halo car.

## Credits

The frontend was designed with Claude Design. The backend, database, API and search logic were built by Sandeep Kumar. The car data is from [ManteoMax's Forza Spreadsheets](https://www.manteomax.com/).

Forza Horizon is a trademark of Microsoft. This is an unofficial fan project and is not affiliated with or endorsed by Microsoft or Playground Games.
