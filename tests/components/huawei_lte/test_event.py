"""Tests for the Huawei LTE event platform."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from huawei_lte_api.exceptions import (
    ResponseErrorLoginRequiredException,
    ResponseErrorNotSupportedException,
    ResponseErrorSystemBusyException,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from requests.exceptions import ReadTimeout

from homeassistant.components.huawei_lte import SCAN_INTERVAL
from homeassistant.components.huawei_lte.const import (
    CONF_UNAUTHENTICATED_MODE,
    DOMAIN,
    SMS_LIST_PAGE_SIZE,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_URL,
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import magic_client

ENTITY_ID = "event.test_router_sms_received"


def _message(index: int, date: str, sms_type: str = "1") -> dict[str, str]:
    return {
        "Index": str(index),
        "Smstat": "0",
        "Phone": "+1234567890",
        "Content": f"Message {index}",
        "Date": date,
        "SmsType": sms_type,
    }


def _inbox(*messages: dict[str, str]) -> dict[str, Any]:
    return {"Count": str(len(messages)), "Messages": {"Message": list(messages)}}


OLD = _message(1, "2026-01-01 10:00:00")
FULL_PAGE = [
    _message(index, f"2026-01-02 10:00:{index:02}")
    for index in range(100, 100 + SMS_LIST_PAGE_SIZE)
]


async def _setup(
    hass: HomeAssistant, client: MagicMock, options: dict[str, Any] | None = None
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_URL: "http://huawei-lte.example.com"},
        options=options or {},
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.huawei_lte.Connection", MagicMock()),
        patch("homeassistant.components.huawei_lte.Client", return_value=client),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _received_ids(events: list[Event]) -> list[int]:
    """Return the message ids of the triggered events, oldest first."""
    # The state is the time of the last event, so it changes once per trigger
    return [
        event.data["new_state"].attributes["sms_id"]
        for event in events
        if event.data["entity_id"] == ENTITY_ID
        and "sms_id" in event.data["new_state"].attributes
        and event.data["old_state"].state != event.data["new_state"].state
    ]


async def test_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity is disabled by default and the inbox is then not read."""
    client = magic_client()
    await _setup(hass, client)
    await _poll(hass, freezer)

    entity_entry = entity_registry.async_get(ENTITY_ID)
    assert entity_entry
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    client.sms.get_sms_list.assert_not_called()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unauthenticated_mode(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test no entity is created in unauthenticated mode."""
    await _setup(hass, magic_client(), {CONF_UNAUTHENTICATED_MODE: True})

    assert entity_registry.async_get(ENTITY_ID) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("first_inbox", "second_inbox", "expected_ids"),
    [
        pytest.param([OLD], [OLD], [], id="nothing_new"),
        pytest.param(
            [],
            [
                _message(3, "2026-01-03 10:00:00"),
                _message(2, "2026-01-02 10:00:00"),
            ],
            [2, 3],
            id="several_new_oldest_first",
        ),
        pytest.param(
            [OLD],
            [_message(1, "2026-01-02 10:00:00")],
            [1],
            id="reused_index",
        ),
        pytest.param(
            [OLD],
            [{**OLD, "Content": "Another message"}],
            [1],
            id="reused_index_same_date",
        ),
        pytest.param(
            FULL_PAGE,
            [*FULL_PAGE[1:], OLD],
            [],
            id="old_message_slides_into_full_page",
        ),
        # The parts of a long SMS share their date
        pytest.param(
            FULL_PAGE,
            [*FULL_PAGE[1:], _message(2, FULL_PAGE[0]["Date"])],
            [],
            id="same_date_as_oldest_slides_into_full_page",
        ),
        pytest.param(
            FULL_PAGE,
            [_message(2, "2026-01-03 10:00:00"), *FULL_PAGE[:-1]],
            [2],
            id="new_message_on_full_page",
        ),
        pytest.param(
            [],
            [
                _message(2, "2026-01-02 10:00:00", "7"),
                _message(3, "2026-01-02 10:00:00", "8"),
            ],
            [],
            id="delivery_reports",
        ),
    ],
)
async def test_new_messages(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    first_inbox: list[dict[str, str]],
    second_inbox: list[dict[str, str]],
    expected_ids: list[int],
) -> None:
    """Test an event is triggered for each message not seen before."""
    client = magic_client()
    client.sms.get_sms_list.return_value = _inbox(*first_inbox)
    await _setup(hass, client)
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    client.sms.get_sms_list.return_value = _inbox(*second_inbox)
    await _poll(hass, freezer)
    await _poll(hass, freezer)

    assert _received_ids(events) == expected_ids


PART_1 = _message(2, "2026-01-02 10:00:00", "2")
PART_2 = _message(3, "2026-01-02 10:00:00", "2")
SINGLE = _message(4, "2026-01-03 10:00:00")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("inboxes", "expected"),
    [
        pytest.param([[PART_2, PART_1]], [], id="held"),
        pytest.param(
            [[PART_2, PART_1], [PART_2, PART_1]],
            [([2, 3], "Message 2Message 3")],
            id="all_parts_at_once",
        ),
        pytest.param(
            [[PART_1], [PART_2, PART_1], [PART_2, PART_1], [PART_2, PART_1]],
            [([2, 3], "Message 2Message 3")],
            id="parts_over_two_polls",
        ),
        pytest.param(
            [[SINGLE, PART_1]],
            [([4], "Message 4")],
            id="single_not_delayed",
        ),
        pytest.param(
            [[PART_2, PART_1], []],
            [([], "Message 2Message 3")],
            id="deleted_while_held",
        ),
        pytest.param(
            [
                [PART_2, PART_1],
                [{**PART_1, "Content": "Other", "SmsType": "1"}, PART_2],
            ],
            [([2], "Other"), ([3], "Message 2Message 3")],
            id="index_reused_same_date",
        ),
        pytest.param(
            [
                [PART_1],
                [PART_2, _message(2, "2026-01-03 10:00:00", "2")],
                [PART_2, _message(2, "2026-01-03 10:00:00", "2")],
            ],
            [([3], "Message 2Message 3"), ([2], "Message 2")],
            id="index_reused_by_long_message",
        ),
        pytest.param(
            [[PART_2, PART_1], [_message(2, "2026-01-03 10:00:00"), PART_2]],
            [([3], "Message 2Message 3"), ([2], "Message 2")],
            id="index_reused_while_held",
        ),
        pytest.param(
            [[PART_1], [_message(2, "2026-01-03 10:00:00")]],
            [([], "Message 2"), ([2], "Message 2")],
            id="all_indexes_reused_while_held",
        ),
    ],
)
async def test_multipart_messages(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    inboxes: list[list[dict[str, str]]],
    expected: list[tuple[list[int], str]],
) -> None:
    """Test a long message triggers one event once no more parts arrive."""
    client = magic_client()
    client.sms.get_sms_list.return_value = _inbox()
    await _setup(hass, client)
    await _poll(hass, freezer)
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    for inbox in inboxes:
        client.sms.get_sms_list.return_value = _inbox(*inbox)
        await _poll(hass, freezer)

    assert [
        (
            event.data["new_state"].attributes["sms_ids"],
            event.data["new_state"].attributes["content"],
        )
        for event in events
        if event.data["entity_id"] == ENTITY_ID
        and "sms_ids" in event.data["new_state"].attributes
        and event.data["old_state"].state != event.data["new_state"].state
    ] == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_multipart_part_at_full_page_cutoff(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a part is not dropped when a held part is the oldest of a full page."""
    client = magic_client()
    client.sms.get_sms_list.return_value = _inbox(*FULL_PAGE[1:], OLD)
    await _setup(hass, client)
    await _poll(hass, freezer)
    client.sms.get_sms_list.return_value = _inbox(*FULL_PAGE[1:], PART_1)
    await _poll(hass, freezer)

    for _ in range(2):
        client.sms.get_sms_list.return_value = _inbox(*FULL_PAGE[2:], PART_2, PART_1)
        await _poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes["sms_ids"] == [2, 3]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_multipart_failed_poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test held parts survive a failed poll."""
    client = magic_client()
    client.sms.get_sms_list.return_value = _inbox()
    await _setup(hass, client)
    await _poll(hass, freezer)
    client.sms.get_sms_list.return_value = _inbox(PART_2, PART_1)
    await _poll(hass, freezer)

    client.sms.get_sms_list.side_effect = ReadTimeout()
    await _poll(hass, freezer)

    client.sms.get_sms_list.side_effect = None
    client.sms.get_sms_list.return_value = _inbox(PART_2, PART_1)
    await _poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes["sms_ids"] == [2, 3]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_event_attributes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the event carries the message."""
    client = magic_client()
    await _setup(hass, client)
    await _poll(hass, freezer)

    client.sms.get_sms_list.return_value = _inbox(OLD)
    await _poll(hass, freezer)

    attributes = hass.states.get(ENTITY_ID).attributes
    assert attributes["event_type"] == "received"
    assert attributes["sms_id"] == 1
    assert attributes["phone"] == "+1234567890"
    assert attributes["content"] == "Message 1"
    assert attributes["date"] == "2026-01-01 10:00:00"
    client.sms.get_sms_list.assert_called_with(read_count=SMS_LIST_PAGE_SIZE)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ReadTimeout(), id="timeout"),
        pytest.param(ResponseErrorSystemBusyException("Busy", 100004), id="busy"),
    ],
)
async def test_inbox_failure(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception
) -> None:
    """Test a failing inbox only makes the SMS entity unavailable."""
    client = magic_client()
    client.sms.get_sms_list.side_effect = error
    await _setup(hass, client)
    await _poll(hass, freezer)

    client.dial_up.mobile_dataswitch.return_value = {"dataswitch": "0"}
    await _poll(hass, freezer)

    client.sms.get_sms_list.assert_called()
    assert hass.states.get("switch.test_router_mobile_data").state == STATE_OFF
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_inbox_recovery(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the entity recovers without repeating or losing messages."""
    client = magic_client()
    await _setup(hass, client)
    await _poll(hass, freezer)
    client.sms.get_sms_list.return_value = _inbox(OLD)
    await _poll(hass, freezer)

    client.sms.get_sms_list.side_effect = ReadTimeout()
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    client.sms.get_sms_list.side_effect = None
    client.sms.get_sms_list.return_value = _inbox(
        _message(2, "2026-01-02 10:00:00"), OLD
    )
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    await _poll(hass, freezer)

    changes = [
        (
            event.data["old_state"].state == STATE_UNAVAILABLE,
            event.data["new_state"].attributes["sms_id"],
        )
        for event in events
        if event.data["entity_id"] == ENTITY_ID
    ]
    # The last event is restored first, as triggers ignore changes from unavailable
    assert changes == [(True, 1), (False, 2)]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            ResponseErrorLoginRequiredException("Login required", 100003),
            id="login_required",
        ),
        pytest.param(
            ResponseErrorNotSupportedException("No support", 100002),
            id="unsupported",
        ),
    ],
)
async def test_unavailable_after_success(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception
) -> None:
    """Test errors handled by the router also make the entity unavailable."""
    client = magic_client()
    await _setup(hass, client)
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE

    client.sms.get_sms_list.side_effect = error
    await _poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_overlapping_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a refresh during a slow inbox poll keeps the entity available."""
    client = magic_client()
    entry = await _setup(hass, client)
    await _poll(hass, freezer)

    def _slow_get_sms_list(**kwargs: int) -> dict[str, Any]:
        entry.runtime_data.update()
        # Let the signal of that refresh be handled while this poll is pending
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), hass.loop).result()
        return _inbox()

    client.sms.get_sms_list.side_effect = _slow_get_sms_list
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    await _poll(hass, freezer)

    assert not [
        event
        for event in events
        if event.data["entity_id"] == ENTITY_ID
        and event.data["new_state"].state == STATE_UNAVAILABLE
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_unsupported(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Test the entity is unavailable if the router cannot list messages."""
    client = magic_client()
    client.sms.get_sms_list.side_effect = ResponseErrorNotSupportedException(
        "No support", 100002
    )
    entry = await _setup(hass, client)
    await _poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_messages_redacted_in_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test phone numbers and message contents are redacted."""
    client = magic_client()
    client.sms.get_sms_list.return_value = _inbox(OLD)
    entry = await _setup(hass, client)
    await _poll(hass, freezer)

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    message = result["router"]["sms_sms_list"]["Messages"]["Message"][0]
    assert message["Phone"] == "**REDACTED**"
    assert message["Content"] == "**REDACTED**"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_multipart_overlapping_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a refresh during a slow inbox poll does not release held parts."""
    client = magic_client()
    client.sms.get_sms_list.return_value = _inbox()
    entry = await _setup(hass, client)
    await _poll(hass, freezer)
    client.sms.get_sms_list.return_value = _inbox(PART_1)
    await _poll(hass, freezer)

    def _slow_get_sms_list(**kwargs: int) -> dict[str, Any]:
        entry.runtime_data.update()
        # Let the signal of that refresh be handled while this poll is pending
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), hass.loop).result()
        return _inbox(PART_2, PART_1)

    client.sms.get_sms_list.side_effect = _slow_get_sms_list
    await _poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN
