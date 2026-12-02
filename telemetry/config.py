"""Environment-backed configuration for the telemetry worker."""

from dataclasses import dataclass
from datetime import time
import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

PROFILE_PATH_ENV = "TELEMETRY_PROFILE_FILE"
DEFAULT_PROFILE_PATH = ".env.postgres"


def _load_profile() -> None:
    process_environment = set(os.environ)
    load_dotenv()
    profile_path = os.environ.get(PROFILE_PATH_ENV, DEFAULT_PROFILE_PATH)
    for name, value in dotenv_values(profile_path).items():
        if value is not None and name not in process_environment:
            os.environ[name] = value


@dataclass(frozen=True)
class SessionWindow:
    start: time
    end: time

    @property
    def label(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"


@dataclass(frozen=True)
class WorkerConfig:
    database_path: str
    sample_interval_seconds: float
    market_sessions: tuple[SessionWindow, ...]
    minimum_analysis_coverage: float = 0.90
    simulation_speed: int = 1
    simulation_database_path: str = "data/simulation_60x.db"
    market_calendar_path: str | None = None

    @property
    def active_database_path(self) -> str:
        return (
            self.simulation_database_path
            if self.simulation_speed > 1
            else self.database_path
        )


def parse_market_sessions(value: str) -> tuple[SessionWindow, ...]:
    sessions: list[SessionWindow] = []
    for item in value.split(","):
        start_text, separator, end_text = item.strip().partition("-")
        if not separator or not start_text or not end_text:
            raise ValueError(f"Invalid market session {item!r}; expected HH:MM-HH:MM.")
        try:
            start = time.fromisoformat(start_text)
            end = time.fromisoformat(end_text)
        except ValueError as error:
            raise ValueError(
                f"Invalid market session {item!r}; expected valid 24-hour HH:MM times."
            ) from error
        if start >= end:
            raise ValueError(f"Market session {item!r} must end after it starts.")
        sessions.append(SessionWindow(start=start, end=end))

    if not sessions:
        raise ValueError("Configure at least one market session.")
    return tuple(sessions)


def load_config() -> WorkerConfig:
    _load_profile()
    try:
        interval = float(os.getenv("SAMPLE_INTERVAL_SECONDS", "1"))
    except ValueError as error:
        raise ValueError("SAMPLE_INTERVAL_SECONDS must be a positive number.") from error
    if interval <= 0:
        raise ValueError("SAMPLE_INTERVAL_SECONDS must be a positive number.")
    try:
        minimum_analysis_coverage = float(
            os.getenv("ANALYSIS_MINIMUM_COVERAGE", "0.90")
        )
    except ValueError as error:
        raise ValueError(
            "ANALYSIS_MINIMUM_COVERAGE must be a number greater than 0 and at most 1."
        ) from error
    if not 0 < minimum_analysis_coverage <= 1:
        raise ValueError(
            "ANALYSIS_MINIMUM_COVERAGE must be a number greater than 0 and at most 1."
        )
    try:
        simulation_speed = int(os.getenv("TELEMETRY_SIMULATION_SPEED", "1"))
    except ValueError as error:
        raise ValueError(
            "TELEMETRY_SIMULATION_SPEED must be either 1 or 60."
        ) from error
    if simulation_speed not in (1, 60):
        raise ValueError("TELEMETRY_SIMULATION_SPEED must be either 1 or 60.")
    if simulation_speed == 60 and interval != 1:
        raise ValueError(
            "SAMPLE_INTERVAL_SECONDS must be 1 when accelerated simulation is enabled."
        )

    simulation_database_path = os.getenv(
        "TELEMETRY_SIMULATION_DATABASE_PATH",
        os.getenv("SIMULATION_DATABASE_PATH", "data/simulation_60x.db"),
    )
    if not simulation_database_path.strip():
        raise ValueError("TELEMETRY_SIMULATION_DATABASE_PATH must not be empty.")
    database_path = os.getenv("DATABASE_PATH", "data/telemetry.db")
    market_calendar_path = os.getenv("MARKET_CALENDAR_PATH", "").strip() or None
    if Path(database_path).resolve() == Path(simulation_database_path).resolve():
        raise ValueError(
            "TELEMETRY_SIMULATION_DATABASE_PATH must be separate from DATABASE_PATH."
        )

    return WorkerConfig(
        database_path=database_path,
        sample_interval_seconds=interval,
        market_sessions=parse_market_sessions(
            os.getenv("MARKET_SESSIONS", "09:15-15:30")
        ),
        minimum_analysis_coverage=minimum_analysis_coverage,
        simulation_speed=simulation_speed,
        simulation_database_path=simulation_database_path,
        market_calendar_path=market_calendar_path,
    )
