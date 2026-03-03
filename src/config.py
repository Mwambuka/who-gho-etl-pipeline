"""
config.py – Central configuration loaded from environment variables.
All tunables live here so nothing is scattered across modules.
"""

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DBConfig:
    host: str = field(default_factory=lambda: os.environ["POSTGRES_HOST"])
    port: int = field(default_factory=lambda: int(os.getenv("POSTGRES_PORT", "5432")))
    name: str = field(default_factory=lambda: os.environ["POSTGRES_DB"])
    user: str = field(default_factory=lambda: os.environ["POSTGRES_USER"])
    password: str = field(default_factory=lambda: os.environ["POSTGRES_PASSWORD"])

    @property
    def dsn(self) -> str:
        return (
            f"host={self.host} port={self.port} dbname={self.name} "
            f"user={self.user} password={self.password}"
        )


@dataclass(frozen=True)
class APIConfig:
    base_url: str = "https://ghoapi.azureedge.net/api"
    # WHOSIS_000001 = Life expectancy at birth (years)
    indicator_code: str = "WHOSIS_000001"
    page_size: int = 1000
    # Retry / backoff settings for requests
    max_retries: int = 5
    backoff_base: float = 1.5   # seconds; delay = backoff_base ** attempt


# Minimum year to load when no --since-year is provided and no metadata exists
DEFAULT_SINCE_YEAR: int = 2000

# Columns we expect on every validated row (used by transform.py)
REQUIRED_COLUMNS: tuple[str, ...] = (
    "country_code",
    "country_name",
    "indicator_code",
    "year",
    "sex",
    "value",
)
