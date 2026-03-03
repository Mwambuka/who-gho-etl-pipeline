"""
extract.py – Pull data from the WHO GHO OData API.

Handles:
  - OData server-side filtering by year (SpatialDimType=COUNTRY, date(TimeDimensionBegin) ge <year>-01-01)
  - Pagination via OData @odata.nextLink
  - Exponential backoff retries on transient HTTP/network errors
"""

import logging
import time
from typing import Any, Generator

import requests
from requests import Response, Session

from config import APIConfig

logger = logging.getLogger(__name__)

# HTTP status codes that warrant a retry
_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


def _build_session() -> Session:
    session = requests.Session()
    session.headers.update({"Accept": "application/json"})
    return session


def _get_with_retry(session: Session, url: str, cfg: APIConfig) -> dict[str, Any]:
    """
    GET a URL with exponential backoff.
    Raises RuntimeError after max_retries exhausted.
    """
    last_exc: Exception | None = None

    for attempt in range(cfg.max_retries):
        try:
            response: Response = session.get(url, timeout=30)

            if response.status_code == 200:
                return response.json()

            if response.status_code in _RETRYABLE_STATUSES:
                wait = cfg.backoff_base ** attempt
                logger.warning(
                    "HTTP %d from %s – retrying in %.1fs (attempt %d/%d)",
                    response.status_code,
                    url,
                    wait,
                    attempt + 1,
                    cfg.max_retries,
                )
                time.sleep(wait)
                continue

            # Non-retryable HTTP error
            response.raise_for_status()

        except requests.exceptions.RequestException as exc:
            wait = cfg.backoff_base ** attempt
            logger.warning(
                "Request error: %s – retrying in %.1fs (attempt %d/%d)",
                exc,
                wait,
                attempt + 1,
                cfg.max_retries,
            )
            last_exc = exc
            time.sleep(wait)

    raise RuntimeError(
        f"Exhausted {cfg.max_retries} retries for {url}"
    ) from last_exc


def _build_initial_url(cfg: APIConfig, since_year: int) -> str:
    """
    Construct the first OData request URL.

    Filters:
      - SpatialDimType = 'COUNTRY'              → country-level rows only (excludes WHO regions)
      - date(TimeDimensionBegin) ge <year>-01-01 → incremental load support
    """
    # Use date(TimeDimensionBegin) rather than TimeDim: WHO recommends this form
    # for correct temporal slicing across period-based indicators.
    filter_expr = (
        f"SpatialDimType eq 'COUNTRY' and date(TimeDimensionBegin) ge {since_year}-01-01"
    )
    params = (
        f"$filter={requests.utils.quote(filter_expr)}"
        f"&$top={cfg.page_size}"
        f"&$select=SpatialDim,SpatialDimType,TimeDim,TimeDimensionBegin,TimeDimensionEnd,Dim1,Value,NumericValue"
    )
    return f"{cfg.base_url}/{cfg.indicator_code}?{params}"


def fetch_indicator_pages(
    cfg: APIConfig, since_year: int
) -> Generator[list[dict[str, Any]], None, None]:
    """
    Generator that yields one page (list of raw API dicts) at a time.
    Follows OData pagination via @odata.nextLink automatically.
    """
    session = _build_session()
    url: str | None = _build_initial_url(cfg, since_year)
    page_num = 0

    while url:
        page_num += 1
        logger.info("Fetching page %d: %s", page_num, url)
        data = _get_with_retry(session, url, cfg)

        records: list[dict[str, Any]] = data.get("value", [])
        logger.info("  → %d records on page %d", len(records), page_num)

        if records:
            yield records

        # OData pagination
        url = data.get("@odata.nextLink")

    logger.info("Extraction complete – %d page(s) fetched", page_num)


def fetch_all_records(cfg: APIConfig, since_year: int) -> list[dict[str, Any]]:
    """
    Convenience wrapper: collect all pages into a single flat list.
    """
    all_records: list[dict[str, Any]] = []
    for page in fetch_indicator_pages(cfg, since_year):
        all_records.extend(page)
    logger.info("Total raw records fetched: %d", len(all_records))
    return all_records


def fetch_country_metadata(cfg: APIConfig) -> dict[str, str]:
    """
    Fetch the DIMENSION_COUNTRY endpoint to get country code → name mapping.
    Returns a dict: { "AFG": "Afghanistan", ... }
    """
    url = f"{cfg.base_url}/DIMENSION/COUNTRY/DimensionValues?$select=Code,Title"
    session = _build_session()
    logger.info("Fetching country dimension metadata")
    data = _get_with_retry(session, url, cfg)
    mapping: dict[str, str] = {
        row["Code"]: row["Title"]
        for row in data.get("value", [])
        if row.get("Code") and row.get("Title")
    }
    logger.info("Loaded %d country name mappings", len(mapping))
    return mapping
