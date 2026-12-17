# Database architecture

ForzaHelper's car data lives in PostgreSQL 17 on Supabase. This document covers the schema, how the data gets in, how the app reads it, and why it's built this way.

## Overview

| | |
| --- | --- |
| Engine | PostgreSQL 17.6, hosted on Supabase |
| Tables | `games` (3 rows), `car_entries` (2,347 rows) |
| View the app reads | `car_entries_api` |
| Cars | 692 in FH6, 902 in FH5, 753 in FH4; 1,265 distinct cars, 731 of them in more than one game |
| Size | about 7 MB including indexes |
| Source | [ManteoMax's Forza Spreadsheets](https://www.manteomax.com/), one workbook per game |

```mermaid
erDiagram
    games ||--o{ car_entries : "has"
    car_entries }o--o{ car_entries : "same car_key = same car in another game"

    games {
        text id PK "fh6, fh5, fh4"
        text short_name
        text name
        smallint sort_order UK
        text pi_scale "games sharing a scale have comparable PI"
    }
    car_entries {
        text id PK "game + car, e.g. fh6-audi-rs-6-2003"
        text game_id FK
        text car_key "shared across games"
        smallint year
        text make
        text model
        bigint price_cr
        smallint pi
        text pi_class
        integer horsepower
        integer torque_lbft
        integer weight_lb
        text drivetrain
        jsonb engine_swaps
        jsonb extra "every other workbook field"
    }
```

## Tables

### `games`

One row per game. `sort_order` sets the order the app lists games in (FH6, FH5, FH4). `pi_scale` groups games whose PI numbers can be compared: FH6 moved every class band down by 100 PI, so FH6 has its own scale and FH5 and FH4 share one. The app uses it to warn when a PI filter or sort mixes scales.

### `car_entries`

One row per car **per game**. The same car in FH5 and FH6 is two rows, because its price, PI, stats and upgrades differ between games.

| Column group | Columns | Notes |
| --- | --- | --- |
| Identity | `id`, `game_id`, `car_key`, `mm_vin` | `id` is the primary key: the game plus a slug of make, model and year. `car_key` is the same for the same car in every game. `(game_id, make, model, year)` is also unique |
| Description | `year`, `make`, `model`, `nickname`, `country`, `car_type` | |
| Acquisition | `price_cr`, `rarity`, `acquisition_methods` (`text[]`) | e.g. `{Autoshow,Wheelspin}` |
| Performance | `pi`, `pi_class`, `horsepower`, `torque_lbft`, `weight_lb`, `drivetrain` | Stored in imperial units, as the source records them |
| In-game stats | `stat_speed`, `stat_handling`, `stat_acceleration`, `stat_launch`, `stat_braking`, `stat_offroad` (`real`, 1–10) | FH4 has no offroad stat |
| Upgrades | `engine_swaps` (`jsonb`), `aspiration_swaps`, `body_kits`, `aero_options` (`text[]`) | For each, `NULL` means the source has no entry and an empty list means it says there are none |
| Everything else | `extra` (`jsonb`) | Every other field of the source row, under its original header: 0–60 time, top speed, engine, tyres, debut dates and so on |

`engine_swaps` holds one JSON object per engine. FH6 records the engine's name, power, torque, displacement, layout, cylinders, aspiration, allowed aspiration swaps, conversion price and the car it comes from. FH5 and FH4 only record whether a swap exists, so their objects carry less.

Unknown values stay `NULL`. They are never guessed or filled with defaults; for example, a few FH6 DLC cars have no stats yet.

### Indexes

- Primary keys on `games.id` and `car_entries.id`
- The unique constraint on `(game_id, make, model, year)`, and `games.sort_order`
- `car_entries (game_id)`, for filtering by game
- `car_entries (car_key)`, for finding the same car in other games

There are no indexes on the filter columns (price, PI, horsepower and so on). At 2,347 rows a sequential scan takes well under a millisecond, and tracing showed queries spend about 0.2 ms in the database against roughly 110 ms of network time per round trip. Revisit this if the table grows by an order of magnitude.

## The `car_entries_api` view

The backend never reads the tables directly. It reads `car_entries_api`, which joins `car_entries` to `games` and adds the derived fields:

| Column | Derived from |
| --- | --- |
| `game`, `game_label`, `game_order`, `pi_scale` | the `games` row |
| `full_name` | `make` and `model`, joined with a space |
| `torque_nm` | `torque_lbft × 1.35582`, rounded to 0.1 |
| `weight_kg` | `weight_lb × 0.453592`, rounded to 0.1 |
| `hp_per_tonne` | horsepower ÷ (weight in tonnes) |
| `price_per_hp` | price ÷ horsepower |
| `also_in` | a JSON array of this car's rows in the other games, found through `car_key` |

The source data is imperial only, so the metric columns are calculated here rather than stored. The table, the car pages and sorting by torque or weight use these values.

A few conversions happen outside the database, using the same factors:

- **Weight and torque filters.** With metric selected, the browser converts the kg or Nm you enter to lb or lb-ft, and the search runs on `weight_lb` and `torque_lbft`.
- **Slider ranges and Car Finder filters.** These arrive in lb and lb-ft and are converted to kg and Nm for display.
- **Car Finder messages.** The backend's extractor converts kg and Nm in a message to lb and lb-ft before searching.
- **Power-to-weight column.** The browser shows hp/lb or hp/kg, calculated from the row, while sorting by it uses `hp_per_tonne`. All three put the cars in the same order.
- **Engine swap torque.** Engine swaps only store lb-ft, so the browser converts it to Nm.

Every conversion uses the same factors, so the figures agree across the app, apart from rounding.

The view keeps the app independent of the storage layout: columns can be added to the table, or values moved in or out of `extra`, without changing the API, as long as the view's output stays the same.

## How data gets in

```mermaid
flowchart LR
    W[carlist/*.xlsx<br/>one workbook per game] --> S[tools/build_games_sql.py]
    S --> F[db/games_schema.sql<br/>db/fh6_load_part*.sql<br/>db/fh5_load_part*.sql<br/>db/fh4_load_part*.sql]
    F -->|run by hand in the<br/>Supabase SQL editor| DB[(PostgreSQL)]
```

`tools/build_games_sql.py` reads the three workbooks and writes plain SQL files. It never connects to the database: the SQL is read, then run by hand in the Supabase SQL editor.

1. **`games_schema.sql`** creates the tables, indexes and view. It is safe to run again: it uses `IF NOT EXISTS`, upserts the `games` rows, and migrates older versions of the table in place.
2. **The load parts** insert each game's cars. Each part stays under 200 KB, because the Supabase SQL editor rejects larger queries. The parts run in any order. Each part upserts its rows (`ON CONFLICT (id) DO UPDATE`), and part 1 of each game also deletes that game's rows that are no longer in the workbook. Running every part again after a workbook changes brings the table exactly up to date.

What the build script does to the source data:

- **Selects** only the rows marked for that workbook's game. Each workbook lists every Forza car ever made, with a column per game. It skips rows that can't be driven, such as traffic and promo vehicles.
- **Normalises** spelling: `U.S.` becomes `USA`, `Epie` becomes `Epic`, `WS` becomes `Wheelspin`, and so on. The original strings stay in `extra`.
- **Fixes obvious typos** in numbers, such as `4..5` read as `4.5`.
- **Renames fields** so all three games share one set of column names.
- **Links cars across games** (next section).

## Linking the same car across games

`car_key` ties together one car's rows in different games. Rows are linked when they share year, make and model.

The source also has an `MM VIN` per car, but it isn't a stable ID across games: a block of later DLC VINs was reused for unrelated cars. A VIN therefore only links two rows that are plausibly the same car: the same model year, and the same make or a similar name. That catches cars renamed between games, such as Ford's "Shelby GT350R" becoming "Mustang Shelby GT350R". It adds 25 links, which the build script prints so they can be checked.

## How the app reads it

- **One view, one setting.** Every query reads the relation named in `cars_relation` (`public.car_entries_api` by default, in `src/forzahelper/config.py`).
- **Parameterised SQL only.** All queries go through `fetch_all` / `fetch_one` in `src/forzahelper/db.py`, and every user or model value is a bound parameter. Column and sort names come from whitelists in `src/forzahelper/search.py`.
- **Few round trips.** Network latency dominates, so related reads are combined. The filter options for every column come back in one query, and the result count comes back with the page of results (`count(*) OVER (...)`). Loading the explorer went from 14 round trips to 2.
- **Accent-insensitive search.** Name searches fold accented letters with `translate()`, so "Huracan" matches "Huracán".
- **Serverless-friendly connections.** On Vercel the pool keeps no idle connections (at most 2), and prepared statements are disabled, as Supabase's transaction pooler requires. Every statement has a 10-second timeout.

## Security

- Row level security is enabled on both tables with no policies, so Supabase's public API (the anon key) can read nothing.
- The view is `security_invoker`, so it can't be used to get around row level security.
- The backend connects as the table owner, which row level security doesn't restrict, and only from the server. The browser never connects to the database or sees its credentials; it talks to the API only.

## Legacy objects

The database still has the `cars` table and `cars_api` view from the earlier FH6-only version. Nothing reads them, and `games_schema.sql` deliberately leaves them alone. They can be dropped:

```sql
DROP VIEW IF EXISTS public.cars_api;
DROP TABLE IF EXISTS public.cars;
```

## Checks after loading

```sql
SELECT game, count(*) FROM public.car_entries_api GROUP BY game ORDER BY game;
-- fh4 753, fh5 902, fh6 692

SELECT id, pi, pi_class, also_in FROM public.car_entries_api
 WHERE car_key = '2003-audi-rs-6' ORDER BY game_order;
-- the same car in all three games: PI 556 (B) in FH6, 677 (B) in FH5, 710 (A) in FH4
```
