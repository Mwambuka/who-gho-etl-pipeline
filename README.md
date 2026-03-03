# WHO GHO ETL Pipeline

Extracts **Life Expectancy at Birth** (indicator `WHOSIS_000001`) from the
[WHO Global Health Observatory OData API](https://ghoapi.azureedge.net/api/),
transforms and validates it, then loads it into PostgreSQL in an
analytical-friendly schema.

---

## Quick start

```bash
# 1. Copy and fill in credentials
cp .env.example .env

# 2. Start Postgres + run pipeline
docker compose up --build

# Incremental load from a specific year
docker compose run etl --since-year 2015

# Full reload (ignores metadata)
docker compose run etl --full-reload
```

Without Docker:

```bash
pip install -r requirements.txt
export $(cat .env | xargs)
python src/main.py --since-year 2010
```

---

## Architecture

```
main.py
  │
  ├─▶ extract.py   WHO GHO OData API  →  raw JSON records
  ├─▶ transform.py validate / normalise  →  clean dicts
  └─▶ load.py      idempotent upsert  →  PostgreSQL
        │
        ├── dimension_country       (country_code PK, country_name)
        ├── fact_indicator_data     (uq_fact unique constraint → upsert key)
        └── etl_metadata            (last_loaded_year, rows_upserted, loaded_at)
```

**config.py** — all tunables (DB credentials, API URL, indicator code, retry
settings) in one place.
**db.py** — connection management, DDL, metadata helpers. No ORM — psycopg2
directly for minimal overhead.

---

## Database schema

```sql
dimension_country
  country_code  VARCHAR(10)  PRIMARY KEY
  country_name  VARCHAR(255) NOT NULL

fact_indicator_data
  id             SERIAL        PRIMARY KEY
  country_code   VARCHAR(10)   FK → dimension_country
  indicator_code VARCHAR(50)
  year           SMALLINT
  sex            VARCHAR(20)   ("both_sexes" | "male" | "female")
  value          NUMERIC(10,4)
  UNIQUE (country_code, indicator_code, year, sex)   ← upsert key

etl_metadata
  id                SERIAL
  indicator_code    VARCHAR(50)
  last_loaded_year  SMALLINT
  loaded_at         TIMESTAMPTZ
  rows_upserted     INTEGER
```

---

## Validation approach

Validation runs in `transform.py` in four layers, in this order:

| Layer | What is checked | Action on failure |
|---|---|---|
| **Null filter** | `country_code`, `TimeDim` present | Drop row, increment counter |
| **Type coercion** | Year in [1900–2100], value in [0–120] | Drop / store NULL, log DEBUG |
| **Sex dimension** | `Dim1` maps to a known WHO code (if present) | If missing or unrecognised → default to `"both_sexes"`, log DEBUG |
| **Country lookup** | Code exists in dimension metadata | Drop row |
| **Batch dedup** | `(country, indicator, year, sex)` uniqueness | Last-write-wins |
| **Schema check** | All `REQUIRED_COLUMNS` present | Raise ValueError (bug guard) |

A transform summary is logged at INFO level showing total vs. valid vs. each
drop category.

---

## Idempotency & incremental loading

- **Upsert**: both dimension and fact tables use `ON CONFLICT … DO UPDATE`.
  Re-running the pipeline with the same data is safe and produces no duplicates.
- **Incremental**: `--since-year` filters the OData API server-side
  (`date(TimeDimensionBegin) ge <year>-01-01`). On subsequent runs without a flag, `main.py` reads
  `etl_metadata.last_loaded_year` and resumes from `last_loaded_year + 1`.
- **Full reload**: `--full-reload` bypasses metadata and pulls everything from
  `DEFAULT_SINCE_YEAR` (2000). Safe because of upsert — existing rows are
  updated in place.

---

## Failure handling

| Scenario | Behaviour |
|---|---|
| Transient HTTP error (5xx, 429) | Exponential backoff, up to `max_retries` (default 5) |
| Network timeout | Caught as `RequestException`, same backoff loop |
| All retries exhausted | `RuntimeError` raised → pipeline exits with code 1 |
| Transform drops all rows | Warning logged, early exit (no DB writes) |
| DB error during load | Transaction rolled back automatically via `managed_connection` |
| Partial load failure | Metadata row is **not** written → next run will re-fetch the same range |

---

## Incremental loading strategy

**State storage** - After each successful run, `record_etl_run()` writes a row
to `etl_metadata` with `last_loaded_year` (the maximum year in the loaded
batch) and a timestamp. This is the sole source of truth for resume state.

**Resume offset** - On the next run, `resolve_since_year()` reads
`last_loaded_year` and requests data from `last_loaded_year + 1` onwards. The
`+1` avoids re-fetching a year that was already fully loaded. If no metadata
row exists (first run or after `--full-reload`), the pipeline falls back to
`DEFAULT_SINCE_YEAR`.

**Idempotency via upsert** - `fact_indicator_data` has a unique constraint on
`(country_code, indicator_code, year, sex)`. All inserts use
`ON CONFLICT … DO UPDATE`, so re-running the same year range overwrites
existing rows with identical data rather than duplicating them. The pipeline is
safe to re-run without any cleanup step.

**Retry logic** - The WHO GHO API is a public endpoint with no SLA. Transient
5xx responses and rate-limit 429s are expected. Each page fetch retries up to
`max_retries` times with exponential backoff before raising. Without this,
single-page failures would abort multi-page extractions unnecessarily.

**`TimeDimensionBegin` filtering** - The OData filter uses
`date(TimeDimensionBegin) ge <year>-01-01` rather than `TimeDim ge <year>`.
`TimeDim` is an integer label that can represent a range midpoint, which causes
period-based indicators (e.g. five-year averages) to be excluded or
misaligned. `TimeDimensionBegin` is the authoritative start date of the
observation period and produces correct results across all indicator types.

---

## Trade-offs

| Decision | Rationale |
|---|---|
| `psycopg2` over SQLAlchemy | Lighter dependency; direct SQL is transparent for an ETL |
| Single indicator | Keeps the pipeline focused; the design generalises trivially |
| OData server-side year filter | Avoids downloading and discarding large amounts of data |
| `execute_values` batching | Much faster than row-by-row inserts; no extra dependency |
| No async | The bottleneck is the WHO API, not local CPU; sync code is simpler |
| Metadata table over file | Survives container restarts; queryable for monitoring |

---

## Operational considerations

The pipeline is a single-run batch job: the container starts, runs to
completion, and exits. There is no daemon or scheduler built in.

In production, a cron job or Airflow DAG would trigger it on a schedule
(e.g. nightly). Each run is self-contained — it reads its own resume state
from `etl_metadata`, does its work, and exits cleanly.

**Failure safety:**
- If the pipeline crashes mid-run, `etl_metadata` is not updated (the metadata
  write is inside the same transaction as the load). The next run will
  re-fetch the same year range and upsert over any partial data.
- All DB writes are wrapped in a single transaction. A load error rolls back
  the entire batch, leaving the database in its previous consistent state.
- Transient API errors are absorbed by the retry loop; only sustained failures
  abort the run.

---

## How to improve with more time

1. **Multiple indicators** - Parameterise the indicator code; loop or parallelise.
2. **Airflow / Prefect DAG** - Replace `main.py` with a proper scheduler for
   daily incremental loads.
3. **Data quality report** - Persist the per-run drop-count breakdown to a
   `etl_quality_log` table for trend monitoring.
4. **Schema migrations** - Add Alembic so the DDL can evolve without manual
   `ALTER TABLE`.
5. **Unit tests** — `transform.py` is pure Python and fully testable with
   `pytest` + fixture JSON files.
6. **Secrets management** - Replace `.env` with Vault or AWS Secrets Manager
   in a production setting.
7. **Partitioning** - Partition `fact_indicator_data` by year for large
   multi-indicator deployments.

---

## Inspecting the database

The PostgreSQL container uses the credentials defined in `docker-compose.yml`.
If `docker compose` prints an "orphan containers" warning, clean them up with `docker compose down --remove-orphans`.
Connect with:

```bash
docker exec -it who-etl-pipeline-db-1 psql -U etl_user -d who_etl
```

Useful verification queries:

```sql
-- Row count
SELECT COUNT(*) FROM fact_indicator_data;

-- Year coverage
SELECT MIN(year), MAX(year) FROM fact_indicator_data;

-- Recent ETL runs
SELECT * FROM etl_metadata ORDER BY loaded_at DESC LIMIT 5;
```
