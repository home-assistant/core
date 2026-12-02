"""Tests for alternate calendar providers of the calendar integration."""

import datetime as dt

import pytest
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from homeassistant.components.calendar import (
    AlternateCalendarProvider,
    AlternateDate,
    async_register_alternate_calendar,
)
from homeassistant.components.calendar.alternate_calendar import (
    async_get_alternate_calendars,
    async_listen_alternate_calendars,
)
from homeassistant.components.calendar.const import DATA_ALTERNATE_CALENDARS
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

DAY_1 = dt.date(2026, 2, 18)
DAY_2 = dt.date(2026, 2, 19)
DAY_3 = dt.date(2026, 2, 20)

HIJRI_1 = AlternateDate(
    year=1447,
    month=9,
    day=1,
    month_code="M09",
    month_name="Ramadan",
    text="1 Ramadan 1447 AH",
)
HIJRI_2 = AlternateDate(
    year=1447,
    month=9,
    day=2,
    month_code="M09",
    month_name="Ramadan",
    text="2 Ramadan 1447 AH",
)
HEBREW_1 = AlternateDate(
    year=5786,
    month=6,
    day=1,
    month_code="M06",
    month_name="Adar",
    text="1 Adar 5786",
)


class MockProvider(AlternateCalendarProvider):
    """Alternate calendar provider returning fixed dates."""

    def __init__(
        self,
        calendar_id: str,
        name: str,
        dates: dict[dt.date, AlternateDate | None] | None = None,
    ) -> None:
        """Initialize the provider."""
        self._calendar_id = calendar_id
        self._name = name
        self._dates = dates or {}

    @property
    def calendar_id(self) -> str:
        """Return the calendar id."""
        return self._calendar_id

    @property
    def name(self) -> str:
        """Return the calendar name."""
        return self._name

    def convert_date(self, day: dt.date) -> AlternateDate | None:
        """Return the fixed date for a day."""
        return self._dates.get(day)


async def test_register_and_unregister(hass: HomeAssistant) -> None:
    """Test a provider is available until it is unregistered."""
    provider = MockProvider("hijri", "Hijri")

    unregister = async_register_alternate_calendar(hass, provider)

    assert async_get_alternate_calendars(hass) == {"hijri": provider}

    unregister()

    assert async_get_alternate_calendars(hass) == {}


async def test_register_duplicate_raises(hass: HomeAssistant) -> None:
    """Test registering the same calendar id twice is rejected."""
    async_register_alternate_calendar(hass, MockProvider("hijri", "Hijri"))

    with pytest.raises(ValueError):
        async_register_alternate_calendar(hass, MockProvider("hijri", "Other"))


@pytest.mark.parametrize(
    "reuse_instance",
    [
        pytest.param(False, id="new_instance"),
        pytest.param(True, id="same_instance"),
    ],
)
async def test_stale_unregister_is_noop(
    hass: HomeAssistant, reuse_instance: bool
) -> None:
    """Test an old unregister callback does not remove a newer registration."""
    first = MockProvider("hijri", "Hijri")
    second = first if reuse_instance else MockProvider("hijri", "Hijri")
    unregister_first = async_register_alternate_calendar(hass, first)
    unregister_first()
    async_register_alternate_calendar(hass, second)

    unregister_first()

    assert async_get_alternate_calendars(hass) == {"hijri": second}


async def test_listeners_notified(hass: HomeAssistant) -> None:
    """Test listeners are called on register and unregister until removed."""
    calls = 0

    def listener() -> None:
        nonlocal calls
        calls += 1

    remove_listener = async_listen_alternate_calendars(hass, listener)

    unregister = async_register_alternate_calendar(hass, MockProvider("a", "A"))
    assert calls == 1

    unregister()
    assert calls == 2

    remove_listener()
    async_register_alternate_calendar(hass, MockProvider("b", "B"))
    assert calls == 2


async def test_registration_before_calendar_setup(hass: HomeAssistant) -> None:
    """Test providers can register before the calendar integration is set up."""
    assert "calendar" not in hass.config.components

    provider = MockProvider("hijri", "Hijri")
    async_register_alternate_calendar(hass, provider)

    assert async_get_alternate_calendars(hass) == {"hijri": provider}


class FailingProvider(MockProvider):
    """Alternate calendar provider whose conversion fails."""

    def convert_date(self, day: dt.date) -> AlternateDate | None:
        """Fail to convert."""
        raise ValueError("conversion failed")


@pytest.fixture
async def ws_client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Set up the calendar integration and return a websocket client."""
    assert await async_setup_component(hass, "calendar", {})
    await hass.async_block_till_done()
    return await hass_ws_client(hass)


@pytest.fixture
def providers(hass: HomeAssistant) -> None:
    """Register a Hijri and a Hebrew provider."""
    async_register_alternate_calendar(
        hass,
        MockProvider("hijri", "Hijri", {DAY_1: HIJRI_1, DAY_2: HIJRI_2}),
    )
    async_register_alternate_calendar(
        hass, MockProvider("hebrew", "Hebrew", {DAY_1: HEBREW_1})
    )


async def _subscribe(client: MockHAClientWebSocket) -> int:
    await client.send_json_auto_id({"type": "calendar/alternate_calendars/subscribe"})
    msg = await client.receive_json()
    assert msg["success"]
    return msg["id"]


async def test_subscription_initial_list(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test the subscription sends the registered calendars first."""
    async_register_alternate_calendar(hass, MockProvider("hijri", "Hijri"))
    async_register_alternate_calendar(hass, MockProvider("hebrew", "Hebrew"))

    await _subscribe(ws_client)

    msg = await ws_client.receive_json()
    assert msg["event"] == {
        "calendars": [
            {"calendar_id": "hebrew", "name": "Hebrew"},
            {"calendar_id": "hijri", "name": "Hijri"},
        ]
    }


async def test_subscription_pushes_on_register_and_unregister(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test the subscription pushes the list after every registry change."""
    await _subscribe(ws_client)
    assert (await ws_client.receive_json())["event"] == {"calendars": []}

    unregister = async_register_alternate_calendar(hass, MockProvider("hijri", "Hijri"))
    assert (await ws_client.receive_json())["event"] == {
        "calendars": [{"calendar_id": "hijri", "name": "Hijri"}]
    }

    unregister()
    assert (await ws_client.receive_json())["event"] == {"calendars": []}


async def test_subscription_unsubscribe_removes_listener(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test unsubscribing removes the registry listener."""
    subscription = await _subscribe(ws_client)
    await ws_client.receive_json()

    await ws_client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription}
    )
    assert (await ws_client.receive_json())["success"]

    assert hass.data[DATA_ALTERNATE_CALENDARS].listeners == []


@pytest.mark.usefixtures("providers")
async def test_alternate_dates_range(ws_client: MockHAClientWebSocket) -> None:
    """Test dates are returned for every day and provider."""
    await ws_client.send_json_auto_id(
        {
            "type": "calendar/alternate_dates",
            "start": DAY_1.isoformat(),
            "end": DAY_3.isoformat(),
        }
    )

    msg = await ws_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "2026-02-18": [
            {
                "calendar_id": "hebrew",
                "year": 5786,
                "month": 6,
                "day": 1,
                "month_code": "M06",
                "month_name": "Adar",
                "text": "1 Adar 5786",
            },
            {
                "calendar_id": "hijri",
                "year": 1447,
                "month": 9,
                "day": 1,
                "month_code": "M09",
                "month_name": "Ramadan",
                "text": "1 Ramadan 1447 AH",
            },
        ],
        "2026-02-19": [
            {
                "calendar_id": "hijri",
                "year": 1447,
                "month": 9,
                "day": 2,
                "month_code": "M09",
                "month_name": "Ramadan",
                "text": "2 Ramadan 1447 AH",
            }
        ],
        "2026-02-20": [],
    }


@pytest.mark.usefixtures("providers")
async def test_alternate_dates_filter(ws_client: MockHAClientWebSocket) -> None:
    """Test only the requested calendars are converted."""
    await ws_client.send_json_auto_id(
        {
            "type": "calendar/alternate_dates",
            "start": DAY_1.isoformat(),
            "end": DAY_1.isoformat(),
            "calendar_ids": ["hijri"],
        }
    )

    msg = await ws_client.receive_json()

    assert msg["success"]
    assert [date["calendar_id"] for date in msg["result"]["2026-02-18"]] == ["hijri"]


@pytest.mark.usefixtures("providers")
async def test_alternate_dates_unknown_id(ws_client: MockHAClientWebSocket) -> None:
    """Test requesting an unregistered calendar fails."""
    await ws_client.send_json_auto_id(
        {
            "type": "calendar/alternate_dates",
            "start": DAY_1.isoformat(),
            "end": DAY_1.isoformat(),
            "calendar_ids": ["persian"],
        }
    )

    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"
    assert msg["error"]["translation_key"] == "unknown_alternate_calendar"
    assert msg["error"]["translation_placeholders"] == {"calendar_id": "persian"}


@pytest.mark.usefixtures("providers")
@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param(DAY_2, DAY_1, id="end_before_start"),
        pytest.param(DAY_1, DAY_1 + dt.timedelta(days=92), id="span_too_long"),
    ],
)
async def test_alternate_dates_invalid_range(
    ws_client: MockHAClientWebSocket, start: dt.date, end: dt.date
) -> None:
    """Test ranges that are reversed or too long are rejected."""
    await ws_client.send_json_auto_id(
        {
            "type": "calendar/alternate_dates",
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
    )

    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"
    assert msg["error"]["translation_key"] == "invalid_alternate_date_range"
    assert msg["error"]["translation_placeholders"] == {"max_days": "92"}


@pytest.mark.usefixtures("providers")
async def test_alternate_dates_longest_range(ws_client: MockHAClientWebSocket) -> None:
    """Test the longest allowed range returns every day."""
    await ws_client.send_json_auto_id(
        {
            "type": "calendar/alternate_dates",
            "start": DAY_1.isoformat(),
            "end": (DAY_1 + dt.timedelta(days=91)).isoformat(),
        }
    )

    msg = await ws_client.receive_json()

    assert msg["success"]
    assert len(msg["result"]) == 92


@pytest.mark.usefixtures("providers")
async def test_alternate_dates_duplicate_ids_rejected(
    ws_client: MockHAClientWebSocket,
) -> None:
    """Test duplicate calendar ids fail validation."""
    await ws_client.send_json_auto_id(
        {
            "type": "calendar/alternate_dates",
            "start": DAY_1.isoformat(),
            "end": DAY_1.isoformat(),
            "calendar_ids": ["hijri", "hijri"],
        }
    )

    msg = await ws_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_alternate_dates_provider_error(
    hass: HomeAssistant, ws_client: MockHAClientWebSocket
) -> None:
    """Test a failing provider fails only that request."""
    async_register_alternate_calendar(hass, FailingProvider("broken", "Broken"))
    request = {
        "type": "calendar/alternate_dates",
        "start": DAY_1.isoformat(),
        "end": DAY_1.isoformat(),
    }

    await ws_client.send_json_auto_id({**request, "calendar_ids": ["broken"]})
    assert not (await ws_client.receive_json())["success"]

    async_register_alternate_calendar(
        hass, MockProvider("hijri", "Hijri", {DAY_1: HIJRI_1})
    )
    await ws_client.send_json_auto_id({**request, "calendar_ids": ["hijri"]})
    assert (await ws_client.receive_json())["success"]
