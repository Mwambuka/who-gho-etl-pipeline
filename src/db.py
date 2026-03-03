"""
db.py – Database connection management and schema bootstrapping.

Uses a simple psycopg2 connection (no ORM overhead needed for this scale).
Tables are created with IF NOT EXISTS so the pipeline is safe to re-run.
"""

import logging
from contextlib import contextmanager
from typing import Generator

import psycopg2
import psycopg2.extras
from psycopg2.extensions import connection as PgConnection

from config import DBConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DDL – kept here so db.py owns all schema knowledge
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS dimension_country (
    country_code  VARCHAR(10)  PRIMARY KEY,
    country_name  VARCHAR(255) NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_indicator_data (
    id             SERIAL       PRIMARY KEY,
    country_code   VARCHAR(10)  NOT NULL REFERENCES dimension_country(country_code),
    indicator_code VARCHAR(50)  NOT NULL,
    year           SMALLINT     NOT NULL,
    sex            VARCHAR(20)  NOT NULL,
    value          NUMERIC(10, 4),
    CONSTRAINT uq_fact UNIQUE (country_code, indicator_code, year, sex)
);

CREATE INDEX IF NOT EXISTS idx_fact_country  ON fact_indicator_data (country_code);
CREATE INDEX IF NOT EXISTS idx_fact_year     ON fact_indicator_data (year);
CREATE INDEX IF NOT EXISTS idx_fact_indicator ON fact_indicator_data (indicator_code);

CREATE TABLE IF NOT EXISTS etl_metadata (
    id                SERIAL      PRIMARY KEY,
    indicator_code    VARCHAR(50) NOT NULL,
    last_loaded_year  SMALLINT    NOT NULL,
    loaded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rows_upserted     INTEGER     NOT NULL
);
"""


def get_connection(cfg: DBConfig) -> PgConnection:
    """Open and return a raw psycopg2 connection."""
    conn = psycopg2.connect(cfg.dsn)
    conn.autocommit = False
    logger.debug("Database connection established (host=%s db=%s)", cfg.host, cfg.name)
    return conn


@contextmanager
def managed_connection(cfg: DBConfig) -> Generator[PgConnection, None, None]:
    """Context manager: yields a connection and commits or rolls back on exit."""
    conn = get_connection(cfg)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def bootstrap_schema(conn: PgConnection) -> None:
    """Create all tables if they don't already exist (idempotent)."""
    with conn.cursor() as cur:
        cur.execute(_DDL)
    conn.commit()
    logger.info("Schema bootstrapped (tables created or already present)")


def get_last_loaded_year(conn: PgConnection, indicator_code: str) -> int | None:
    """
    Return the most recent year successfully loaded for this indicator,
    or None if no metadata row exists yet.
    """
    sql = """
        SELECT last_loaded_year
        FROM   etl_metadata
        WHERE  indicator_code = %s
        ORDER  BY loaded_at DESC
        LIMIT  1
    """
    with conn.cursor() as cur:
        cur.execute(sql, (indicator_code,))
        row = cur.fetchone()
    return row[0] if row else None


def record_etl_run(
    conn: PgConnection,
    indicator_code: str,
    last_loaded_year: int,
    rows_upserted: int,
) -> None:
    """Append one row to etl_metadata after a successful load."""
    sql = """
        INSERT INTO etl_metadata (indicator_code, last_loaded_year, rows_upserted)
        VALUES (%s, %s, %s)
    """
    with conn.cursor() as cur:
        cur.execute(sql, (indicator_code, last_loaded_year, rows_upserted))
    logger.info(
        "ETL metadata recorded: indicator=%s last_year=%d rows=%d",
        indicator_code,
        last_loaded_year,
        rows_upserted,
    )
