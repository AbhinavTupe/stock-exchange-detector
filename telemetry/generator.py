"""Generate bounded synthetic infrastructure telemetry samples."""

from dataclasses import dataclass
from datetime import datetime, time, timezone
import math
import random
from typing import TypeAlias
from zoneinfo import ZoneInfo

from telemetry.config import SessionWindow

WorkloadContext: TypeAlias = dict[str, str | bool | None]

INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
OPENING_START = time(9, 15)
MIDDAY_START = time(10, 0)
CLOSING_START = time(14, 30)
MARKET_CLOSE = time(15, 30)
PREOPEN_RAMP_START = time(8, 45)
POSTCLOSE_RAMP_END = time(16, 0)


@dataclass(frozen=True)
class WorkloadAssumptions:
    """Simulation-only endpoints, variability and burst rate for one profile."""

    cpu_start_pct: float
    cpu_peak_pct: float
    cpu_end_pct: float
    cpu_stddev_pct: float
    throughput_start_tps: float
    throughput_peak_tps: float
    throughput_end_tps: float
    throughput_stddev_tps: float
    ram_mean_pct: float
    ram_stddev_pct: float


OPENING_ASSUMPTIONS = WorkloadAssumptions(
    cpu_start_pct=50,
    cpu_peak_pct=72,
    cpu_end_pct=54,
    cpu_stddev_pct=4.5,
    throughput_start_tps=2000,
    throughput_peak_tps=5300,
    throughput_end_tps=3200,
    throughput_stddev_tps=520,
    ram_mean_pct=62,
    ram_stddev_pct=4.5,
)
MIDDAY_ASSUMPTIONS = WorkloadAssumptions(
    cpu_start_pct=54,
    cpu_peak_pct=46,
    cpu_end_pct=54,
    cpu_stddev_pct=3.5,
    throughput_start_tps=3200,
    throughput_peak_tps=2400,
    throughput_end_tps=3200,
    throughput_stddev_tps=380,
    ram_mean_pct=60,
    ram_stddev_pct=4.5,
)
CLOSING_ASSUMPTIONS = WorkloadAssumptions(
    cpu_start_pct=54,
    cpu_peak_pct=82,
    cpu_end_pct=82,
    cpu_stddev_pct=4.5,
    throughput_start_tps=3200,
    throughput_peak_tps=6000,
    throughput_end_tps=6600,
    throughput_stddev_tps=600,
    ram_mean_pct=63,
    ram_stddev_pct=4.5,
)
OFF_SESSION_ASSUMPTIONS = WorkloadAssumptions(
    cpu_start_pct=23,
    cpu_peak_pct=23,
    cpu_end_pct=23,
    cpu_stddev_pct=4.5,
    throughput_start_tps=210,
    throughput_peak_tps=210,
    throughput_end_tps=210,
    throughput_stddev_tps=85,
    ram_mean_pct=46,
    ram_stddev_pct=5,
)
WEEKEND_ASSUMPTIONS = WorkloadAssumptions(
    cpu_start_pct=12.5,
    cpu_peak_pct=12.5,
    cpu_end_pct=12.5,
    cpu_stddev_pct=3.5,
    throughput_start_tps=20,
    throughput_peak_tps=20,
    throughput_end_tps=20,
    throughput_stddev_tps=12,
    ram_mean_pct=40,
    ram_stddev_pct=4,
)
MIDDAY_BURST_PROBABILITY = 0.025
MIDDAY_BURST_CPU_POINTS = 12
MIDDAY_BURST_THROUGHPUT_TPS = 1200
CPU_BOUNDS = (0.0, 100.0)
RAM_BOUNDS = (0.0, 100.0)
THROUGHPUT_BOUNDS = (0, 10000)
LEGACY_METRIC_RANGES = {
    "weekday_market_session": ((30, 70), (50, 80), (500, 5000)),
    "weekday_off_session": ((10, 35), (35, 60), (25, 400)),
    "weekend": ((5, 20), (30, 50), (0, 40)),
}


@dataclass(frozen=True)
class TelemetrySample:
    timestamp: datetime
    source_label: str
    cpu_utilization_pct: float
    ram_utilization_pct: float
    transaction_throughput_tps: int
    workload_context: WorkloadContext


def _minutes_since_midnight(value: time) -> float:
    return value.hour * 60 + value.minute + value.second / 60


def _linear(start: float, end: float, fraction: float) -> float:
    return start + (end - start) * min(max(fraction, 0.0), 1.0)


def _smoothstep(fraction: float) -> float:
    value = min(max(fraction, 0.0), 1.0)
    return value * value * (3 - 2 * value)


def _session_phase(local_time: time) -> str | None:
    if OPENING_START <= local_time < MIDDAY_START:
        return "opening"
    if MIDDAY_START <= local_time < CLOSING_START:
        return "midday"
    if CLOSING_START <= local_time < MARKET_CLOSE:
        return "closing"
    return None


def _session_curve(
    assumptions: WorkloadAssumptions, phase: str, fraction: float
) -> tuple[float, float]:
    if phase == "opening":
        peak_fraction = 10 / 45
        if fraction <= peak_fraction:
            local_fraction = fraction / peak_fraction
            cpu = _linear(
                assumptions.cpu_start_pct,
                assumptions.cpu_peak_pct,
                local_fraction,
            )
            throughput = _linear(
                assumptions.throughput_start_tps,
                assumptions.throughput_peak_tps,
                local_fraction,
            )
        else:
            local_fraction = (fraction - peak_fraction) / (1 - peak_fraction)
            cpu = _linear(
                assumptions.cpu_peak_pct,
                assumptions.cpu_end_pct,
                local_fraction,
            )
            throughput = _linear(
                assumptions.throughput_peak_tps,
                assumptions.throughput_end_tps,
                local_fraction,
            )
        return cpu, throughput

    if phase == "midday":
        arc = (1 - math.cos(2 * math.pi * fraction)) / 2
        return (
            _linear(assumptions.cpu_start_pct, assumptions.cpu_peak_pct, arc),
            _linear(
                assumptions.throughput_start_tps,
                assumptions.throughput_peak_tps,
                arc,
            ),
        )

    return (
        _linear(assumptions.cpu_start_pct, assumptions.cpu_end_pct, fraction),
        _linear(
            assumptions.throughput_start_tps,
            assumptions.throughput_end_tps,
            fraction,
        ),
    )


def _expected_activity(
    local_time: time,
    phase: str | None,
    is_market_open: bool,
    assumptions: WorkloadAssumptions,
) -> tuple[float, float]:
    minute = _minutes_since_midnight(local_time)
    if is_market_open and phase == "opening":
        fraction = (minute - _minutes_since_midnight(OPENING_START)) / 45
        return _session_curve(assumptions, phase, fraction)
    if is_market_open and phase == "midday":
        fraction = (minute - _minutes_since_midnight(MIDDAY_START)) / 270
        return _session_curve(assumptions, phase, fraction)
    if is_market_open and phase == "closing":
        fraction = (minute - _minutes_since_midnight(CLOSING_START)) / 60
        return _session_curve(assumptions, phase, fraction)

    if (
        not is_market_open
        and phase is None
        and _minutes_since_midnight(PREOPEN_RAMP_START)
        <= minute
        < _minutes_since_midnight(OPENING_START)
    ):
        fraction = (
            minute - _minutes_since_midnight(PREOPEN_RAMP_START)
        ) / 30
        ramp = _smoothstep(fraction)
        return (
            _linear(
                OFF_SESSION_ASSUMPTIONS.cpu_end_pct,
                OPENING_ASSUMPTIONS.cpu_start_pct,
                ramp,
            ),
            _linear(
                OFF_SESSION_ASSUMPTIONS.throughput_end_tps,
                OPENING_ASSUMPTIONS.throughput_start_tps,
                ramp,
            ),
        )

    if (
        not is_market_open
        and phase is None
        and _minutes_since_midnight(MARKET_CLOSE)
        <= minute
        < _minutes_since_midnight(POSTCLOSE_RAMP_END)
    ):
        fraction = (
            minute - _minutes_since_midnight(MARKET_CLOSE)
        ) / 30
        ramp = _smoothstep(fraction)
        return (
            _linear(
                CLOSING_ASSUMPTIONS.cpu_end_pct,
                OFF_SESSION_ASSUMPTIONS.cpu_start_pct,
                ramp,
            ),
            _linear(
                CLOSING_ASSUMPTIONS.throughput_end_tps,
                OFF_SESSION_ASSUMPTIONS.throughput_start_tps,
                ramp,
            ),
        )

    return assumptions.cpu_start_pct, assumptions.throughput_start_tps


def _is_configured_market_time(
    local_time: time,
    market_sessions: tuple[SessionWindow, ...],
    *,
    inclusive_end: bool,
) -> SessionWindow | None:
    return next(
        (
            session
            for session in market_sessions
            if session.start <= local_time
            and (
                local_time <= session.end
                if inclusive_end
                else local_time < session.end
            )
        ),
        None,
    )


def _uses_continuous_session_model(
    market_sessions: tuple[SessionWindow, ...]
) -> bool:
    return (
        len(market_sessions) == 1
        and market_sessions[0].start == OPENING_START
        and market_sessions[0].end == MARKET_CLOSE
    )


def generate_sample(
    timestamp: datetime,
    market_sessions: tuple[SessionWindow, ...],
    *,
    rng: random.Random | None = None,
    anomaly: bool = False,
    anomaly_cpu_pct: float = 95.0,
) -> TelemetrySample:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Telemetry timestamps must be timezone-aware.")
    if not 0 <= anomaly_cpu_pct <= 100:
        raise ValueError("Anomaly CPU utilization must be between 0 and 100.")

    random_source = rng if rng is not None else random.Random()
    timestamp_utc = timestamp.astimezone(timezone.utc)
    local_timestamp = timestamp_utc.astimezone(INDIA_TIMEZONE)
    local_time = local_timestamp.time().replace(tzinfo=None)
    is_weekend = local_timestamp.weekday() >= 5
    uses_continuous_session_model = _uses_continuous_session_model(
        market_sessions
    )
    matching_session = (
        None
        if is_weekend
        else _is_configured_market_time(
            local_time,
            market_sessions,
            inclusive_end=not uses_continuous_session_model,
        )
    )
    phase = _session_phase(local_time) if matching_session is not None else None

    if is_weekend:
        workload = "weekend"
        assumptions = WEEKEND_ASSUMPTIONS
        phase_label = "weekend"
    elif matching_session is None:
        workload = "weekday_off_session"
        assumptions = OFF_SESSION_ASSUMPTIONS
        phase_label = "weekday_off_session"
    else:
        workload = "weekday_market_session"
        assumptions = {
            "opening": OPENING_ASSUMPTIONS,
            "midday": MIDDAY_ASSUMPTIONS,
            "closing": CLOSING_ASSUMPTIONS,
        }[phase or "midday"]
        phase_label = phase or "weekday_market_session"

    expected_cpu, expected_throughput = _expected_activity(
        local_time,
        phase,
        matching_session is not None,
        assumptions,
    )
    if uses_continuous_session_model:
        burst = (
            phase == "midday"
            and random_source.random() < MIDDAY_BURST_PROBABILITY
        )
        cpu = (
            anomaly_cpu_pct
            if anomaly
            else random_source.gauss(expected_cpu, assumptions.cpu_stddev_pct)
            + (MIDDAY_BURST_CPU_POINTS if burst else 0)
        )
        ram = random_source.gauss(
            assumptions.ram_mean_pct, assumptions.ram_stddev_pct
        )
        throughput = random_source.gauss(
            expected_throughput
            + (MIDDAY_BURST_THROUGHPUT_TPS if burst else 0),
            assumptions.throughput_stddev_tps,
        )
    else:
        cpu_range, ram_range, throughput_range = LEGACY_METRIC_RANGES[workload]
        cpu = (
            anomaly_cpu_pct
            if anomaly
            else random_source.uniform(*cpu_range)
        )
        ram = random_source.uniform(*ram_range)
        throughput = random_source.randint(*throughput_range)

    return TelemetrySample(
        timestamp=timestamp_utc,
        source_label="NSE_SIM",
        cpu_utilization_pct=round(
            min(max(cpu, CPU_BOUNDS[0]), CPU_BOUNDS[1]), 2
        ),
        ram_utilization_pct=round(
            min(max(ram, RAM_BOUNDS[0]), RAM_BOUNDS[1]), 2
        ),
        transaction_throughput_tps=int(
            round(min(max(throughput, THROUGHPUT_BOUNDS[0]), THROUGHPUT_BOUNDS[1]))
        ),
        workload_context={
            "timezone": "Asia/Kolkata",
            "weekday_or_weekend": "weekend" if is_weekend else "weekday",
            "market_state": "open" if matching_session is not None else "closed",
            "market_session": matching_session.label if matching_session else None,
            "session_phase": phase_label,
            "workload_profile": workload,
            "anomaly_injected": anomaly,
        },
    )
