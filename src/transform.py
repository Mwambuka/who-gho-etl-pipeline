"""
transform.py – Validate, normalize, and shape raw API records.

Validation layers (in order):
  1. Null / missing field filtering
  2. Type coercion with bounds checking
  3. Schema enforcement (all REQUIRED_COLUMNS present)
  4. Deduplication within the batch (keeps last occurrence)

Output is a list of clean dicts ready for the loader.
"""

import logging
from typing import Any

from config import APIConfig, REQUIRED_COLUMNS

logger = logging.getLogger(__name__)

# Life expectancy is bounded; flag anything outside this range as suspicious.
_VALUE_MIN = 0.0
_VALUE_MAX = 120.0

# WHO API dimension 1 values for sex
_VALID_SEX_VALUES = {"BTSX", "MLE", "FMLE"}  # Both, Male, Female
_SEX_LABEL = {"BTSX": "both_sexes", "MLE": "male", "FMLE": "female"}


def _coerce_year(raw: Any) -> int | None:
    try:
        year = int(raw)
        if 1900 <= year <= 2100:
            return year
    except (TypeError, ValueError):
        pass
    return None


def _coerce_value(raw: Any) -> float | None:
    try:
        val = float(raw)
        if _VALUE_MIN <= val <= _VALUE_MAX:
            return val
    except (TypeError, ValueError):
        pass
    return None


def _coerce_sex(raw: Any) -> str:
    """Map WHO sex dimension codes to human-readable labels."""
    if raw is None:
        return "both_sexes"          # default when Dim1 is absent
    cleaned = str(raw).strip().upper()
    label = _SEX_LABEL.get(cleaned)
    if label is None:
        logger.debug("Unrecognised sex code %r – defaulting to both_sexes", raw)
        return "both_sexes"
    return label


def transform_records(
    raw_records: list[dict[str, Any]],
    country_map: dict[str, str],
    cfg: APIConfig,
) -> list[dict[str, Any]]:
    """
    Transform and validate a flat list of raw API records.

    Args:
        raw_records:  Output of extract.fetch_all_records()
        country_map:  { country_code: country_name } from extract.fetch_country_metadata()
        cfg:          APIConfig (provides indicator_code)

    Returns:
        Deduplicated, validated list of dicts matching REQUIRED_COLUMNS.
    """
    total = len(raw_records)
    dropped_null = 0
    dropped_type = 0
    defaulted_sex = 0
    dropped_country = 0

    seen: dict[tuple, dict[str, Any]] = {}  # dedup key → row

    for raw in raw_records:
        country_code = raw.get("SpatialDim")
        year_raw = raw.get("TimeDim")
        value_raw = raw.get("NumericValue")
        if value_raw is None:
            value_raw = raw.get("Value")
        sex_raw = raw.get("Dim1")  # may be None for "both sexes" rows

        # --- Layer 1: null check on mandatory fields ---
        if not country_code or year_raw is None:
            dropped_null += 1
            continue

        # --- Layer 2: type coercion + bounds ---
        year = _coerce_year(year_raw)
        if year is None:
            dropped_type += 1
            continue

        value = _coerce_value(value_raw)
        # value=None is allowed (we store NULL) but we still warn
        if value_raw is not None and value is None:
            logger.debug(
                "Out-of-range or non-numeric value %r for %s/%d – stored as NULL",
                value_raw,
                country_code,
                year,
            )

        # --- Layer 3: sex dimension ---
        sex = _coerce_sex(sex_raw)
        if sex_raw is None or _SEX_LABEL.get(str(sex_raw).strip().upper()) is None:
            defaulted_sex += 1

        # --- Country name lookup ---
        country_name = country_map.get(country_code)
        if not country_name:
            dropped_country += 1
            logger.debug("No country name for code %r – dropping row", country_code)
            continue

        row = {
            "country_code": country_code,
            "country_name": country_name,
            "indicator_code": cfg.indicator_code,
            "year": year,
            "sex": sex,
            "value": value,
        }

        # --- Layer 4: deduplicate within batch (last-write-wins) ---
        dedup_key = (country_code, cfg.indicator_code, year, sex)
        seen[dedup_key] = row

    clean_records = list(seen.values())

    # Schema enforcement: assert all required columns are present
    for row in clean_records:
        missing = [col for col in REQUIRED_COLUMNS if col not in row]
        if missing:
            raise ValueError(f"Row is missing required columns {missing}: {row}")

    logger.info(
        "Transform summary: total=%d valid=%d "
        "dropped_null=%d dropped_type=%d defaulted_sex=%d dropped_country=%d",
        total,
        len(clean_records),
        dropped_null,
        dropped_type,
        defaulted_sex,
        dropped_country,
    )
    return clean_records
