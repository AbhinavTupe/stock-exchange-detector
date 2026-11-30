"""Isolated CPU-first anomaly-evaluation candidates."""

from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import math
import statistics
from typing import Sequence
from zoneinfo import ZoneInfo

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor, IsolationForest
from sklearn.preprocessing import StandardScaler

TARGET_VALIDATION_FALSE_POSITIVE_RATE = 0.01
ADAPTIVE_WINDOW_SIZE = 512
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class TelemetryRecord:
    timestamp: datetime
    cpu_pct: float
    ram_pct: float
    throughput_tps: int
    session_phase: str
    workload_profile: str

    @property
    def report_session(self) -> str:
        if self.session_phase in {"opening", "midday", "closing"}:
            return self.session_phase
        return self.workload_profile


def _time_features(timestamp: datetime) -> list[float]:
    local = timestamp.astimezone(INDIA_TIMEZONE)
    minute = local.hour * 60 + local.minute
    day_fraction = minute / 1440
    week_fraction = (local.weekday() + day_fraction) / 7
    return [
        math.sin(2 * math.pi * day_fraction),
        math.cos(2 * math.pi * day_fraction),
        math.sin(2 * math.pi * week_fraction),
        math.cos(2 * math.pi * week_fraction),
    ]


def feature_vector(
    records: Sequence[TelemetryRecord],
    cpu_values: Sequence[float],
    index: int,
    *,
    candidate: str,
) -> list[float]:
    if index < 15:
        raise ValueError("At least 15 prior samples are required for lag features.")
    if candidate not in {"forecast", "isolation_forest"}:
        raise ValueError(f"Unknown candidate feature set: {candidate!r}.")
    record = records[index]
    current_cpu = cpu_values[index]
    lag_1 = cpu_values[index - 1]
    lag_2 = cpu_values[index - 2]
    lag_5 = cpu_values[index - 5]
    lag_6 = cpu_values[index - 6]
    lag_15 = cpu_values[index - 15]
    rolling_5 = statistics.mean(cpu_values[index - 5 : index])
    rolling_15 = statistics.mean(cpu_values[index - 15 : index])
    features = [
        record.ram_pct,
        math.log1p(record.throughput_tps),
        *_time_features(record.timestamp),
        lag_1,
        lag_5,
        lag_15,
        rolling_5,
        rolling_15,
        lag_1 - lag_2,
        lag_1 - lag_6,
    ]
    if candidate == "forecast":
        return features
    return [
        current_cpu,
        *features,
        current_cpu - lag_1,
        current_cpu - lag_5,
        current_cpu - lag_15,
    ]


def feature_matrices(
    records: Sequence[TelemetryRecord],
    cpu_values: Sequence[float] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    cpus = (
        [record.cpu_pct for record in records]
        if cpu_values is None
        else list(cpu_values)
    )
    if len(cpus) != len(records):
        raise ValueError("CPU values must align with telemetry records.")
    forecast = []
    isolation = []
    targets = []
    for index in range(15, len(records)):
        forecast.append(
            feature_vector(records, cpus, index, candidate="forecast")
        )
        isolation.append(
            feature_vector(records, cpus, index, candidate="isolation_forest")
        )
        targets.append(records[index].cpu_pct)
    return (
        np.asarray(forecast, dtype=np.float64),
        np.asarray(isolation, dtype=np.float64),
        np.asarray(targets, dtype=np.float64),
    )


def calibrated_upper_threshold(
    normal_scores: Sequence[float],
    target_false_positive_rate: float = TARGET_VALIDATION_FALSE_POSITIVE_RATE,
) -> float:
    if len(normal_scores) == 0:
        raise ValueError("At least one validation score is required.")
    if not 0 < target_false_positive_rate < 1:
        raise ValueError("Target false-positive rate must be between 0 and 1.")
    ordered = sorted(float(score) for score in normal_scores)
    rank = math.ceil((1 - target_false_positive_rate) * len(ordered)) - 1
    return ordered[min(max(rank, 0), len(ordered) - 1)]


class CpuForecastCandidate:
    """CPU regressor with a positive residual threshold calibrated on validation."""

    def __init__(self) -> None:
        self.model = HistGradientBoostingRegressor(
            learning_rate=0.05,
            max_iter=100,
            max_leaf_nodes=15,
            min_samples_leaf=30,
            l2_regularization=1.0,
            random_state=4101,
        )
        self.threshold: float | None = None

    def fit(self, features: np.ndarray, cpu_targets: np.ndarray) -> None:
        self.model.fit(features, cpu_targets)

    def residual_scores(
        self, features: np.ndarray, cpu_targets: np.ndarray
    ) -> np.ndarray:
        return np.maximum(0.0, cpu_targets - self.model.predict(features))

    def calibrate(
        self, features: np.ndarray, cpu_targets: np.ndarray
    ) -> float:
        scores = self.residual_scores(features, cpu_targets)
        self.threshold = calibrated_upper_threshold(scores)
        return self.threshold

    def predict_cpu(self, features: Sequence[float]) -> float:
        if self.threshold is None:
            raise RuntimeError("Forecast candidate has not been calibrated.")
        expected = float(self.model.predict(np.asarray([features]))[0])
        return expected

    def is_anomaly(self, features: Sequence[float], cpu_pct: float) -> bool:
        if self.threshold is None:
            raise RuntimeError("Forecast candidate has not been calibrated.")
        return bool(cpu_pct - self.predict_cpu(features) > self.threshold)


class IsolationForestCandidate:
    """Multivariate outlier score using CPU, RAM, throughput, lags, and time."""

    def __init__(self) -> None:
        self.scaler = StandardScaler()
        self.model = IsolationForest(
            n_estimators=200,
            max_samples="auto",
            contamination="auto",
            random_state=4102,
            n_jobs=1,
        )
        self.threshold: float | None = None

    def fit(self, features: np.ndarray) -> None:
        self.scaler.fit(features)
        self.model.fit(self.scaler.transform(features))

    def anomaly_scores(self, features: np.ndarray) -> np.ndarray:
        return -self.model.score_samples(self.scaler.transform(features))

    def calibrate(self, features: np.ndarray) -> float:
        self.threshold = calibrated_upper_threshold(self.anomaly_scores(features))
        return self.threshold

    def score(self, features: Sequence[float]) -> float:
        if self.threshold is None:
            raise RuntimeError("Isolation Forest candidate has not been calibrated.")
        matrix = np.asarray([features], dtype=np.float64)
        return float(self.anomaly_scores(matrix)[0])

    def is_anomaly(self, features: Sequence[float]) -> bool:
        if self.threshold is None:
            raise RuntimeError("Isolation Forest candidate has not been calibrated.")
        return bool(self.score(features) > self.threshold)


class AdaptiveStatisticalCandidate:
    """Global rolling median/MAD detector that quarantines flagged and injected CPU."""

    def __init__(
        self,
        initial_cpu_values: Sequence[float],
        threshold: float | None = None,
    ) -> None:
        if not initial_cpu_values:
            raise ValueError("Adaptive candidate requires development CPU samples.")
        self.history = deque(
            (float(value) for value in initial_cpu_values[-ADAPTIVE_WINDOW_SIZE:]),
            maxlen=ADAPTIVE_WINDOW_SIZE,
        )
        self.threshold = threshold
        self.accepted_updates = 0
        self.rejected_flagged_updates = 0
        self.rejected_injected_updates = 0

    @classmethod
    def calibrate(
        cls,
        development_cpu: Sequence[float],
        validation_cpu: Sequence[float],
    ) -> tuple["AdaptiveStatisticalCandidate", int]:
        initial = cls(development_cpu)
        validation_scores = [
            initial.score(value) for value in validation_cpu
        ]
        threshold = calibrated_upper_threshold(validation_scores)
        candidate = cls(development_cpu, threshold=threshold)
        flagged_count = 0
        for value in validation_cpu:
            flagged = candidate.is_anomaly(value)
            flagged_count += int(flagged)
            candidate.update(value, flagged=flagged)
        return candidate, flagged_count

    def _center_scale(self) -> tuple[float, float]:
        values = list(self.history)
        center = statistics.median(values)
        mad = statistics.median(abs(value - center) for value in values)
        return center, max(1.4826 * mad, 1.0)

    def score(self, cpu_pct: float) -> float:
        center, scale = self._center_scale()
        return max(0.0, cpu_pct - center) / scale

    def is_anomaly(self, cpu_pct: float) -> bool:
        if self.threshold is None:
            raise RuntimeError("Adaptive candidate has not been calibrated.")
        return self.score(cpu_pct) > self.threshold

    def update(
        self,
        cpu_pct: float,
        *,
        flagged: bool,
        injected: bool = False,
    ) -> bool:
        if injected:
            self.rejected_injected_updates += 1
            return False
        if flagged:
            self.rejected_flagged_updates += 1
            return False
        self.history.append(float(cpu_pct))
        self.accepted_updates += 1
        return True

    def clone(self) -> "AdaptiveStatisticalCandidate":
        return deepcopy(self)

    def baseline_summary(self) -> dict[str, float]:
        center, scale = self._center_scale()
        return {"median_cpu_pct": center, "robust_scale_pct": scale}
