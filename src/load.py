"""
load.py – Idempotent upsert into PostgreSQL.

Strategy:
  - dimension_country: INSERT … ON CONFLICT (country_code) DO UPDATE country_name
  - fact_indicator_data: INSERT … ON CONFLICT (uq_fact) DO UPDATE value
    → safe to re-run; re-running with the same data is a no-op in practice.

Rows are batched with execute_values for efficiency.
"""

import logging
from typing import Any

import psycopg2.extras
from psycopg2.extensions import connection as PgConnection

logger = logging.getLogger(__name__)

_BATCH_SIZE = 500


def _upsert_countries(
    conn: PgConnection, records: list[dict[str, Any]]
) -> None:
    """Upsert unique countries into dimension_country."""
    # Deduplicate by country_code first (many fact rows share a country)
    country_rows = {
        r["country_code"]: r["country_name"] for r in records
    }
    if not country_rows:
        return

    sql = """
        INSERT INTO dimension_country (country_code, country_name)
        VALUES %s
        ON CONFLICT (country_code) DO UPDATE
            SET country_name = EXCLUDED.country_name
    """
    data = list(country_rows.items())  # [(code, name), ...]
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, sql, data, page_size=_BATCH_SIZE)
    logger.info("Upserted %d country dimension rows", len(data))


def _upsert_facts(
    conn: PgConnection, records: list[dict[str, Any]]
) -> int:
    """
    Upsert fact rows in batches.
    Returns total number of rows processed.
    """
    if not records:
        return 0

    sql = """
        INSERT INTO fact_indicator_data
            (country_code, indicator_code, year, sex, value)
        VALUES %s
        ON CONFLICT (country_code, indicator_code, year, sex) DO UPDATE
            SET value = EXCLUDED.value
    """
    data = [
        (
            r["country_code"],
            r["indicator_code"],
            r["year"],
            r["sex"],
            r["value"],
        )
        for r in records
    ]

    total = 0
    with conn.cursor() as cur:
        for start in range(0, len(data), _BATCH_SIZE):
            batch = data[start : start + _BATCH_SIZE]
            psycopg2.extras.execute_values(cur, sql, batch, page_size=_BATCH_SIZE)
            total += len(batch)
            logger.debug("Upserted batch [%d:%d]", start, start + len(batch))

    logger.info("Upserted %d fact rows total", total)
    return total


def load_records(
    conn: PgConnection, records: list[dict[str, Any]]
) -> int:
    """
    Full load: upsert dimension then facts, all inside one transaction.

    Args:
        conn:    Active psycopg2 connection (caller controls commit/rollback).
        records: Validated records from transform.transform_records().

    Returns:
        Number of fact rows upserted.
    """
    if not records:
        logger.warning("load_records called with empty record list – nothing to do")
        return 0

    _upsert_countries(conn, records)
    rows_upserted = _upsert_facts(conn, records)
    return rows_upserted
