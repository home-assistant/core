"""Test Home Assistant date util methods."""
# pylint: disable=home-assistant-enforce-utcnow

from datetime import UTC, datetime, time, timedelta, timezone
from pathlib import Path
import zoneinfo

import pytest

from homeassistant.util import dt as dt_util

DEFAULT_TIME_ZONE = dt_util.get_default_time_zone()
TEST_TIME_ZONE = "America/Los_Angeles"
TZDATA_ZI_FILENAME = "tzdata.zi"
CANADIAN_DST_TRANSITION_BEFORE = (2026, 11, 1, 1, 30)
CANADIAN_DST_TRANSITION_AFTER = (2026, 11, 1, 2, 30)
CANADIAN_DST_WINTER_DATE = (2026, 12, 15, 12, 0)
ZERO_TIMEDELTA = timedelta(0)
UTC_MINUS_5 = timedelta(hours=-5)
UTC_MINUS_6 = timedelta(hours=-6)
UTC_MINUS_7 = timedelta(hours=-7)
CANADIAN_PERMANENT_DST_TIME_ZONES = [
    pytest.param(
        "America/Vancouver", UTC_MINUS_7, "PDT", "MST", id="america_vancouver"
    ),
    pytest.param("Canada/Pacific", UTC_MINUS_7, "PDT", "MST", id="canada_pacific"),
    pytest.param("America/Edmonton", UTC_MINUS_6, "MDT", "CST", id="america_edmonton"),
    pytest.param("Canada/Mountain", UTC_MINUS_6, "MDT", "CST", id="canada_mountain"),
    pytest.param(
        "America/Yellowknife", UTC_MINUS_6, "MDT", "CST", id="america_yellowknife"
    ),
    pytest.param("America/Inuvik", UTC_MINUS_6, "MDT", "CST", id="america_inuvik"),
    pytest.param("America/Winnipeg", UTC_MINUS_5, "CDT", "EST", id="america_winnipeg"),
    pytest.param("Canada/Central", UTC_MINUS_5, "CDT", "EST", id="canada_central"),
    pytest.param(
        "America/Rainy_River", UTC_MINUS_5, "CDT", "EST", id="america_rainy_river"
    ),
]


@pytest.fixture(autouse=True)
def teardown():
    """Stop everything that was started."""
    yield

    dt_util.set_default_time_zone(DEFAULT_TIME_ZONE)


def test_get_time_zone_retrieves_valid_time_zone() -> None:
    """Test getting a time zone."""
    assert dt_util.get_time_zone(TEST_TIME_ZONE) is not None


async def test_async_get_time_zone_retrieves_valid_time_zone() -> None:
    """Test getting a time zone."""
    assert await dt_util.async_get_time_zone(TEST_TIME_ZONE) is not None


def test_tzpath_prioritizes_tzdata() -> None:
    """Test zoneinfo.TZPATH prioritizes the bundled Python tzdata package."""
    assert zoneinfo.TZPATH[0] == dt_util.TZDATA_ZONEINFO_DIR
    assert dt_util.TZDATA_ZONEINFO_DIR not in zoneinfo.TZPATH[1:]
    assert Path(dt_util.TZDATA_ZONEINFO_DIR, TZDATA_ZI_FILENAME).is_file()


@pytest.mark.parametrize(
    ("time_zone_str", "expected_offset", "before_tzname", "after_tzname"),
    CANADIAN_PERMANENT_DST_TIME_ZONES,
)
async def test_canadian_permanent_dst_time_zones(
    time_zone_str: str,
    expected_offset: timedelta,
    before_tzname: str,
    after_tzname: str,
) -> None:
    """Test 2026 Canadian permanent DST rules via sync and async helpers."""
    sync_tz = dt_util.get_time_zone(time_zone_str)
    async_tz = await dt_util.async_get_time_zone(time_zone_str)
    assert sync_tz is not None
    assert async_tz is not None
    assert sync_tz is async_tz

    before_transition = datetime(*CANADIAN_DST_TRANSITION_BEFORE, tzinfo=sync_tz)
    assert before_transition.utcoffset() == expected_offset
    assert before_transition.tzname() == before_tzname
    assert before_transition.dst() > ZERO_TIMEDELTA

    after_transition = datetime(*CANADIAN_DST_TRANSITION_AFTER, tzinfo=sync_tz)
    assert after_transition.utcoffset() == expected_offset
    assert after_transition.tzname() == after_tzname
    assert after_transition.dst() == ZERO_TIMEDELTA

    winter_dt = datetime(*CANADIAN_DST_WINTER_DATE, tzinfo=async_tz)
    assert winter_dt.utcoffset() == expected_offset
    assert winter_dt.tzname() == after_tzname
    assert winter_dt.dst() == ZERO_TIMEDELTA


GARBAGE_TIME_ZONES = [
    pytest.param("Non existing time zone", id="not_found"),
    pytest.param("", id="empty"),
    pytest.param("Europe/", id="trailing_slash"),
    pytest.param("Europe//Berlin", id="double_slash"),
    pytest.param("/UTC", id="absolute_path"),
    pytest.param("../etc", id="parent_directory"),
    pytest.param("UTC\x00", id="null_byte"),
    pytest.param("a" * 300, id="name_too_long"),
]


@pytest.mark.parametrize("time_zone_str", GARBAGE_TIME_ZONES)
def test_get_time_zone_returns_none_for_garbage_time_zone(time_zone_str: str) -> None:
    """Test getting a non existing time zone."""
    assert dt_util.get_time_zone(time_zone_str) is None


@pytest.mark.parametrize("time_zone_str", GARBAGE_TIME_ZONES)
async def test_async_get_time_zone_returns_none_for_garbage_time_zone(
    time_zone_str: str,
) -> None:
    """Test getting a non existing time zone."""
    assert await dt_util.async_get_time_zone(time_zone_str) is None


def test_set_default_time_zone() -> None:
    """Test setting default time zone."""
    time_zone = dt_util.get_time_zone(TEST_TIME_ZONE)

    dt_util.set_default_time_zone(time_zone)

    assert dt_util.now().tzinfo is time_zone


def test_utcnow() -> None:
    """Test the UTC now method."""
    assert abs(
        dt_util.utcnow().replace(tzinfo=None) - datetime.now(UTC).replace(tzinfo=None)
    ) < timedelta(seconds=1)


def test_now() -> None:
    """Test the now method."""
    dt_util.set_default_time_zone(dt_util.get_time_zone(TEST_TIME_ZONE))

    assert abs(
        dt_util.as_utc(dt_util.now()).replace(tzinfo=None)
        - datetime.now(UTC).replace(tzinfo=None)
    ) < timedelta(seconds=1)


def test_naive_now() -> None:
    """Test the naive now method."""
    naive_now = dt_util.naive_now()

    assert naive_now.tzinfo is None
    assert abs(naive_now - datetime.now()) < timedelta(seconds=1)  # pylint: disable=home-assistant-enforce-naive-now


def test_as_utc_with_naive_object() -> None:
    """Test the now method."""
    utcnow = datetime.now(UTC).replace(tzinfo=None)

    assert utcnow == dt_util.as_utc(utcnow).replace(tzinfo=None)


def test_as_utc_with_utc_object() -> None:
    """Test UTC time with UTC object."""
    utcnow = dt_util.utcnow()

    assert utcnow == dt_util.as_utc(utcnow)


def test_as_utc_with_local_object() -> None:
    """Test the UTC time with local object."""
    dt_util.set_default_time_zone(dt_util.get_time_zone(TEST_TIME_ZONE))
    localnow = dt_util.now()
    utcnow = dt_util.as_utc(localnow)

    assert localnow == utcnow
    assert localnow.tzinfo != utcnow.tzinfo


def test_as_local_with_naive_object() -> None:
    """Test local time with native object."""
    now = dt_util.now()
    assert abs(
        now - dt_util.as_local(datetime.now(UTC).replace(tzinfo=None))
    ) < timedelta(seconds=1)


def test_as_local_with_utc_object() -> None:
    """Test local time with UTC object."""
    dt_util.set_default_time_zone(dt_util.get_time_zone(TEST_TIME_ZONE))

    utcnow = dt_util.utcnow()
    localnow = dt_util.as_local(utcnow)

    assert localnow == utcnow
    assert localnow.tzinfo != utcnow.tzinfo


def test_utc_from_timestamp() -> None:
    """Test utc_from_timestamp method."""
    assert datetime(1986, 7, 9, tzinfo=dt_util.UTC) == dt_util.utc_from_timestamp(
        521251200
    )


def test_as_timestamp() -> None:
    """Test as_timestamp method."""
    ts = 1462401234
    utc_dt = dt_util.utc_from_timestamp(ts)
    assert ts == dt_util.as_timestamp(utc_dt)
    utc_iso = utc_dt.isoformat()
    assert ts == dt_util.as_timestamp(utc_iso)

    # confirm the ability to handle a string passed in
    delta = dt_util.as_timestamp("2016-01-01 12:12:12")
    delta -= dt_util.as_timestamp("2016-01-01 12:12:11")
    assert delta == 1


@pytest.mark.parametrize(
    ("time_zone", "expected"),
    [
        pytest.param("America/New_York", 1704128400.0, id="new_york"),
        pytest.param("Asia/Kolkata", 1704090600.0, id="kolkata"),
        pytest.param("Pacific/Chatham", 1704060900.0, id="chatham"),
    ],
)
def test_as_timestamp_naive_uses_default_time_zone(
    time_zone: str, expected: float
) -> None:
    """Test as_timestamp reads naive date/times in the default time zone."""
    dt_util.set_default_time_zone(dt_util.get_time_zone(time_zone))

    assert dt_util.as_timestamp(datetime(2024, 1, 1, 12)) == expected
    assert dt_util.as_timestamp("2024-01-01 12:00:00") == expected
    assert dt_util.as_timestamp("2024-01-01T12:00:00Z") == 1704110400.0


def test_parse_datetime_converts_correctly() -> None:
    """Test parse_datetime converts strings."""
    assert datetime(1986, 7, 9, 12, 0, 0, tzinfo=dt_util.UTC) == dt_util.parse_datetime(
        "1986-07-09T12:00:00Z"
    )

    utcnow = dt_util.utcnow()

    assert utcnow == dt_util.parse_datetime(utcnow.isoformat())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(
            "1880-01-01T00:00:00-04:56:02",
            datetime(
                1880,
                1,
                1,
                tzinfo=timezone(-timedelta(hours=4, minutes=56, seconds=2)),
            ),
            id="extended",
        ),
        pytest.param(
            "1880-01-01T00:00:00-045602",
            datetime(
                1880,
                1,
                1,
                tzinfo=timezone(-timedelta(hours=4, minutes=56, seconds=2)),
            ),
            id="basic",
        ),
        pytest.param(
            "1900-01-01T12:30:00.5+01:39:52",
            datetime(
                1900,
                1,
                1,
                12,
                30,
                0,
                500000,
                tzinfo=timezone(timedelta(hours=1, minutes=39, seconds=52)),
            ),
            id="fractional_seconds",
        ),
    ],
)
def test_parse_datetime_offset_with_seconds(value: str, expected: datetime) -> None:
    """Test parse_datetime handles UTC offsets with a seconds component."""
    parsed = dt_util.parse_datetime(value)
    assert parsed == expected
    assert parsed.utcoffset() == expected.utcoffset()


def test_parse_datetime_returns_none_for_incorrect_format() -> None:
    """Test parse_datetime returns None if incorrect format."""
    assert dt_util.parse_datetime("not a datetime string") is None


def test_parse_datetime_raises_for_incorrect_format() -> None:
    """Test parse_datetime raises ValueError if raise_on_error is set."""
    with pytest.raises(ValueError):
        dt_util.parse_datetime("not a datetime string", raise_on_error=True)


@pytest.mark.parametrize(
    ("duration_string", "expected_result"),
    [
        ("PT10M", timedelta(minutes=10)),
        ("PT0S", timedelta(0)),
        ("P10DT11H11M01S", timedelta(days=10, hours=11, minutes=11, seconds=1)),
        (
            "4 1:20:30.111111",
            timedelta(days=4, hours=1, minutes=20, seconds=30, microseconds=111111),
        ),
        ("4 1:2:30", timedelta(days=4, hours=1, minutes=2, seconds=30)),
        ("3 days 04:05:06", timedelta(days=3, hours=4, minutes=5, seconds=6)),
        ("P1YT10M", None),
        ("P1MT10M", None),
        ("1MT10M", None),
        ("P1MT100M", None),
        ("P1234", None),
        ("P999999999D", timedelta(days=999999999)),
        ("9999999999 days", None),
        ("PT99999999999999H", None),
        ("P999999999DT24H", None),
    ],
)
def test_parse_duration(
    duration_string: str, expected_result: timedelta | None
) -> None:
    """Test that parse_duration returns the expected result."""
    assert dt_util.parse_duration(duration_string) == expected_result


@pytest.mark.parametrize(
    ("time_string", "expected_result"),
    [
        pytest.param("12:34", time(12, 34), id="hours_minutes"),
        pytest.param("12:34:56", time(12, 34, 56), id="hours_minutes_seconds"),
        pytest.param("24:00", None, id="hour_out_of_range"),
        pytest.param("0:2147483648", None, id="minute_overflows_c_int"),
        pytest.param("2147483648:00", None, id="hour_overflows_c_int"),
        pytest.param("0:0:99999999999999999999", None, id="second_overflows_c_long"),
    ],
)
def test_parse_time(time_string: str, expected_result: time | None) -> None:
    """Test that parse_time returns the expected result."""
    assert dt_util.parse_time(time_string) == expected_result


def test_get_age() -> None:
    """Test get_age."""
    diff = dt_util.now() - timedelta(seconds=0)
    assert dt_util.get_age(diff) == "0 seconds"
    assert dt_util.get_age(diff, precision=2) == "0 seconds"

    diff = dt_util.now() - timedelta(seconds=1)
    assert dt_util.get_age(diff) == "1 second"
    assert dt_util.get_age(diff, precision=2) == "1 second"

    diff = dt_util.now() + timedelta(seconds=1)
    with pytest.raises(ValueError):
        dt_util.get_age(diff)

    diff = dt_util.now() - timedelta(seconds=30)
    assert dt_util.get_age(diff) == "30 seconds"
    diff = dt_util.now() + timedelta(seconds=30)

    diff = dt_util.now() - timedelta(minutes=5)
    assert dt_util.get_age(diff) == "5 minutes"

    diff = dt_util.now() - timedelta(minutes=1)
    assert dt_util.get_age(diff) == "1 minute"

    diff = dt_util.now() - timedelta(minutes=300)
    assert dt_util.get_age(diff) == "5 hours"

    diff = dt_util.now() - timedelta(minutes=320)
    assert dt_util.get_age(diff) == "5 hours"
    assert dt_util.get_age(diff, precision=2) == "5 hours 20 minutes"
    assert dt_util.get_age(diff, precision=3) == "5 hours 20 minutes"

    diff = dt_util.now() - timedelta(minutes=1.6 * 60 * 24)
    assert dt_util.get_age(diff) == "2 days"
    assert dt_util.get_age(diff, precision=2) == "1 day 14 hours"
    assert dt_util.get_age(diff, precision=3) == "1 day 14 hours 24 minutes"
    diff = dt_util.now() + timedelta(minutes=1.6 * 60 * 24)
    with pytest.raises(ValueError):
        dt_util.get_age(diff)

    diff = dt_util.now() - timedelta(minutes=2 * 60 * 24)
    assert dt_util.get_age(diff) == "2 days"

    diff = dt_util.now() - timedelta(minutes=32 * 60 * 24)
    assert dt_util.get_age(diff) == "1 month"
    assert dt_util.get_age(diff, precision=10) == "1 month 2 days"

    diff = dt_util.now() - timedelta(minutes=32 * 60 * 24 + 1)
    assert dt_util.get_age(diff, precision=3) == "1 month 2 days 1 minute"

    diff = dt_util.now() - timedelta(minutes=365 * 60 * 24)
    assert dt_util.get_age(diff) == "1 year"


def test_time_remaining() -> None:
    """Test get_age."""
    diff = dt_util.now() + timedelta(seconds=0)
    assert dt_util.get_time_remaining(diff) == "0 seconds"
    assert dt_util.get_time_remaining(diff) == "0 seconds"
    assert dt_util.get_time_remaining(diff, precision=2) == "0 seconds"

    diff = dt_util.now() + timedelta(seconds=1)
    assert dt_util.get_time_remaining(diff) == "1 second"

    diff = dt_util.now() - timedelta(seconds=1)
    with pytest.raises(ValueError):
        dt_util.get_time_remaining(diff)

    diff = dt_util.now() + timedelta(seconds=30)
    assert dt_util.get_time_remaining(diff) == "30 seconds"

    diff = dt_util.now() + timedelta(minutes=5)
    assert dt_util.get_time_remaining(diff) == "5 minutes"

    diff = dt_util.now() + timedelta(minutes=1)
    assert dt_util.get_time_remaining(diff) == "1 minute"

    diff = dt_util.now() + timedelta(minutes=300)
    assert dt_util.get_time_remaining(diff) == "5 hours"

    diff = dt_util.now() + timedelta(minutes=320)
    assert dt_util.get_time_remaining(diff) == "5 hours"
    assert dt_util.get_time_remaining(diff, precision=2) == "5 hours 20 minutes"
    assert dt_util.get_time_remaining(diff, precision=3) == "5 hours 20 minutes"

    diff = dt_util.now() + timedelta(minutes=1.6 * 60 * 24)
    assert dt_util.get_time_remaining(diff) == "2 days"
    assert dt_util.get_time_remaining(diff, precision=2) == "1 day 14 hours"
    assert dt_util.get_time_remaining(diff, precision=3) == "1 day 14 hours 24 minutes"
    diff = dt_util.now() - timedelta(minutes=1.6 * 60 * 24)
    with pytest.raises(ValueError):
        dt_util.get_time_remaining(diff)

    diff = dt_util.now() + timedelta(minutes=2 * 60 * 24)
    assert dt_util.get_time_remaining(diff) == "2 days"

    diff = dt_util.now() + timedelta(minutes=32 * 60 * 24)
    assert dt_util.get_time_remaining(diff) == "1 month"
    assert dt_util.get_time_remaining(diff, precision=10) == "1 month 2 days"

    diff = dt_util.now() + timedelta(minutes=32 * 60 * 24 + 1)
    assert dt_util.get_time_remaining(diff, precision=3) == "1 month 2 days 1 minute"

    diff = dt_util.now() + timedelta(minutes=365 * 60 * 24)
    assert dt_util.get_time_remaining(diff) == "1 year"


@pytest.mark.parametrize(
    ("delta", "precision", "expected"),
    [
        (timedelta(seconds=0), 1, "0 seconds"),
        (timedelta(milliseconds=400), 1, "0 seconds"),
        (timedelta(milliseconds=600), 1, "1 second"),
        (timedelta(seconds=1), 1, "1 second"),
        (timedelta(seconds=30), 1, "30 seconds"),
        (timedelta(minutes=1), 1, "1 minute"),
        (timedelta(minutes=5), 1, "5 minutes"),
        (timedelta(hours=1), 1, "1 hour"),
        (timedelta(hours=5), 1, "5 hours"),
        (timedelta(hours=1, minutes=30), 1, "2 hours"),
        (timedelta(hours=1, minutes=30), 2, "1 hour 30 minutes"),
        (timedelta(days=2), 1, "2 days"),
        (timedelta(days=32), 1, "1 month"),
        (timedelta(days=365), 1, "1 year"),
        (timedelta(hours=1, minutes=54, seconds=33), 3, "1 hour 54 minutes 33 seconds"),
        (timedelta(hours=1, minutes=54, seconds=33), 0, "1 hour 54 minutes 33 seconds"),
        (timedelta(hours=-1), 1, "1 hour"),
        (timedelta(hours=-1, minutes=-30), 2, "1 hour 30 minutes"),
        (timedelta(minutes=59, seconds=45), 1, "1 hour"),
        (timedelta(hours=1, minutes=59, seconds=45), 2, "2 hours"),
        (timedelta(hours=23, minutes=59, seconds=45), 2, "1 day"),
        (timedelta(days=1, minutes=59, seconds=45), 2, "1 day 1 hour"),
        (timedelta(days=29, hours=13), 1, "1 month"),
        (timedelta(days=364, hours=13), 2, "1 year"),
        (timedelta(days=350), 1, "1 year"),
        (timedelta(days=360), 1, "1 year"),
        (timedelta(days=364), 1, "1 year"),
        (timedelta(days=365, hours=-1), 1, "1 year"),
        (timedelta(days=729), 2, "2 years"),
        (timedelta(days=724, hours=23, minutes=59, seconds=50), 2, "2 years"),
        (timedelta(days=724, hours=13), 3, "2 years"),
        (timedelta(days=380, hours=23, minutes=59, seconds=50), 2, "1 year 16 days"),
    ],
)
def test_timedelta_string(delta: timedelta, precision: int, expected: str) -> None:
    """Test timedelta_string."""
    assert dt_util.timedelta_string(delta, precision) == expected


def test_parse_time_expression() -> None:
    """Test parse_time_expression."""
    assert list(range(60)) == dt_util.parse_time_expression("*", 0, 59)
    assert list(range(60)) == dt_util.parse_time_expression(None, 0, 59)

    assert list(range(0, 60, 5)) == dt_util.parse_time_expression("/5", 0, 59)

    assert dt_util.parse_time_expression("/4", 5, 20) == [8, 12, 16, 20]
    assert dt_util.parse_time_expression("/10", 10, 30) == [10, 20, 30]
    assert dt_util.parse_time_expression("/3", 4, 29) == [6, 9, 12, 15, 18, 21, 24, 27]

    assert dt_util.parse_time_expression([2, 1, 3], 0, 59) == [1, 2, 3]

    assert list(range(24)) == dt_util.parse_time_expression("*", 0, 23)

    assert dt_util.parse_time_expression(42, 0, 59) == [42]
    assert dt_util.parse_time_expression("42", 0, 59) == [42]

    with pytest.raises(ValueError):
        dt_util.parse_time_expression(61, 0, 60)


def test_find_next_time_expression_time_basic() -> None:
    """Test basic stuff for find_next_time_expression_time."""

    def find(dt, hour, minute, second):
        """Call test_find_next_time_expression_time."""
        seconds = dt_util.parse_time_expression(second, 0, 59)
        minutes = dt_util.parse_time_expression(minute, 0, 59)
        hours = dt_util.parse_time_expression(hour, 0, 23)

        return dt_util.find_next_time_expression_time(dt, seconds, minutes, hours)

    assert datetime(2018, 10, 7, 10, 30, 0) == find(
        datetime(2018, 10, 7, 10, 20, 0), "*", "/30", 0
    )

    assert datetime(2018, 10, 7, 10, 30, 0) == find(
        datetime(2018, 10, 7, 10, 30, 0), "*", "/30", 0
    )

    assert datetime(2018, 10, 7, 12, 0, 30) == find(
        datetime(2018, 10, 7, 10, 30, 0), "/3", "/30", [30, 45]
    )

    assert datetime(2018, 10, 8, 5, 0, 0) == find(
        datetime(2018, 10, 7, 10, 30, 0), 5, 0, 0
    )

    assert find(datetime(2018, 10, 7, 10, 30, 0, 999999), "*", "/30", 0) == datetime(
        2018, 10, 7, 10, 30, 0
    )


def test_find_next_time_expression_time_dst() -> None:
    """Test daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("Europe/Vienna")
    dt_util.set_default_time_zone(tz)

    def find(dt, hour, minute, second) -> datetime:
        """Call test_find_next_time_expression_time."""
        seconds = dt_util.parse_time_expression(second, 0, 59)
        minutes = dt_util.parse_time_expression(minute, 0, 59)
        hours = dt_util.parse_time_expression(hour, 0, 23)

        local = dt_util.find_next_time_expression_time(dt, seconds, minutes, hours)
        return dt_util.as_utc(local)

    # Entering DST, clocks are rolled forward
    assert dt_util.as_utc(datetime(2018, 3, 26, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2018, 3, 25, 1, 50, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 3, 26, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2018, 3, 25, 3, 50, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 3, 26, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2018, 3, 26, 1, 50, 0, tzinfo=tz), 2, 30, 0
    )

    # Leaving DST, clocks are rolled back
    assert dt_util.as_utc(datetime(2018, 10, 28, 2, 30, 0, tzinfo=tz, fold=0)) == find(
        datetime(2018, 10, 28, 2, 5, 0, tzinfo=tz, fold=0), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 10, 28, 2, 30, 0, tzinfo=tz, fold=0)) == find(
        datetime(2018, 10, 28, 2, 5, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 10, 28, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2018, 10, 28, 2, 55, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 10, 28, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2018, 10, 28, 2, 55, 0, tzinfo=tz, fold=0), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 10, 28, 4, 30, 0, tzinfo=tz, fold=0)) == find(
        datetime(2018, 10, 28, 2, 55, 0, tzinfo=tz, fold=1), 4, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 10, 28, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2018, 10, 28, 2, 5, 0, tzinfo=tz, fold=1), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2018, 10, 28, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2018, 10, 28, 2, 55, 0, tzinfo=tz, fold=0), 2, 30, 0
    )


# DST begins on 2021.03.28 2:00, clocks were turned forward 1h;
# 2:00-3:00 time does not exist
@pytest.mark.parametrize(
    ("now_dt", "expected_dt"),
    [
        # 00:00 -> 2:30
        (
            datetime(2021, 3, 28, 0, 0, 0),
            datetime(2021, 3, 29, 2, 30, 0),
        ),
    ],
)
def test_find_next_time_expression_entering_dst(now_dt, expected_dt) -> None:
    """Test entering daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("Europe/Vienna")
    dt_util.set_default_time_zone(tz)
    # match on 02:30:00 every day
    pattern_seconds = dt_util.parse_time_expression(0, 0, 59)
    pattern_minutes = dt_util.parse_time_expression(30, 0, 59)
    pattern_hours = dt_util.parse_time_expression(2, 0, 59)

    now_dt = now_dt.replace(tzinfo=tz)
    expected_dt = expected_dt.replace(tzinfo=tz)

    res_dt = dt_util.find_next_time_expression_time(
        now_dt, pattern_seconds, pattern_minutes, pattern_hours
    )
    assert dt_util.as_utc(res_dt) == dt_util.as_utc(expected_dt)


# DST ends on 2021.10.31 2:00, clocks were turned backward 1h;
# 2:00-3:00 time is ambiguous
@pytest.mark.parametrize(
    ("now_dt", "expected_dt"),
    [
        # 00:00 -> 2:30
        (
            datetime(2021, 10, 31, 0, 0, 0),
            datetime(2021, 10, 31, 2, 30, 0, fold=0),
        ),
        # 02:00(0) -> 2:30(0)
        (
            datetime(2021, 10, 31, 2, 0, 0, fold=0),
            datetime(2021, 10, 31, 2, 30, 0, fold=0),
        ),
        # 02:15(0) -> 2:30(0)
        (
            datetime(2021, 10, 31, 2, 15, 0, fold=0),
            datetime(2021, 10, 31, 2, 30, 0, fold=0),
        ),
        # 02:30:00(0) -> 2:30(1)
        (
            datetime(2021, 10, 31, 2, 30, 0, fold=0),
            datetime(2021, 10, 31, 2, 30, 0, fold=0),
        ),
        # 02:30:01(0) -> 2:30(1)
        (
            datetime(2021, 10, 31, 2, 30, 1, fold=0),
            datetime(2021, 10, 31, 2, 30, 0, fold=1),
        ),
        # 02:45(0) -> 2:30(1)
        (
            datetime(2021, 10, 31, 2, 45, 0, fold=0),
            datetime(2021, 10, 31, 2, 30, 0, fold=1),
        ),
        # 02:00(1) -> 2:30(1)
        (
            datetime(2021, 10, 31, 2, 0, 0, fold=1),
            datetime(2021, 10, 31, 2, 30, 0, fold=1),
        ),
        # 02:15(1) -> 2:30(1)
        (
            datetime(2021, 10, 31, 2, 15, 0, fold=1),
            datetime(2021, 10, 31, 2, 30, 0, fold=1),
        ),
        # 02:30:00(1) -> 2:30(1)
        (
            datetime(2021, 10, 31, 2, 30, 0, fold=1),
            datetime(2021, 10, 31, 2, 30, 0, fold=1),
        ),
        # 02:30:01(1) -> 2:30 next day
        (
            datetime(2021, 10, 31, 2, 30, 1, fold=1),
            datetime(2021, 11, 1, 2, 30, 0),
        ),
        # 02:45(1) -> 2:30 next day
        (
            datetime(2021, 10, 31, 2, 45, 0, fold=1),
            datetime(2021, 11, 1, 2, 30, 0),
        ),
        # 08:00(1) -> 2:30 next day
        (
            datetime(2021, 10, 31, 8, 0, 1),
            datetime(2021, 11, 1, 2, 30, 0),
        ),
    ],
)
def test_find_next_time_expression_exiting_dst(now_dt, expected_dt) -> None:
    """Test exiting daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("Europe/Vienna")
    dt_util.set_default_time_zone(tz)
    # match on 02:30:00 every day
    pattern_seconds = dt_util.parse_time_expression(0, 0, 59)
    pattern_minutes = dt_util.parse_time_expression(30, 0, 59)
    pattern_hours = dt_util.parse_time_expression(2, 0, 59)

    now_dt = now_dt.replace(tzinfo=tz)
    expected_dt = expected_dt.replace(tzinfo=tz)

    res_dt = dt_util.find_next_time_expression_time(
        now_dt, pattern_seconds, pattern_minutes, pattern_hours
    )
    assert dt_util.as_utc(res_dt) == dt_util.as_utc(expected_dt)


# DST transitions that are not on a whole hour boundary. Lord Howe turns back
# 30 minutes on 2024.04.07 2:00, so 1:30-2:00 is ambiguous; Chatham turns back
# 1h on 2024.04.07 3:45, so 2:45-3:45 is ambiguous.
@pytest.mark.parametrize(
    ("time_zone", "now_dt", "hour", "minute", "expected_dt"),
    [
        pytest.param(
            "Australia/Lord_Howe",
            datetime(2024, 4, 7, 1, 50, 0, fold=0),
            1,
            [25, 35],
            datetime(2024, 4, 7, 1, 35, 0, fold=1),
            id="lord_howe_skip_match_before_fold",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2024, 4, 7, 3, 0, 0, fold=0),
            2,
            "*",
            datetime(2024, 4, 7, 2, 45, 0, fold=1),
            id="chatham_start_of_fold",
        ),
        pytest.param(
            "Pacific/Chatham",
            datetime(2024, 4, 7, 3, 30, 0, fold=0),
            [2, 3],
            15,
            datetime(2024, 4, 7, 3, 15, 0, fold=1),
            id="chatham_match_in_fold",
        ),
    ],
)
def test_find_next_time_expression_exiting_dst_not_hour_aligned(
    time_zone: str,
    now_dt: datetime,
    hour: int | list[int],
    minute: int | list[int] | str,
    expected_dt: datetime,
) -> None:
    """Test exiting DST by less than or off an hour boundary."""
    tz = dt_util.get_time_zone(time_zone)
    dt_util.set_default_time_zone(tz)
    pattern_seconds = dt_util.parse_time_expression(0, 0, 59)
    pattern_minutes = dt_util.parse_time_expression(minute, 0, 59)
    pattern_hours = dt_util.parse_time_expression(hour, 0, 23)

    now_dt = now_dt.replace(tzinfo=tz)
    expected_dt = expected_dt.replace(tzinfo=tz)

    res_dt = dt_util.find_next_time_expression_time(
        now_dt, pattern_seconds, pattern_minutes, pattern_hours
    )
    assert dt_util.as_utc(res_dt) == dt_util.as_utc(expected_dt)


def test_find_next_time_expression_time_dst_chicago() -> None:
    """Test daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    def find(dt, hour, minute, second) -> datetime:
        """Call test_find_next_time_expression_time."""
        seconds = dt_util.parse_time_expression(second, 0, 59)
        minutes = dt_util.parse_time_expression(minute, 0, 59)
        hours = dt_util.parse_time_expression(hour, 0, 23)

        local = dt_util.find_next_time_expression_time(dt, seconds, minutes, hours)
        return dt_util.as_utc(local)

    # Entering DST, clocks are rolled forward
    assert dt_util.as_utc(datetime(2021, 3, 15, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2021, 3, 14, 1, 50, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 3, 15, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2021, 3, 14, 3, 50, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 3, 15, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2021, 3, 14, 1, 50, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 3, 14, 3, 30, 0, tzinfo=tz)) == find(
        datetime(2021, 3, 14, 1, 50, 0, tzinfo=tz), 3, 30, 0
    )

    # Leaving DST, clocks are rolled back
    assert dt_util.as_utc(datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz, fold=0)) == find(
        datetime(2021, 11, 7, 2, 5, 0, tzinfo=tz, fold=0), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2021, 11, 7, 2, 5, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz, fold=0)) == find(
        datetime(2021, 11, 7, 2, 5, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2021, 11, 7, 2, 10, 0, tzinfo=tz), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz, fold=0), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 8, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2021, 11, 7, 2, 55, 0, tzinfo=tz, fold=0), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 7, 4, 30, 0, tzinfo=tz, fold=0)) == find(
        datetime(2021, 11, 7, 2, 55, 0, tzinfo=tz, fold=1), 4, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 7, 2, 30, 0, tzinfo=tz, fold=1)) == find(
        datetime(2021, 11, 7, 2, 5, 0, tzinfo=tz, fold=1), 2, 30, 0
    )

    assert dt_util.as_utc(datetime(2021, 11, 8, 2, 30, 0, tzinfo=tz)) == find(
        datetime(2021, 11, 7, 2, 55, 0, tzinfo=tz, fold=0), 2, 30, 0
    )


def _get_matches(hours, minutes, seconds):
    matching_hours = dt_util.parse_time_expression(hours, 0, 23)
    matching_minutes = dt_util.parse_time_expression(minutes, 0, 59)
    matching_seconds = dt_util.parse_time_expression(seconds, 0, 59)
    return matching_hours, matching_minutes, matching_seconds


def test_find_next_time_expression_day_before_dst_change_the_same_time() -> None:
    """Test the day before DST to establish behavior without DST."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Not in DST yet
    hour_minute_second = (12, 30, 1)
    test_time = datetime(2021, 10, 7, *hour_minute_second, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )
    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 10, 7, *hour_minute_second, tzinfo=tz, fold=0)
    assert next_time.fold == 0
    assert dt_util.as_utc(next_time) == datetime(
        2021, 10, 7, 17, 30, 1, tzinfo=dt_util.UTC
    )


def test_find_next_time_expression_time_leave_dst_chicago_before_the_fold_30_s() -> (
    None
):
    """Test leaving DST for find_next_time_expression_time 30s ahead."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Leaving DST, clocks are rolled back

    # Move ahead 30 seconds not folded yet
    hour_minute_second = (1, 30, 31)
    test_time = datetime(2021, 11, 7, 1, 30, 1, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )
    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 11, 7, 1, 30, 31, tzinfo=tz, fold=0)
    assert dt_util.as_utc(next_time) == datetime(
        2021, 11, 7, 6, 30, 31, tzinfo=dt_util.UTC
    )
    assert next_time.fold == 0


def test_find_next_time_expression_time_leave_dst_chicago_before_fold_same_time() -> (
    None
):
    """Test leaving DST for find_next_time_expression_time same time."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Leaving DST, clocks are rolled back

    # Move to the same time not folded yet
    hour_minute_second = (0, 30, 1)
    test_time = datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )
    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=0)
    assert dt_util.as_utc(next_time) == datetime(
        2021, 11, 7, 5, 30, 1, tzinfo=dt_util.UTC
    )
    assert next_time.fold == 0


def test_find_next_time_expression_time_leave_dst_chicago_into_the_fold_same_time() -> (
    None
):
    """Test leaving daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Leaving DST, clocks are rolled back

    # Find the same time inside the fold
    hour_minute_second = (1, 30, 1)
    test_time = datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )

    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=1)
    assert next_time.fold == 0
    assert dt_util.as_utc(next_time) == datetime(
        2021, 11, 7, 6, 30, 1, tzinfo=dt_util.UTC
    )


def test_find_next_time_expression_time_leave_dst_chicago_into_fold_ahead_1h_10m() -> (
    None
):
    """Test leaving daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Leaving DST, clocks are rolled back

    # Find 1h 10m after into the fold
    # Start at 01:30:01 fold=0
    # Reach to 01:20:01 fold=1
    hour_minute_second = (1, 20, 1)
    test_time = datetime(2021, 11, 7, 1, 30, 1, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )

    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=1)
    assert next_time.fold == 1  # time is ambiguous
    assert dt_util.as_utc(next_time) == datetime(
        2021, 11, 7, 7, 20, 1, tzinfo=dt_util.UTC
    )


def test_find_next_time_expression_time_leave_dst_chicago_inside_fold_ahead_10m() -> (
    None
):
    """Test leaving daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Leaving DST, clocks are rolled back

    # Find 10m later while we are in the fold
    # Start at 01:30:01 fold=0
    # Reach to 01:40:01 fold=1
    hour_minute_second = (1, 40, 1)
    test_time = datetime(2021, 11, 7, 1, 30, 1, tzinfo=tz, fold=1)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )

    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=1)
    assert next_time.fold == 1  # time is ambiguous
    assert dt_util.as_utc(next_time) == datetime(
        2021, 11, 7, 7, 40, 1, tzinfo=dt_util.UTC
    )


def test_find_next_time_expression_time_leave_dst_chicago_past_fold_ahead_2h_10m() -> (
    None
):
    """Test leaving daylight saving time for find_next_time_expression_time."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)

    # Leaving DST, clocks are rolled back

    # Find 1h 10m after into the fold
    # Start at 01:30:01 fold=0
    # Reach to 02:20:01 past the fold
    hour_minute_second = (2, 20, 1)
    test_time = datetime(2021, 11, 7, 1, 30, 1, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )

    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 11, 7, *hour_minute_second, tzinfo=tz, fold=1)
    assert next_time.fold == 0  # Time is no longer ambiguous
    assert dt_util.as_utc(next_time) == datetime(
        2021, 11, 7, 8, 20, 1, tzinfo=dt_util.UTC
    )


def test_find_next_time_expression_microseconds() -> None:
    """Test finding next time expression with microsecond clock drift."""
    hour_minute_second = (None, "5", "10")
    test_time = datetime(2022, 5, 13, 0, 5, 9, tzinfo=dt_util.UTC)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *hour_minute_second
    )
    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2022, 5, 13, 0, 5, 10, tzinfo=dt_util.UTC)
    next_time_last_microsecond_plus_one = next_time.replace(
        microsecond=999999
    ) + timedelta(seconds=1)
    time_after = dt_util.find_next_time_expression_time(
        next_time_last_microsecond_plus_one,
        matching_seconds,
        matching_minutes,
        matching_hours,
    )
    assert time_after == datetime(2022, 5, 13, 1, 5, 10, tzinfo=dt_util.UTC)


def test_find_next_time_expression_tenth_second_no_drift_entering_dst() -> None:
    """Test next time expression tenth second pattern no drift entering DST."""
    tz = dt_util.get_time_zone("America/Chicago")
    dt_util.set_default_time_zone(tz)
    tenth_second_pattern = (None, None, "10")
    # Entering DST, clocks go forward
    test_time = datetime(2021, 3, 15, 2, 30, 0, tzinfo=tz, fold=0)
    matching_hours, matching_minutes, matching_seconds = _get_matches(
        *tenth_second_pattern
    )
    next_time = dt_util.find_next_time_expression_time(
        test_time, matching_seconds, matching_minutes, matching_hours
    )
    assert next_time == datetime(2021, 3, 15, 2, 30, 10, tzinfo=tz)
    prev_target = next_time
    for _ in range(1000):
        next_target = dt_util.find_next_time_expression_time(
            prev_target.replace(microsecond=999999) + timedelta(seconds=1),
            matching_seconds,
            matching_minutes,
            matching_hours,
        )
        assert (next_target - prev_target).total_seconds() == 60
        assert next_target.second == 10
        prev_target = next_target
