import pytest

from telemetry.config import load_config


def test_analysis_minimum_coverage_is_configurable(monkeypatch) -> None:
    monkeypatch.setenv("ANALYSIS_MINIMUM_COVERAGE", "0.75")

    assert load_config().minimum_analysis_coverage == 0.75


def test_market_calendar_path_is_optional_and_configurable(monkeypatch) -> None:
    monkeypatch.setenv("MARKET_CALENDAR_PATH", "data\\market-calendar.csv")

    assert load_config().market_calendar_path == "data\\market-calendar.csv"


def test_market_calendar_path_blank_means_fail_closed_calendar(monkeypatch) -> None:
    monkeypatch.setenv("MARKET_CALENDAR_PATH", " ")

    assert load_config().market_calendar_path is None


@pytest.mark.parametrize("value", ["not-a-number", "0", "-0.1", "1.01"])
def test_invalid_analysis_coverage_configuration_is_rejected(
    monkeypatch, value
) -> None:
    monkeypatch.setenv("ANALYSIS_MINIMUM_COVERAGE", value)

    with pytest.raises(ValueError, match="ANALYSIS_MINIMUM_COVERAGE"):
        load_config()


def test_accelerated_simulation_uses_separate_configured_database(monkeypatch) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    monkeypatch.setenv("DATABASE_PATH", "data/test_live.db")
    monkeypatch.setenv("SAMPLE_INTERVAL_SECONDS", "1")
    monkeypatch.setenv(
        "TELEMETRY_SIMULATION_DATABASE_PATH", "data/test_simulation.db"
    )

    config = load_config()

    assert config.simulation_speed == 60
    assert config.active_database_path == "data/test_simulation.db"


def test_accelerated_simulation_requires_one_sample_per_simulated_second(
    monkeypatch,
) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    monkeypatch.setenv("DATABASE_PATH", "data/test_live.db")
    monkeypatch.setenv("SAMPLE_INTERVAL_SECONDS", "0.5")

    with pytest.raises(ValueError, match="SAMPLE_INTERVAL_SECONDS"):
        load_config()
