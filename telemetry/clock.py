"""Shared wall-time and sample-driven accelerated simulation clocks."""

from datetime import datetime, timedelta, timezone
import threading

SUPPORTED_SIMULATION_SPEEDS = (1, 60)
ANALYSIS_WINDOW_SECONDS = 15 * 60


class SimulationClock:
    """Provide one consistent clock for generation and analysis scheduling."""

    def __init__(
        self,
        speed: int,
        sample_interval_seconds: float,
        *,
        initial_time: datetime | None = None,
    ) -> None:
        if speed not in SUPPORTED_SIMULATION_SPEEDS:
            raise ValueError("Simulation speed must be 1x or 60x.")
        if sample_interval_seconds <= 0:
            raise ValueError("Sample interval must be greater than zero.")
        if speed == 60 and sample_interval_seconds != 1:
            raise ValueError(
                "60x simulation requires exactly one sample per simulated second."
            )
        self.speed = speed
        self.sample_interval_seconds = sample_interval_seconds
        self._condition = threading.Condition()
        self._next_sample_time = self._normalize_initial_time(initial_time)

    @staticmethod
    def _normalize_initial_time(value: datetime | None) -> datetime:
        timestamp = value or datetime.now(timezone.utc)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Simulation start time must be timezone-aware.")
        timestamp = timestamp.astimezone(timezone.utc)
        if timestamp.microsecond:
            timestamp = timestamp.replace(microsecond=0)
        return timestamp

    def now(self) -> datetime:
        if self.speed == 1:
            return datetime.now(timezone.utc)
        with self._condition:
            return self._next_sample_time

    def sample_timestamp(self) -> datetime:
        if self.speed == 1:
            return self.now()
        with self._condition:
            return self._next_sample_time

    def sample_persisted(self) -> None:
        if self.speed == 1:
            return
        with self._condition:
            previous = self._next_sample_time
            self._next_sample_time += timedelta(
                seconds=self.sample_interval_seconds
            )
            previous_window = int(previous.timestamp()) // ANALYSIS_WINDOW_SECONDS
            current_window = (
                int(self._next_sample_time.timestamp()) // ANALYSIS_WINDOW_SECONDS
            )
            if current_window != previous_window:
                self._condition.notify_all()

    def wait_until(
        self, target: datetime, stop_event: threading.Event
    ) -> None:
        target_utc = self._normalize_initial_time(target)
        while not stop_event.is_set():
            remaining = (target_utc - self.now()).total_seconds()
            if remaining <= 0:
                return
            if self.speed == 1:
                stop_event.wait(remaining)
                continue
            with self._condition:
                self._condition.wait(timeout=min(remaining / self.speed, 0.25))
