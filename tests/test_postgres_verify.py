from __future__ import annotations

from telemetry.postgres_verify import _checksum_rows, _encode_value


def test_value_checksum_encoding_preserves_timestamp_text_exactly():
    timestamp = "2026-12-01T12:34:56.123456+00:00"

    assert _encode_value(timestamp) == b"S" + timestamp.encode("utf-8")
    assert _encode_value(1) != _encode_value("1")


def test_table_checksums_include_column_values_and_row_relationships():
    original_rows = [
        ("a", 1, "2026-12-01T12:00:00+00:00"),
        ("b", 2, "2026-12-01T12:01:00+00:00"),
    ]
    reordered_rows = list(reversed(original_rows))
    altered_rows = [
        ("a", 2, "2026-12-01T12:00:00+00:00"),
        ("b", 1, "2026-12-01T12:01:00+00:00"),
    ]
    columns = ("key", "value", "timestamp_utc")

    original = _checksum_rows(original_rows, columns)
    reordered = _checksum_rows(reordered_rows, columns)
    altered = _checksum_rows(altered_rows, columns)

    assert original == reordered
    assert original[1] != altered[1]
    assert original[2] == altered[2]


def test_empty_table_checksums_are_well_formed():
    count, row_checksum, column_checksums = _checksum_rows(
        iter(()), ("timestamp_utc", "value")
    )

    assert count == 0
    assert len(row_checksum) == 64
    assert set(column_checksums) == {"timestamp_utc", "value"}
    assert all(len(checksum) == 64 for checksum in column_checksums.values())
