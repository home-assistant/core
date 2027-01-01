"""Test Home Assistant util methods."""

from datetime import datetime, timedelta
import math
from unittest.mock import MagicMock, patch

import pytest

from homeassistant import util
from homeassistant.util import dt as dt_util


def test_raise_if_invalid_filename() -> None:
    """Test raise_if_invalid_filename."""
    assert util.raise_if_invalid_filename("test") is None

    with pytest.raises(ValueError):
        util.raise_if_invalid_filename("/test")

    with pytest.raises(ValueError):
        util.raise_if_invalid_filename("..test")

    with pytest.raises(ValueError):
        util.raise_if_invalid_filename("\\test")

    with pytest.raises(ValueError):
        util.raise_if_invalid_filename("\\../test")


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("test/path", id="simple_path"),
        pytest.param("X..mp3", id="double_dot_before_extension"),
        pytest.param("Wait...mp3", id="triple_dot_before_extension"),
        pytest.param("dir..name/X..mp3", id="double_dot_in_dir_and_file"),
        pytest.param("foo../bar.mp3", id="trailing_double_dot_dir"),
        pytest.param("..foo.mp3", id="leading_double_dot_file"),
        pytest.param(".", id="single_dot"),
        pytest.param("test/.", id="trailing_single_dot"),
        pytest.param("", id="empty"),
    ],
)
def test_raise_if_invalid_path_valid(path: str) -> None:
    """Test raise_if_invalid_path accepts valid paths."""
    assert util.raise_if_invalid_path(path) is None


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("..", id="parent_only"),
        pytest.param("../x", id="leading_parent"),
        pytest.param("a/../b", id="middle_parent"),
        pytest.param("a/..", id="trailing_parent"),
        pytest.param("..\\x", id="backslash_leading_parent"),
        pytest.param("a\\..\\b", id="backslash_middle_parent"),
        pytest.param("a\\..", id="backslash_trailing_parent"),
        pytest.param("a/..\\b", id="mixed_sep_slash_backslash"),
        pytest.param("a\\../b", id="mixed_sep_backslash_slash"),
        pytest.param(".../test/path", id="triple_dot_segment"),
        pytest.param("~test/path", id="leading_tilde"),
        pytest.param("~/../test/path", id="tilde_with_parent"),
        pytest.param("/home/~evil", id="embedded_tilde"),
    ],
)
def test_raise_if_invalid_path_invalid(path: str) -> None:
    """Test raise_if_invalid_path rejects traversal and tilde paths."""
    with pytest.raises(ValueError):
        util.raise_if_invalid_path(path)


def test_slugify() -> None:
    """Test slugify."""
    assert util.slugify("T-!@#$!#@$!$est") == "t_est"
    assert util.slugify("Test More") == "test_more"
    assert util.slugify("Test_(More)") == "test_more"
    assert util.slugify("Tèst_Mörê") == "test_more"
    assert util.slugify("B8:27:EB:00:00:00") == "b8_27_eb_00_00_00"
    assert util.slugify("test.com") == "test_com"
    assert util.slugify("greg_phone - exp_wayp1") == "greg_phone_exp_wayp1"
    assert (
        util.slugify("We are, we are, a... Test Calendar")
        == "we_are_we_are_a_test_calendar"
    )
    assert util.slugify("Tèst_äöüß_ÄÖÜ") == "test_aouss_aou"
    assert util.slugify("影師嗎") == "ying_shi_ma"
    assert util.slugify("けいふぉんと") == "keihuonto"
    assert util.slugify("$") == "unknown"
    assert util.slugify("Ⓐ") == "a"
    assert util.slugify("ⓑ") == "b"
    assert util.slugify("$$$") == "unknown"
    assert util.slugify("$something") == "something"
    assert util.slugify("") == ""
    assert util.slugify(None) == ""


def test_repr_helper() -> None:
    """Test repr_helper."""
    assert util.repr_helper("A") == "A"
    assert util.repr_helper(5) == "5"
    assert util.repr_helper(True) == "True"
    assert util.repr_helper({"test": 1}) == "test=1"

    tz = dt_util.get_time_zone("Europe/Copenhagen")
    with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", tz):
        assert (
            util.repr_helper(datetime(1986, 7, 9, 12, 0, 0))
            == "1986-07-09T12:00:00+02:00"
        )


def test_convert() -> None:
    """Test convert."""
    assert util.convert("5", int) == 5
    assert util.convert("5", float) == 5.0
    assert util.convert("True", bool) is True
    assert util.convert("NOT A NUMBER", int, 1) == 1
    assert util.convert(None, int, 1) == 1
    assert util.convert(object, int, 1) == 1


@pytest.mark.parametrize(
    ("value", "to_type"),
    [
        pytest.param(math.inf, int, id="inf_to_int"),
        pytest.param(-math.inf, int, id="negative_inf_to_int"),
        pytest.param(10**400, float, id="huge_int_to_float"),
    ],
)
def test_convert_overflow_returns_default(value: float, to_type: type) -> None:
    """Test convert returns the default when the conversion overflows."""
    assert util.convert(value, to_type, 1) == 1


def test_ensure_unique_string() -> None:
    """Test ensure_unique_string."""
    assert util.ensure_unique_string("Beer", ["Beer", "Beer_2"]) == "Beer_3"
    assert util.ensure_unique_string("Beer", ["Wine", "Soda"]) == "Beer"


def test_throttle() -> None:
    """Test the add cooldown decorator."""
    calls1 = []
    calls2 = []

    @util.Throttle(timedelta(seconds=4))
    def test_throttle1():
        calls1.append(1)

    @util.Throttle(timedelta(seconds=4), timedelta(seconds=2))
    def test_throttle2():
        calls2.append(1)

    now = dt_util.utcnow()
    plus3 = now + timedelta(seconds=3)
    plus5 = plus3 + timedelta(seconds=2)

    # Call first time and ensure methods got called
    test_throttle1()
    test_throttle2()

    assert len(calls1) == 1
    assert len(calls2) == 1

    # Call second time. Methods should not get called
    test_throttle1()
    test_throttle2()

    assert len(calls1) == 1
    assert len(calls2) == 1

    # Call again, overriding throttle, only first one should fire
    test_throttle1(no_throttle=True)
    test_throttle2(no_throttle=True)

    assert len(calls1) == 2
    assert len(calls2) == 1

    with patch("homeassistant.util.utcnow", return_value=plus3):
        test_throttle1()
        test_throttle2()

    assert len(calls1) == 2
    assert len(calls2) == 1

    with patch("homeassistant.util.utcnow", return_value=plus5):
        test_throttle1()
        test_throttle2()

    assert len(calls1) == 3
    assert len(calls2) == 2


def test_throttle_refused_no_throttle_call_keeps_cooldown() -> None:
    """Test a no_throttle call refused by limit_no_throttle keeps the cooldown."""
    calls = []

    @util.Throttle(timedelta(seconds=10), timedelta(seconds=5))
    def test_throttle():
        calls.append(1)
        return True

    now = dt_util.utcnow()

    with patch("homeassistant.util.utcnow", return_value=now):
        assert test_throttle() is True

    # Refused by limit_no_throttle, must not restart the min_time cooldown
    with patch("homeassistant.util.utcnow", return_value=now + timedelta(seconds=2)):
        assert test_throttle(no_throttle=True) is None

    with patch("homeassistant.util.utcnow", return_value=now + timedelta(seconds=11)):
        assert test_throttle() is True

    assert len(calls) == 2


def test_throttle_per_instance() -> None:
    """Test that the throttle method is done per instance of a class."""

    class Tester:
        """A tester class for the throttle."""

        @util.Throttle(timedelta(seconds=1))
        def hello(self):
            """Test the throttle."""
            return True

    assert Tester().hello()
    assert Tester().hello()


def test_throttle_on_method() -> None:
    """Test that throttle works when wrapping a method."""

    class Tester:
        """A tester class for the throttle."""

        def hello(self):
            """Test the throttle."""
            return True

    tester = Tester()
    throttled = util.Throttle(timedelta(seconds=1))(tester.hello)

    assert throttled()
    assert throttled() is None


def test_throttle_on_two_method() -> None:
    """Test that throttle works when wrapping two methods."""

    class Tester:
        """A test class for the throttle."""

        @util.Throttle(timedelta(seconds=1))
        def hello(self):
            """Test the throttle."""
            return True

        @util.Throttle(timedelta(seconds=1))
        def goodbye(self):
            """Test the throttle."""
            return True

    tester = Tester()

    assert tester.hello()
    assert tester.goodbye()


@patch.object(util, "random")
def test_get_random_string(mock_random) -> None:
    """Test get random string."""
    results = ["A", "B", "C"]

    def mock_choice(choices):
        return results.pop(0)

    generator = MagicMock()
    generator.choice.side_effect = mock_choice
    mock_random.SystemRandom.return_value = generator

    assert util.get_random_string(length=3) == "ABC"


async def test_throttle_async() -> None:
    """Test Throttle decorator with async method."""

    @util.Throttle(timedelta(seconds=2))
    async def test_method():
        """Only first call should return a value."""
        return True

    assert (await test_method()) is True
    assert (await test_method()) is None

    @util.Throttle(timedelta(seconds=2), timedelta(seconds=0.1))
    async def test_method2():
        """Only first call should return a value."""
        return True

    assert (await test_method2()) is True
    assert (await test_method2()) is None


@pytest.mark.parametrize(
    ("input", "expected"),
    [
        ("fooBar", "foo_bar"),
        ("FooBar", "foo_bar"),
        ("Foobar", "foobar"),
        ("Foo.bar", "foo_bar"),
        ("_foo-Bar", "_foo_bar"),
        ("HTTP", "http"),
        ("HTTPResponse", "http_response"),
        ("iPhone", "i_phone"),
        ("IPAddress", "ip_address"),
        ("IP_Address", "ip_address"),
        ("My IP Address", "my_ip_address"),
        ("LocalIP", "local_ip"),
        ("Python3Thing", "python3_thing"),
        ("mTLS", "m_tls"),
        ("DTrace", "dtrace"),
        ("IPv4", "ipv4"),
        ("ID", "id"),
        ("", ""),
    ],
)
def test_snakecase(input, expected) -> None:
    """Test snake casing a string."""
    assert util.snakecase(input) == expected
