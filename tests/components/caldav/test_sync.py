"""Test CalDAV calendar synchronization with a synthetic DAV collection."""

import asyncio
from datetime import datetime, timedelta
import threading
from unittest.mock import Mock

from caldav.calendarobjectresource import Event
from caldav.collection import Calendar
from caldav.davclient import DAVClient
from caldav.lib.error import DAVError, RateLimitError
from caldav.lib.http_sync import requests as caldav_requests
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
from requests_mock import Mocker

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

URL = "https://example.com/events/"
ENTITY_ID = "calendar.example"
TOKEN = "https://example.com/sync/1"
HEADERS = {"Content-Type": "application/xml; charset=utf-8"}

pytestmark = pytest.mark.freeze_time("2026-01-05 12:00:00+00:00")


@pytest.fixture
def platforms() -> list[Platform]:
    """Set up only the calendar platform."""
    return [Platform.CALENDAR]


@pytest.fixture
def calendars(requests_mock: Mocker) -> list[Mock]:
    """Use the pinned DAV client to parse discovery and change reports."""
    requests_mock.register_uri(
        "PROPFIND",
        URL,
        status_code=207,
        headers=HEADERS,
        text=f"""<multistatus xmlns="DAV:"><response><href>/events/</href>
        <propstat><prop><sync-token>{TOKEN}</sync-token></prop>
        <status>HTTP/1.1 200 OK</status></propstat></response></multistatus>""",
    )
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text=f'<multistatus xmlns="DAV:"><sync-token>{TOKEN}</sync-token></multistatus>',
    )
    source = Calendar(client=DAVClient(url=URL), url=URL, id="example")
    calendar = Mock(wraps=source, url=source.url, id=source.id)
    calendar.get_display_name.return_value = "Example"
    calendar.get_supported_components.return_value = ["VEVENT"]
    calendar.search.return_value = []
    return [calendar]


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int = 15 * 60
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _event(uid: str, start: str, end: str, recurrence: str = "") -> Event:
    return Event(
        data=f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:{uid}
DTSTART:202601{start}Z
DTEND:202601{end}Z
SUMMARY:{uid}
{recurrence}END:VEVENT
END:VCALENDAR
"""
    )


async def _subscribe(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, day: int
) -> MockHAClientWebSocket:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "calendar/event/subscribe",
            "entity_id": ENTITY_ID,
            "start": f"2026-01-{day:02}T00:00:00+00:00",
            "end": f"2026-01-{day + 1:02}T00:00:00+00:00",
        }
    )
    assert (await client.receive_json())["success"]
    return client


async def test_default_poll_interval(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Token support must not increase the default polling frequency."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    await _tick(hass, freezer, 14 * 60)
    assert not requests_mock.called
    await _tick(hass, freezer, 60)
    assert [req.method for req in requests_mock.request_history] == ["REPORT"]
    assert calendars[0].search.call_count == 1


@pytest.fixture
def short_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep simulated clock jumps shorter than the WebSocket heartbeat."""
    monkeypatch.setattr(
        "homeassistant.components.caldav.coordinator.MIN_TIME_BETWEEN_UPDATES",
        timedelta(seconds=5),
    )


@pytest.mark.usefixtures("short_poll")
async def test_idle_with_two_subscribers(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """One scheduled report, no idle range searches."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    for _ in range(2):
        client = await _subscribe(hass, hass_ws_client, 5)
        assert (await client.receive_json())["event"]["events"] == []
    calendars[0].search.reset_mock()
    requests_mock.reset_mock()
    await _tick(hass, freezer, 5)
    assert [req.method for req in requests_mock.request_history] == ["REPORT"]
    assert TOKEN in requests_mock.last_request.text
    calendars[0].search.assert_not_called()


async def test_manual_update(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An update_entity action can pick up an edit before the scheduled poll."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    await _tick(hass, freezer, 60)
    assert not requests_mock.called
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text='<multistatus xmlns="DAV:"><sync-token>urn:new</sync-token></multistatus>',
    )
    calendars[0].search.return_value = [_event("new", "05T130000", "05T140000")]
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        target={"entity_id": ENTITY_ID},
        blocking=True,
    )
    assert [req.method for req in requests_mock.request_history] == ["REPORT"]
    assert hass.states.get(ENTITY_ID).attributes["message"] == "new"


async def test_event_transitions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Advance even when the first event ends during an unchanged sync report."""
    calendars[0].search.return_value = [
        _event("first", "05T121500", "05T123001"),
        _event("second", "05T123001", "05T130000"),
    ]
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    await _tick(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert calendars[0].search.call_count == 1

    def slow_report(request: object, context: object) -> str:
        freezer.tick(timedelta(seconds=1))
        return (
            f'<multistatus xmlns="DAV:"><sync-token>{TOKEN}</sync-token></multistatus>'
        )

    requests_mock.register_uri(
        "REPORT", URL, status_code=207, headers=HEADERS, text=slow_report
    )
    await _tick(hass, freezer)
    assert hass.states.get(ENTITY_ID).attributes["message"] == "second"
    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_day_rollover(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """An empty search window is not valid on the next day."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    calendars[0].search.return_value = [_event("tomorrow", "06T130000", "06T140000")]
    await _tick(hass, freezer, 24 * 3600)
    assert hass.states.get(ENTITY_ID).attributes["message"] == "tomorrow"


@pytest.mark.usefixtures("short_poll")
async def test_changes_outside_next_event(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    requests_mock: Mocker,
) -> None:
    """Publish a new event, a moved occurrence and a deletion across two ranges."""
    first = _event("first", "05T130000", "05T140000")
    events = [first]

    def search(
        *, start: datetime, end: datetime, event: bool, expand: bool
    ) -> list[Event]:
        return [
            item
            for item in events
            if start <= item.vobject_instance.vevent.dtstart.value < end
        ]

    calendars[0].search.side_effect = search
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    left = await _subscribe(hass, hass_ws_client, 6)
    right = await _subscribe(hass, hass_ws_client, 7)
    assert (await left.receive_json())["event"]["events"] == []
    assert (await right.receive_json())["event"]["events"] == []
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text=f"""<multistatus xmlns="DAV:"><response><href>/events/later.ics</href>
        <propstat><prop><getetag>"2"</getetag></prop><status>HTTP/1.1 200 OK</status></propstat>
        </response><sync-token>{TOKEN}</sync-token></multistatus>""",
    )
    events.append(_event("later", "06T130000", "06T140000"))
    await _tick(hass, freezer, 5)
    assert calendars[0].search.call_count == 6
    assert (await left.receive_json())["event"]["events"][0]["uid"] == "later"
    assert (await right.receive_json())["event"]["events"] == []
    events[1] = _event(
        "later", "07T130000", "07T140000", "RECURRENCE-ID:20260106T130000Z\n"
    )
    await _tick(hass, freezer, 5)
    assert (await left.receive_json())["event"]["events"] == []
    assert (await right.receive_json())["event"]["events"][0][
        "recurrence_id"
    ] == "2026-01-06 13:00:00+00:00"
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text=f"""<multistatus xmlns="DAV:"><response><href>/events/later.ics</href>
        <status>HTTP/1.1 404 Not Found</status></response><sync-token>{TOKEN}</sync-token></multistatus>""",
    )
    events.pop()
    await _tick(hass, freezer, 5)
    assert (await right.receive_json())["event"]["events"] == []
    assert hass.states.get(ENTITY_ID).attributes["message"] == "first"


async def test_create_refreshes_immediately(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
) -> None:
    """Do not wait for the next report when HA creates an event."""
    calendar = calendars[0]
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    calendar.add_event.return_value = None
    calendar.search.return_value = [_event("created", "05T130000", "05T140000")]
    await hass.services.async_call(
        "calendar",
        "create_event",
        {
            "summary": "created",
            "start_date_time": "2026-01-05T13:00:00+00:00",
            "end_date_time": "2026-01-05T14:00:00+00:00",
        },
        target={"entity_id": ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes["message"] == "created"


async def test_expired_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    requests_mock: Mocker,
) -> None:
    """Rebaseline before searching when the server forgets its token."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=403,
        headers=HEADERS,
        text='<error xmlns="DAV:"><valid-sync-token/></error>',
    )
    calendars[0].search.return_value = [_event("external", "05T130000", "05T140000")]
    await _tick(hass, freezer)
    assert [req.method for req in requests_mock.request_history] == [
        "REPORT",
        "PROPFIND",
    ]
    assert hass.states.get(ENTITY_ID).attributes["message"] == "external"


@pytest.mark.parametrize("status", [403, 405, 501])
async def test_unsupported_reports(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    requests_mock: Mocker,
    status: int,
) -> None:
    """A token property alone does not guarantee REPORT support."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=status,
        headers=HEADERS,
        text='<error xmlns="DAV:"><supported-report/></error>'
        if status == 403
        else '<error xmlns="DAV:"/>',
    )
    await _tick(hass, freezer)
    assert calendars[0].search.call_count == 2
    await _tick(hass, freezer, 14 * 60)
    assert calendars[0].search.call_count == 2
    await _tick(hass, freezer, 60)
    assert calendars[0].search.call_count == 3
    assert requests_mock.call_count == 1


async def test_temporary_report_failure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    requests_mock: Mocker,
) -> None:
    """A broken connection must not permanently disable change detection."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.register_uri(
        "REPORT", URL, exc=caldav_requests.exceptions.ConnectionError()
    )
    await _tick(hass, freezer)
    assert calendars[0].search.call_count == 2
    await _tick(hass, freezer, 15 * 60)
    assert requests_mock.last_request.method == "PROPFIND"
    assert calendars[0].search.call_count == 3
    await _tick(hass, freezer)
    assert requests_mock.last_request.method == "REPORT"


async def test_rate_limited_report(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    requests_mock: Mocker,
) -> None:
    """Respect Retry-After instead of issuing a fallback search."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    requests_mock.register_uri(
        "REPORT",
        URL,
        [
            {"status_code": 429, "headers": {"Retry-After": "1800"}},
            {
                "status_code": 207,
                "headers": HEADERS,
                "text": f'<multistatus xmlns="DAV:"><sync-token>{TOKEN}</sync-token></multistatus>',
            },
        ],
    )
    await _tick(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    await _tick(hass, freezer)
    assert requests_mock.call_count == 1
    assert calendars[0].search.call_count == 1
    await _tick(hass, freezer)
    assert requests_mock.call_count == 2
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_failed_search_retains_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    requests_mock: Mocker,
) -> None:
    """Do not acknowledge a changed token until the next-event search succeeds."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text='<multistatus xmlns="DAV:"><sync-token>urn:second</sync-token></multistatus>',
    )
    calendars[0].search.side_effect = [
        DAVError(),
        [_event("retry", "05T140000", "05T150000")],
    ]
    await _tick(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    await _tick(hass, freezer)
    assert TOKEN in requests_mock.last_request.text
    assert hass.states.get(ENTITY_ID).attributes["message"] == "retry"
    await _tick(hass, freezer)
    assert "urn:second" in requests_mock.last_request.text
    assert calendars[0].search.call_count == 3


@pytest.mark.parametrize(
    "error",
    [
        DAVError(),
        RateLimitError(retry_after_seconds=10),
        HomeAssistantError("Invalid event"),
    ],
)
@pytest.mark.usefixtures("short_poll")
async def test_failed_subscriber_retries(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    requests_mock: Mocker,
    error: DAVError | HomeAssistantError,
) -> None:
    """A failed subscription read is retried even if nothing else changes."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    client = await _subscribe(hass, hass_ws_client, 5)
    assert (await client.receive_json())["event"]["events"] == []
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text='<multistatus xmlns="DAV:"><sync-token>urn:second</sync-token></multistatus>',
    )
    event = _event("retry", "05T140000", "05T150000")
    calendars[0].search.side_effect = [[event], error, [event], [event]]
    await _tick(hass, freezer, 5)
    assert (await client.receive_json())["event"]["events"] is None
    await _tick(hass, freezer, 10)
    assert calendars[0].search.call_count == 6
    assert (await client.receive_json())["event"]["events"][0]["summary"] == "retry"


async def test_without_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    requests_mock: Mocker,
) -> None:
    """No sync property means normal 15-minute searches, not full sync reports."""
    requests_mock.register_uri(
        "PROPFIND",
        URL,
        status_code=207,
        headers=HEADERS,
        text="""<multistatus xmlns="DAV:"><response><href>/events/</href>
        <propstat><prop><sync-token/></prop><status>HTTP/1.1 404 Not Found</status></propstat>
        </response></multistatus>""",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    await _tick(hass, freezer, 14 * 60)
    assert calendars[0].search.call_count == 1
    await _tick(hass, freezer, 60)
    assert calendars[0].search.call_count == 2
    assert not requests_mock.called


@pytest.mark.usefixtures("short_poll")
async def test_slow_subscription_does_not_overwrite_edit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    requests_mock: Mocker,
) -> None:
    """Finish a pending initial snapshot before delivering a newer revision."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.register_uri(
        "REPORT",
        URL,
        status_code=207,
        headers=HEADERS,
        text='<multistatus xmlns="DAV:"><sync-token>urn:new</sync-token></multistatus>',
    )
    started = asyncio.Event()
    release = threading.Event()

    def search(
        *, start: datetime, end: datetime, event: bool, expand: bool
    ) -> list[Event]:
        if not started.is_set():
            hass.loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            return []
        return [_event("new", "05T130000", "05T140000")]

    calendars[0].search.side_effect = search
    client = await _subscribe(hass, hass_ws_client, 5)
    await started.wait()
    try:
        freezer.tick(timedelta(seconds=5))
        async_fire_time_changed(hass)
        await hass.async_add_executor_job(lambda: None)
        assert calendars[0].search.call_count == 2
    finally:
        release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (await client.receive_json())["event"]["events"] == []
    assert (await client.receive_json())["event"]["events"][0]["summary"] == "new"


async def test_silent_miss_is_bounded(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Recover a silently incomplete DAV search without needing a new edit."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    calendars[0].search.return_value = [_event("missed", "05T140000", "05T150000")]
    await _tick(hass, freezer, 45 * 60)
    assert calendars[0].search.call_count == 1
    await _tick(hass, freezer)
    assert hass.states.get(ENTITY_ID).attributes["message"] == "missed"


async def test_persistent_range_error_is_bounded(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frequent refreshes should not retry a failing range indefinitely."""
    config_entry.add_to_hass(hass)
    with monkeypatch.context() as patch:
        patch.setattr(
            "homeassistant.components.caldav.coordinator.MIN_TIME_BETWEEN_UPDATES",
            timedelta(seconds=5),
        )
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    calendars[0].search.side_effect = [DAVError(), [], DAVError(), [], DAVError()]
    client = await _subscribe(hass, hass_ws_client, 5)
    assert (await client.receive_json())["event"]["events"] is None
    await _tick(hass, freezer, 5)
    assert (await client.receive_json())["event"]["events"] is None
    await _tick(hass, freezer, 5)
    assert calendars[0].search.call_count == 4


async def test_clock_rollback(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The second 01:15 is in the future during the first 01:45."""
    await hass.config.async_set_time_zone("America/New_York")
    freezer.move_to("2026-11-01 05:45:00+00:00")
    calendars[0].search.return_value = [
        Event(
            data="""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:fold
DTSTART:20261101T061500Z
DTEND:20261101T063000Z
SUMMARY:fold
END:VEVENT
END:VCALENDAR
"""
        )
    ]
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    await _tick(hass, freezer, 35 * 60)
    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_reload_reads_a_fresh_baseline(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    calendars: list[Mock],
    requests_mock: Mocker,
) -> None:
    """Reloading does not reuse a token after losing the matching snapshot."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    requests_mock.reset_mock()
    calendars[0].search.return_value = [_event("reloaded", "05T140000", "05T150000")]
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    assert [req.method for req in requests_mock.request_history] == ["PROPFIND"]
    assert hass.states.get(ENTITY_ID).attributes["message"] == "reloaded"
