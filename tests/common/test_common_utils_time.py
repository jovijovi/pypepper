import re

from pypepper.common.utils import time


def test_get_datetime():
    local = time.get_datetime()
    assert isinstance(local, str)
    assert 'T' in local
    shanghai = time.get_datetime('Asia/Shanghai')
    assert isinstance(shanghai, str)
    utc = time.get_datetime('UTC')
    assert isinstance(utc, str)
    assert '+00:00' in utc or 'Z' in utc or '+0000' in utc.replace(':', '')


def test_get_local_datetime():
    result = time.get_local_datetime()
    assert isinstance(result, str)
    assert 'T' in result


def test_get_utc_datetime():
    result = time.get_utc_datetime()
    assert isinstance(result, str)
    assert 'T' in result


def test_get_date():
    local = time.get_date()
    assert local is not None
    assert re.match(r'\d{4}-\d{2}-\d{2}', str(local))
    utc = time.get_date('UTC')
    assert utc is not None


def test_get_timezone():
    result = time.get_timezone()
    assert result is not None


def test_get_unix_timestamp():
    result = time.get_unix_timestamp()
    assert isinstance(result, (int, float))
    assert result > 0


def test_parse_unix_timestamp():
    parsed = time.parse_unix_timestamp(1466097825, 'UTC')
    assert parsed is not None
    assert '2016' in str(parsed)


def test_sleep():
    start = time.get_unix_timestamp()
    time.sleep(ms=50)
    end = time.get_unix_timestamp()
    assert end >= start


def test_stdlib_time_formats_and_tz_variants():
    from datetime import timezone

    iso_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}$")
    assert iso_re.match(time.get_utc_datetime())
    assert iso_re.match(time.get_datetime("local"))
    assert iso_re.match(time.get_datetime(""))
    assert iso_re.match(time.get_datetime("Z"))
    assert iso_re.match(time.get_datetime(timezone.utc))

    plus_eight = time.get_datetime("+08:00")
    assert iso_re.match(plus_eight)
    assert plus_eight.endswith("+08:00")

    minus_five = time.get_datetime("-0530")
    assert iso_re.match(minus_five)
    assert minus_five.endswith("-05:30")

    parsed_str = time.parse_unix_timestamp("1466097825", "+08:00")
    assert parsed_str == "2016-06-17T01:23:45.000+08:00"
    parsed_utc = time.parse_unix_timestamp(1466097825.25, "UTC")
    assert parsed_utc == "2016-06-16T17:23:45.250+00:00"

    import pytest

    for bad_offset in ("+08:99", "-24:00", "+2500"):
        with pytest.raises(ValueError, match="invalid timezone offset"):
            time.get_datetime(bad_offset)


def test_parse_unix_timestamp_local_respects_historical_dst(monkeypatch):
    import time as std_time

    if not hasattr(std_time, "tzset"):
        return

    monkeypatch.setenv("TZ", "America/Los_Angeles")
    std_time.tzset()
    try:
        # 2016-06-16T17:23:45Z is PDT (-07:00), 2016-01-01T00:00:00Z is PST (-08:00).
        summer = time.parse_unix_timestamp(1466097825)
        winter = time.parse_unix_timestamp(1451606400)
        assert summer == "2016-06-16T10:23:45.000-07:00"
        assert winter == "2015-12-31T16:00:00.000-08:00"
    finally:
        monkeypatch.undo()
        std_time.tzset()
