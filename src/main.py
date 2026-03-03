"""
main.py – CLI entrypoint: orchestrates Extract → Transform → Load.

Usage:
    python main.py                     # load from last successful year (or DEFAULT_SINCE_YEAR)
    python main.py --since-year 2010   # override: load from 2010 onwards
    python main.py --full-reload       # ignore metadata; reload everything from DEFAULT_SINCE_YEAR
"""

import argparse
import logging
import sys

from config import APIConfig, DBConfig, DEFAULT_SINCE_YEAR
from db import (
    bootstrap_schema,
    get_last_loaded_year,
    managed_connection,
    record_etl_run,
)
from extract import fetch_all_records, fetch_country_metadata
from load import load_records
from transform import transform_records

# ---------------------------------------------------------------------------
# Logging – structured, human-readable, level set via LOG_LEVEL env var
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="WHO GHO → PostgreSQL ETL pipeline"
    )
    parser.add_argument(
        "--since-year",
        type=int,
        default=None,
        help=(
            "Load records from this year onwards (inclusive). "
            "Defaults to last successful load year from metadata, "
            f"or {DEFAULT_SINCE_YEAR} if no prior run exists."
        ),
    )
    parser.add_argument(
        "--full-reload",
        action="store_true",
        default=False,
        help=f"Ignore metadata; reload all data from {DEFAULT_SINCE_YEAR}.",
    )
    return parser.parse_args()


def resolve_since_year(
    args: argparse.Namespace,
    db_cfg: DBConfig,
    api_cfg: APIConfig,
) -> int:
    """
    Determine the earliest year to load:
      1. --since-year CLI flag takes precedence
      2. --full-reload ignores metadata → DEFAULT_SINCE_YEAR
      3. Last successful year from etl_metadata
      4. DEFAULT_SINCE_YEAR as fallback
    """
    if args.since_year is not None:
        logger.info("Since-year set by CLI flag: %d", args.since_year)
        return args.since_year

    if args.full_reload:
        logger.info("Full-reload requested – using DEFAULT_SINCE_YEAR=%d", DEFAULT_SINCE_YEAR)
        return DEFAULT_SINCE_YEAR

    with managed_connection(db_cfg) as conn:
        bootstrap_schema(conn)
        last_year = get_last_loaded_year(conn, api_cfg.indicator_code)

    if last_year is not None:
        since_year = last_year + 1
        logger.info("Resuming from last_loaded_year+1: %d", since_year)
        return since_year

    logger.info("No prior metadata found – using DEFAULT_SINCE_YEAR=%d", DEFAULT_SINCE_YEAR)
    return DEFAULT_SINCE_YEAR


def run_pipeline(since_year: int, db_cfg: DBConfig, api_cfg: APIConfig) -> None:
    logger.info(
        "Starting ETL | indicator=%s since_year=%d",
        api_cfg.indicator_code,
        since_year,
    )

    # ── Extract ──────────────────────────────────────────────────────────────
    country_map = fetch_country_metadata(api_cfg)
    raw_records = fetch_all_records(api_cfg, since_year)

    if not raw_records:
        logger.warning("No records returned from API – pipeline exiting early")
        return

    # ── Transform ────────────────────────────────────────────────────────────
    clean_records = transform_records(raw_records, country_map, api_cfg)

    if not clean_records:
        logger.warning("All records were filtered out during transform – nothing to load")
        return

    # ── Load ─────────────────────────────────────────────────────────────────
    max_year = max(r["year"] for r in clean_records)

    with managed_connection(db_cfg) as conn:
        bootstrap_schema(conn)
        rows_upserted = load_records(conn, clean_records)
        record_etl_run(conn, api_cfg.indicator_code, max_year, rows_upserted)
        # managed_connection commits on clean exit

    logger.info(
        "ETL complete | rows_upserted=%d max_year_loaded=%d",
        rows_upserted,
        max_year,
    )


def main() -> None:
    args = parse_args()
    db_cfg = DBConfig()
    api_cfg = APIConfig()

    try:
        since_year = resolve_since_year(args, db_cfg, api_cfg)
        run_pipeline(since_year, db_cfg, api_cfg)
    except KeyboardInterrupt:
        logger.info("Pipeline interrupted by user")
        sys.exit(130)
    except Exception as exc:
        logger.exception("Pipeline failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
