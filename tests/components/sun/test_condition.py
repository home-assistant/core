"""The tests for sun conditions."""

from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from typing import Any

from freezegun import freeze_time
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import automation
from homeassistant.components.sun import DOMAIN
from homeassistant.components.sun.const import SunEntityStateAttribute
from homeassistant.const import SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er, trace
from homeassistant.helpers.condition import async_validate_condition_config
from homeassistant.helpers.sun import get_astral_event_next
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

# San Diego (default test location), Kotzebue, Alaska (just inside the Arctic
# Circle - brief midnight sun in June) and Longyearbyen, Svalbard (deep polar -
# long polar night in December).
_SAN_DIEGO = (32.87336, -117.22743, "US/Pacific")
_KOTZEBUE = (66.8983, -162.5966, "America/Anchorage")
_SVALBARD = (78.22, 15.65, "Europe/Oslo")

_TWILIGHT_TYPES = ("any", "civil", "nautical", "astronomical")


@pytest.fixture
def sun_entity_id(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> str:
    """Register the sun entity under an entity ID other than its default."""
    config_entry = MockConfigEntry(domain=DOMAIN)
    config_entry.add_to_hass(hass)
    return entity_registry.async_get_or_create(
        DOMAIN,
        DOMAIN,
        config_entry.entry_id,
        config_entry=config_entry,
        suggested_object_id="renamed_sun",
    ).entity_id


@pytest.fixture(autouse=True)
def prepare_condition_trace() -> None:
    """Clear previous trace."""
    trace.trace_clear()


def _find_run_id(traces, trace_type, item_id, now=None):
    """Find newest run_id for a script or automation, or the one started at now."""
    for _trace in reversed(traces):
        if (
            _trace["domain"] == trace_type
            and _trace["item_id"] == item_id
            and (
                now is None
                or dt_util.parse_datetime(_trace["timestamp"]["start"]) == now
            )
        ):
            return _trace["run_id"]

    return None


async def _get_automation_condition_trace(hass_ws_client, automation_id, now=None):
    """Return the condition trace for a given automation."""
    msg_id = 1

    def next_id():
        nonlocal msg_id
        msg_id += 1
        return msg_id

    client = await hass_ws_client()

    # List traces
    await client.send_json(
        {"id": next_id(), "type": "trace/list", "domain": "automation"}
    )
    response = await client.receive_json()
    assert response["success"]
    run_id = _find_run_id(response["result"], "automation", automation_id, now)

    # Get trace
    await client.send_json(
        {
            "id": next_id(),
            "type": "trace/get",
            "domain": "automation",
            "item_id": "sun",
            "run_id": run_id,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    trace = response["result"]
    assert len(trace["trace"]["condition/0"]) == 1
    return trace["trace"]["condition/0"][0]


async def assert_automation_condition_trace(
    hass_ws_client, automation_id, expected, now=None
):
    """Test the result of automation condition.

    Pass now when the frozen time moved backwards, so the newest trace is not last.
    """
    condition_trace = await _get_automation_condition_trace(
        hass_ws_client, automation_id, now
    )
    assert condition_trace["result"] == expected


async def test_if_action_before_sunrise_no_offset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was before sunrise.

    Before sunrise is true from midnight until sunset, local time.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"before": SUN_EVENT_SUNRISE},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunrise + 1s -> 'before sunrise' not true
    now = datetime(2015, 9, 16, 13, 33, 19, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T13:33:18.342542+00:00"},
    )

    # now = sunrise -> 'before sunrise' true
    now = datetime(2015, 9, 16, 13, 33, 18, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-16T13:33:18.342542+00:00"},
        now=now,
    )

    # now = local midnight -> 'before sunrise' true
    now = datetime(2015, 9, 16, 7, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-16T13:33:18.342542+00:00"},
        now=now,
    )

    # now = local midnight - 1s -> 'before sunrise' not true
    now = datetime(2015, 9, 17, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T13:33:18.342542+00:00"},
    )


async def test_if_action_after_sunrise_no_offset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was after sunrise.

    After sunrise is true from sunrise until midnight, local time.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": SUN_EVENT_SUNRISE},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunrise - 1s -> 'after sunrise' not true
    now = datetime(2015, 9, 16, 13, 33, 17, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-16T13:33:18.342542+00:00"},
    )

    # now = sunrise + 1s -> 'after sunrise' true
    now = datetime(2015, 9, 16, 13, 33, 19, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T13:33:18.342542+00:00"},
    )

    # now = local midnight -> 'after sunrise' not true
    now = datetime(2015, 9, 16, 7, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-16T13:33:18.342542+00:00"},
        now=now,
    )

    # now = local midnight - 1s -> 'after sunrise' true
    now = datetime(2015, 9, 17, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T13:33:18.342542+00:00"},
    )


async def test_if_action_before_sunrise_with_offset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was before sunrise with offset.

    Before sunrise is true from midnight until sunset, local time.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {
                        "before": SUN_EVENT_SUNRISE,
                        "before_offset": "+1:00:00",
                    },
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunrise + 1s + 1h -> 'before sunrise' with offset +1h not true
    now = datetime(2015, 9, 16, 14, 33, 19, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = sunrise + 1h -> 'before sunrise' with offset +1h true
    now = datetime(2015, 9, 16, 14, 33, 18, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = UTC midnight -> 'before sunrise' with offset +1h not true
    now = datetime(2015, 9, 17, 0, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = UTC midnight - 1s -> 'before sunrise' with offset +1h not true
    now = datetime(2015, 9, 16, 23, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = local midnight -> 'before sunrise' with offset +1h true
    now = datetime(2015, 9, 16, 7, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = local midnight - 1s -> 'before sunrise' with offset +1h not true
    now = datetime(2015, 9, 17, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = sunset -> 'before sunrise' with offset +1h not true
    now = datetime(2015, 9, 17, 1, 53, 45, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = sunset -1s -> 'before sunrise' with offset +1h not true
    now = datetime(2015, 9, 17, 1, 53, 44, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )


async def test_if_action_before_sunset_with_offset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was before sunset with offset.

    Before sunset is true from midnight until sunset, local time.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"before": "sunset", "before_offset": "+1:00:00"},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = local midnight -> 'before sunset' with offset +1h true
    now = datetime(2015, 9, 16, 7, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
    )

    # now = sunset + 1s + 1h -> 'before sunset' with offset +1h not true
    now = datetime(2015, 9, 17, 2, 53, 46, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
    )

    # now = sunset + 1h -> 'before sunset' with offset +1h true
    now = datetime(2015, 9, 17, 2, 53, 44, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
        now=now,
    )

    # now = UTC midnight -> 'before sunset' with offset +1h true
    now = datetime(2015, 9, 17, 0, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 3
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
        now=now,
    )

    # now = UTC midnight - 1s -> 'before sunset' with offset +1h true
    now = datetime(2015, 9, 16, 23, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 4
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
        now=now,
    )

    # now = sunrise -> 'before sunset' with offset +1h true
    now = datetime(2015, 9, 16, 13, 33, 18, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 5
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
        now=now,
    )

    # now = sunrise -1s -> 'before sunset' with offset +1h true
    now = datetime(2015, 9, 16, 13, 33, 17, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 6
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
        now=now,
    )

    # now = local midnight-1s -> 'after sunrise' with offset +1h not true
    now = datetime(2015, 9, 17, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 6
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-17T02:53:44.723614+00:00"},
    )


async def test_if_action_after_sunrise_with_offset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was after sunrise with offset.

    After sunrise is true from sunrise until midnight, local time.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": SUN_EVENT_SUNRISE, "after_offset": "+1:00:00"},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunrise - 1s + 1h -> 'after sunrise' with offset +1h not true
    now = datetime(2015, 9, 16, 14, 33, 17, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = sunrise + 1h -> 'after sunrise' with offset +1h true
    now = datetime(2015, 9, 16, 14, 33, 58, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = UTC noon -> 'after sunrise' with offset +1h not true
    now = datetime(2015, 9, 16, 12, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = UTC noon - 1s -> 'after sunrise' with offset +1h not true
    now = datetime(2015, 9, 16, 11, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = local noon -> 'after sunrise' with offset +1h true
    now = datetime(2015, 9, 16, 19, 1, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = local noon - 1s -> 'after sunrise' with offset +1h true
    now = datetime(2015, 9, 16, 18, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 3
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
        now=now,
    )

    # now = sunset -> 'after sunrise' with offset +1h true
    now = datetime(2015, 9, 17, 1, 53, 45, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 4
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = sunset + 1s -> 'after sunrise' with offset +1h true
    now = datetime(2015, 9, 17, 1, 53, 45, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 5
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = local midnight-1s -> 'after sunrise' with offset +1h true
    now = datetime(2015, 9, 17, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 6
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T14:33:18.342542+00:00"},
    )

    # now = local midnight -> 'after sunrise' with offset +1h not true
    now = datetime(2015, 9, 17, 7, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 6
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-17T14:33:57.053037+00:00"},
    )


async def test_if_action_after_sunset_with_offset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was after sunset with offset.

    After sunset is true from sunset until midnight, local time.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": "sunset", "after_offset": "+1:00:00"},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunset - 1s + 1h -> 'after sunset' with offset +1h not true
    now = datetime(2015, 9, 17, 2, 53, 44, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-17T02:53:44.723614+00:00"},
    )

    # now = sunset + 1h -> 'after sunset' with offset +1h true
    now = datetime(2015, 9, 17, 2, 53, 45, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-17T02:53:44.723614+00:00"},
    )

    # now = midnight-1s -> 'after sunset' with offset +1h true
    now = datetime(2015, 9, 16, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-09-16T02:55:06.099767+00:00"},
        now=now,
    )

    # now = midnight -> 'after sunset' with offset +1h not true
    now = datetime(2015, 9, 16, 7, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-09-17T02:53:44.723614+00:00"},
        now=now,
    )


async def test_if_action_after_and_before_during(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was after sunrise and before sunset.

    This is true from sunrise until sunset.
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": SUN_EVENT_SUNRISE, "before": SUN_EVENT_SUNSET},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunrise - 1s -> 'after sunrise' + 'before sunset' not true
    now = datetime(2015, 9, 16, 13, 33, 17, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": False,
            "wanted_time_before": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_after": "2015-09-16T13:33:18.342542+00:00",
        },
    )

    # now = sunset + 1s -> 'after sunrise' + 'before sunset' not true
    now = datetime(2015, 9, 17, 1, 53, 46, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-09-17T01:53:44.723614+00:00"},
    )

    # now = sunrise + 1s -> 'after sunrise' + 'before sunset' true
    now = datetime(2015, 9, 16, 13, 33, 19, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_before": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_after": "2015-09-16T13:33:18.342542+00:00",
        },
        now=now,
    )

    # now = sunset - 1s -> 'after sunrise' + 'before sunset' true
    now = datetime(2015, 9, 17, 1, 53, 44, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_before": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_after": "2015-09-16T13:33:18.342542+00:00",
        },
        now=now,
    )

    # now = 9AM local  -> 'after sunrise' + 'before sunset' true
    now = datetime(2015, 9, 16, 16, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 3
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_before": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_after": "2015-09-16T13:33:18.342542+00:00",
        },
        now=now,
    )


async def test_if_action_before_or_after_during(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was before sunrise or after sunset.

    This is true from midnight until sunrise and from sunset until midnight
    """
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"before": SUN_EVENT_SUNRISE, "after": SUN_EVENT_SUNSET},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-09-16 06:33:18 local, sunset: 2015-09-16 18:53:45 local
    # sunrise: 2015-09-16 13:33:18 UTC,   sunset: 2015-09-17 01:53:45 UTC
    # now = sunrise - 1s -> 'before sunrise' | 'after sunset' true
    now = datetime(2015, 9, 16, 13, 33, 17, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_after": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_before": "2015-09-16T13:33:18.342542+00:00",
        },
    )

    # now = sunset + 1s -> 'before sunrise' | 'after sunset' true
    now = datetime(2015, 9, 17, 1, 53, 46, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_after": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_before": "2015-09-16T13:33:18.342542+00:00",
        },
    )

    # now = sunrise + 1s -> 'before sunrise' | 'after sunset' false
    now = datetime(2015, 9, 16, 13, 33, 19, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": False,
            "wanted_time_after": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_before": "2015-09-16T13:33:18.342542+00:00",
        },
        now=now,
    )

    # now = sunset - 1s -> 'before sunrise' | 'after sunset' false
    now = datetime(2015, 9, 17, 1, 53, 44, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": False,
            "wanted_time_after": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_before": "2015-09-16T13:33:18.342542+00:00",
        },
        now=now,
    )

    # now = midnight + 1s local  -> 'before sunrise' | 'after sunset' true
    now = datetime(2015, 9, 16, 7, 0, 1, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 3
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_after": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_before": "2015-09-16T13:33:18.342542+00:00",
        },
        now=now,
    )

    # now = midnight - 1s local  -> 'before sunrise' | 'after sunset' true
    now = datetime(2015, 9, 17, 6, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 4
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {
            "result": True,
            "wanted_time_after": "2015-09-17T01:53:44.723614+00:00",
            "wanted_time_before": "2015-09-16T13:33:18.342542+00:00",
        },
    )


async def test_if_action_before_sunrise_no_offset_kotzebue(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was before sunrise.

    Local timezone: Alaska time (America/Anchorage)
    Location: Kotzebue, Alaska, whose far-west longitude skews local time by
    ~3 hours, so in late July sunrise is ~04:48 local. Before sunrise is true
    from local midnight until sunrise.
    """
    await hass.config.async_set_time_zone("America/Anchorage")
    hass.config.latitude = 66.8983
    hass.config.longitude = -162.5966
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"before": SUN_EVENT_SUNRISE},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-07-24 04:48:24 local = 2015-07-24 12:48:24 UTC
    # now = sunrise + 1s -> 'before sunrise' not true
    now = datetime(2015, 7, 24, 12, 48, 25, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-07-24T12:48:24.249497+00:00"},
    )

    # now = sunrise - 1h -> 'before sunrise' true
    now = datetime(2015, 7, 24, 11, 48, 24, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-07-24T12:48:24.249497+00:00"},
        now=now,
    )

    # now = local midnight -> 'before sunrise' true
    now = datetime(2015, 7, 24, 8, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-07-24T12:48:24.249497+00:00"},
        now=now,
    )

    # now = local midnight - 1s -> 'before sunrise' not true
    now = datetime(2015, 7, 24, 7, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-07-23T12:43:32.413351+00:00"},
        now=now,
    )


async def test_if_action_after_sunrise_no_offset_kotzebue(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was after sunrise.

    Local timezone: Alaska time (America/Anchorage)
    Location: Kotzebue, Alaska, whose far-west longitude skews local time by
    ~3 hours, so in late July sunrise is ~04:48 local. After sunrise is true
    from sunrise until local midnight.
    """
    await hass.config.async_set_time_zone("America/Anchorage")
    hass.config.latitude = 66.8983
    hass.config.longitude = -162.5966
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": SUN_EVENT_SUNRISE},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # sunrise: 2015-07-24 04:48:24 local = 2015-07-24 12:48:24 UTC
    # now = sunrise + 1s -> 'after sunrise' true
    now = datetime(2015, 7, 24, 12, 48, 25, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-07-24T12:48:24.249497+00:00"},
    )

    # now = sunrise - 1h -> 'after sunrise' not true
    now = datetime(2015, 7, 24, 11, 48, 24, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-07-24T12:48:24.249497+00:00"},
        now=now,
    )

    # now = local midnight -> 'after sunrise' not true
    now = datetime(2015, 7, 24, 8, 0, 1, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-07-24T12:48:24.249497+00:00"},
        now=now,
    )

    # now = local midnight - 1s -> 'after sunrise' true
    now = datetime(2015, 7, 24, 7, 59, 59, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-07-23T12:43:32.413351+00:00"},
        now=now,
    )


async def test_if_action_before_sunset_no_offset_kotzebue(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was before sunset on a day with two sunsets.

    Local timezone: Alaska time (America/Anchorage)
    Location: Kotzebue, Alaska. On 2015-08-07 (local) the sun sets twice - at
    00:03 and again at 23:59 - because solar midnight falls near local midnight.
    The condition tracks the day's (late) sunset, so 'before sunset' stays true
    across the early sunset and only turns false after the late one.
    """
    await hass.config.async_set_time_zone("America/Anchorage")
    hass.config.latitude = 66.8983
    hass.config.longitude = -162.5966
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"before": SUN_EVENT_SUNSET},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # 2015-08-07 local has two sunsets: 00:03 (08:03 UTC) and 23:59 (08-08 07:59 UTC)
    # now = local midnight -> 'before sunset' true
    now = datetime(2015, 8, 7, 8, 0, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-08-08T07:59:25.982224+00:00"},
    )

    # now = first (early) sunset + 1s -> still 'before sunset' (tracks the late one)
    now = datetime(2015, 8, 7, 8, 3, 43, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 2
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-08-08T07:59:25.982224+00:00"},
    )

    # now = late sunset - 1h -> 'before sunset' true
    now = datetime(2015, 8, 8, 6, 59, 25, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 3
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_before": "2015-08-08T07:59:25.982224+00:00"},
    )

    # now = late sunset + 1s -> 'before sunset' not true
    now = datetime(2015, 8, 8, 7, 59, 26, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 3
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_before": "2015-08-08T07:59:25.982224+00:00"},
    )


async def test_if_action_after_sunset_no_offset_kotzebue(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
) -> None:
    """Test if action was after sunset on a day with two sunsets.

    Local timezone: Alaska time (America/Anchorage)
    Location: Kotzebue, Alaska. On 2015-08-07 (local) the sun sets twice - at
    00:03 and again at 23:59. The condition tracks the day's (late) sunset, so
    'after sunset' is false right after the early sunset and only true in the
    short window after the late sunset before local midnight.
    """
    await hass.config.async_set_time_zone("America/Anchorage")
    hass.config.latitude = 66.8983
    hass.config.longitude = -162.5966
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": SUN_EVENT_SUNSET},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    # 2015-08-07 local has two sunsets: 00:03 (08:03 UTC) and 23:59 (08-08 07:59 UTC)
    # now = first (early) sunset + 1s -> 'after sunset' not true (tracks the late one)
    now = datetime(2015, 8, 7, 8, 4, 0, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-08-08T07:59:25.982224+00:00"},
    )

    # now = late sunset - 1s -> 'after sunset' not true
    now = datetime(2015, 8, 8, 7, 59, 25, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-08-08T07:59:25.982224+00:00"},
    )

    # now = late sunset + 1s -> 'after sunset' true
    now = datetime(2015, 8, 8, 7, 59, 27, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": True, "wanted_time_after": "2015-08-08T07:59:25.982224+00:00"},
    )

    # now = local midnight (next day) -> 'after sunset' not true
    now = datetime(2015, 8, 8, 8, 0, 1, tzinfo=dt_util.UTC)
    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 1
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "wanted_time_after": "2015-08-09T07:55:10.646523+00:00"},
    )


@pytest.mark.parametrize(
    ("location", "now", "event"),
    [
        # Midnight sun at Kotzebue (early June to early July): the sun neither
        # rises nor sets, so neither a sunrise nor a sunset condition can be met.
        (_KOTZEBUE, datetime(2015, 6, 15, 12, tzinfo=dt_util.UTC), SUN_EVENT_SUNSET),
        (_KOTZEBUE, datetime(2015, 6, 15, 12, tzinfo=dt_util.UTC), SUN_EVENT_SUNRISE),
        # Polar night at Svalbard: the sun neither rises nor sets here either.
        (_SVALBARD, datetime(2015, 12, 15, 12, tzinfo=dt_util.UTC), SUN_EVENT_SUNSET),
        (_SVALBARD, datetime(2015, 12, 15, 12, tzinfo=dt_util.UTC), SUN_EVENT_SUNRISE),
    ],
)
async def test_if_action_no_sun_event_in_polar_regions(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    service_calls: list[ServiceCall],
    location: tuple[float, float, str],
    now: datetime,
    event: str,
) -> None:
    """Test a sun condition where the requested event never occurs.

    During midnight sun and polar night the sun neither rises nor sets, so
    ``get_astral_event_date`` returns None for the requested event. The
    condition cannot be satisfied and reports "no sunrise today" / "no sunset
    today" instead of raising.
    """
    latitude, longitude, time_zone = location
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "sun",
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun",
                    "options": {"after": event},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
        assert len(service_calls) == 0
    await assert_automation_condition_trace(
        hass_ws_client,
        "sun",
        {"result": False, "message": f"no {event} today"},
    )


@pytest.mark.parametrize(
    ("condition_key", "location", "now", "expected"),
    [
        # San Diego, just after solar noon (sun high, descending).
        (
            "sun.is_up",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 20, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_set",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 20, tzinfo=dt_util.UTC),
            False,
        ),
        (
            "sun.is_descending",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 20, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_ascending",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 20, tzinfo=dt_util.UTC),
            False,
        ),
        (
            "sun.is_night",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 20, tzinfo=dt_util.UTC),
            False,
        ),
        # San Diego, just before solar noon (sun high, rising).
        (
            "sun.is_ascending",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 19, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_descending",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 19, tzinfo=dt_util.UTC),
            False,
        ),
        # San Diego, deep night.
        (
            "sun.is_set",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 8, 30, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_up",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 8, 30, tzinfo=dt_util.UTC),
            False,
        ),
        (
            "sun.is_night",
            _SAN_DIEGO,
            datetime(2015, 9, 15, 8, 30, tzinfo=dt_util.UTC),
            True,
        ),
        # Svalbard: above the horizon during midnight sun (June), below during
        # polar night (December).
        (
            "sun.is_up",
            _SVALBARD,
            datetime(2015, 6, 15, 12, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_set",
            _SVALBARD,
            datetime(2015, 12, 15, 12, tzinfo=dt_util.UTC),
            True,
        ),
    ],
)
async def test_sun_state_conditions(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    condition_key: str,
    location: tuple[float, float, str],
    now: datetime,
    expected: bool,
) -> None:
    """Test the option-less sun state conditions evaluate from the sun position."""
    latitude, longitude, time_zone = location
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {"condition": condition_key},
                "action": {"service": "test.automation"},
            }
        },
    )

    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    assert bool(service_calls) is expected


@pytest.mark.parametrize(
    "condition_key",
    [
        "sun.is_up",
        "sun.is_set",
        "sun.is_ascending",
        "sun.is_descending",
        "sun.is_night",
        "sun.is_midnight_sun",
        "sun.is_polar_night",
    ],
)
async def test_sun_state_condition_takes_no_options(
    hass: HomeAssistant, condition_key: str
) -> None:
    """Test the sun state conditions accept no target and reject options."""
    await async_validate_condition_config(hass, {"condition": condition_key})
    with pytest.raises(probatio.Invalid):
        await async_validate_condition_config(
            hass, {"condition": condition_key, "options": {"unknown": True}}
        )


async def test_is_set_agrees_with_sunset_trigger_time(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
) -> None:
    """Test is_set flips at the exact calculated sunset time."""
    latitude, longitude, time_zone = _SAN_DIEGO
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude

    ref = datetime(2015, 9, 15, 12, tzinfo=dt_util.UTC)
    with freeze_time(ref):
        sunset = get_astral_event_next(hass, SUN_EVENT_SUNSET, ref)

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {"condition": "sun.is_set"},
                "action": {"service": "test.automation"},
            }
        },
    )

    # One second before sunset: is_set should be false
    with freeze_time(sunset - timedelta(seconds=1)):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
    assert len(service_calls) == 0

    # One second after sunset: is_set should be true
    with freeze_time(sunset + timedelta(seconds=1)):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
    assert len(service_calls) == 1


@pytest.mark.parametrize(
    ("threshold", "elevation", "expected"),
    [
        ({"type": "above", "value": {"number": 10}}, 15.0, True),
        ({"type": "above", "value": {"number": 10}}, 5.0, False),
        ({"type": "below", "value": {"number": 0}}, -5.0, True),
        ({"type": "below", "value": {"number": 0}}, 5.0, False),
        # Negative thresholds (sun below the horizon) are valid.
        ({"type": "below", "value": {"number": -6}}, -10.0, True),
        (
            {
                "type": "between",
                "value_min": {"number": -6},
                "value_max": {"number": 6},
            },
            0.0,
            True,
        ),
        (
            {
                "type": "between",
                "value_min": {"number": -6},
                "value_max": {"number": 6},
            },
            10.0,
            False,
        ),
    ],
)
async def test_elevation_condition(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    threshold: dict[str, object],
    elevation: float,
    expected: bool,
    sun_entity_id: str,
) -> None:
    """Test the elevation condition compares the sun's elevation to a threshold."""
    hass.states.async_set(
        sun_entity_id, "above_horizon", {SunEntityStateAttribute.ELEVATION: elevation}
    )
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun.elevation",
                    "options": {"threshold": threshold},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert bool(service_calls) is expected


async def test_elevation_condition_without_sun_entity(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
) -> None:
    """Test the elevation condition ignores a sun state not registered by sun."""
    hass.states.async_set(
        "sun.sun", "above_horizon", {SunEntityStateAttribute.ELEVATION: 15.0}
    )
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {
                    "condition": "sun.elevation",
                    "options": {"threshold": {"type": "above", "value": {"number": 0}}},
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    assert not service_calls


@pytest.mark.parametrize(
    ("condition_key", "now", "expected_true"),
    [
        # San Diego morning twilight (rising). The twilight bands are mutually
        # exclusive, so at each elevation exactly one specific band matches (plus
        # "any" whenever the sun is in any twilight band at all).
        # 13:15Z ~ -4.4° (civil band).
        (
            "sun.is_morning_twilight",
            datetime(2015, 9, 15, 13, 15, tzinfo=dt_util.UTC),
            {"any", "civil"},
        ),
        # 13:00Z ~ -7.6° (nautical band).
        (
            "sun.is_morning_twilight",
            datetime(2015, 9, 15, 13, 0, tzinfo=dt_util.UTC),
            {"any", "nautical"},
        ),
        # 12:30Z ~ -13.8° (astronomical band).
        (
            "sun.is_morning_twilight",
            datetime(2015, 9, 15, 12, 30, tzinfo=dt_util.UTC),
            {"any", "astronomical"},
        ),
        # 12:00Z ~ -19.8° (night, below all twilight bands).
        (
            "sun.is_morning_twilight",
            datetime(2015, 9, 15, 12, 0, tzinfo=dt_util.UTC),
            set(),
        ),
        # Morning twilight requires the sun to be rising; an evening (descending)
        # time matches no type.
        (
            "sun.is_morning_twilight",
            datetime(2015, 9, 16, 2, 45, tzinfo=dt_util.UTC),
            set(),
        ),
        # San Diego evening twilight (descending).
        # 02:15Z ~ -4.9° (civil band).
        (
            "sun.is_evening_twilight",
            datetime(2015, 9, 16, 2, 15, tzinfo=dt_util.UTC),
            {"any", "civil"},
        ),
        # 02:45Z ~ -11.2° (nautical band).
        (
            "sun.is_evening_twilight",
            datetime(2015, 9, 16, 2, 45, tzinfo=dt_util.UTC),
            {"any", "nautical"},
        ),
        # 03:15Z ~ -17.3° (astronomical band).
        (
            "sun.is_evening_twilight",
            datetime(2015, 9, 16, 3, 15, tzinfo=dt_util.UTC),
            {"any", "astronomical"},
        ),
        # Evening twilight requires the sun to be descending; a morning (rising)
        # time matches no type.
        (
            "sun.is_evening_twilight",
            datetime(2015, 9, 15, 13, 0, tzinfo=dt_util.UTC),
            set(),
        ),
    ],
)
async def test_twilight_condition_type(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    condition_key: str,
    now: datetime,
    expected_true: set[str],
) -> None:
    """Test the morning/evening twilight conditions honor the twilight type band.

    At a single point in time every twilight type is checked, so the mutually
    exclusive bands are all asserted together.
    """
    latitude, longitude, time_zone = _SAN_DIEGO
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "condition": {
                        "condition": condition_key,
                        "options": {"type": twilight_type},
                    },
                    "action": {
                        "service": "test.automation",
                        "data": {"type": twilight_type},
                    },
                }
                for twilight_type in _TWILIGHT_TYPES
            ]
        },
    )

    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    assert {call.data["type"] for call in service_calls} == expected_true


_PERIODS = ("any", "morning", "evening")


@pytest.mark.parametrize(
    ("condition_key", "now", "expected_true"),
    [
        # San Diego, 2015-09-15/16. Golden hour spans -4°..6°, blue hour -6°..-4°.
        # A single point in time is checked against every period at once.
        # Morning golden hour (rising, ~0.2°).
        (
            "sun.is_golden_hour",
            datetime(2015, 9, 15, 13, 35, tzinfo=dt_util.UTC),
            {"any", "morning"},
        ),
        # Evening golden hour (descending, ~4.7°).
        (
            "sun.is_golden_hour",
            datetime(2015, 9, 16, 1, 30, tzinfo=dt_util.UTC),
            {"any", "evening"},
        ),
        # Midday: the sun is far above the golden band.
        (
            "sun.is_golden_hour",
            datetime(2015, 9, 15, 20, 0, tzinfo=dt_util.UTC),
            set(),
        ),
        # A blue-hour elevation (~-5.5°, rising) is below the golden band.
        (
            "sun.is_golden_hour",
            datetime(2015, 9, 15, 13, 10, tzinfo=dt_util.UTC),
            set(),
        ),
        # Morning blue hour (rising, ~-4.4°).
        (
            "sun.is_blue_hour",
            datetime(2015, 9, 15, 13, 15, tzinfo=dt_util.UTC),
            {"any", "morning"},
        ),
        # Evening blue hour (descending, ~-5.1°).
        (
            "sun.is_blue_hour",
            datetime(2015, 9, 16, 2, 16, tzinfo=dt_util.UTC),
            {"any", "evening"},
        ),
        # A golden-hour elevation (~0.2°) is above the blue band.
        (
            "sun.is_blue_hour",
            datetime(2015, 9, 15, 13, 35, tzinfo=dt_util.UTC),
            set(),
        ),
    ],
)
async def test_golden_blue_hour_condition_period(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    condition_key: str,
    now: datetime,
    expected_true: set[str],
) -> None:
    """Test the golden/blue hour conditions honor the elevation band and period."""
    latitude, longitude, time_zone = _SAN_DIEGO
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "condition": {
                        "condition": condition_key,
                        "options": {"period": period},
                    },
                    "action": {
                        "service": "test.automation",
                        "data": {"period": period},
                    },
                }
                for period in _PERIODS
            ]
        },
    )

    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    assert {call.data["period"] for call in service_calls} == expected_true


@pytest.mark.parametrize(
    ("condition_key", "location", "now", "expected"),
    [
        # Svalbard: midnight sun in June, polar night in December.
        (
            "sun.is_midnight_sun",
            _SVALBARD,
            datetime(2015, 6, 15, 12, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_midnight_sun",
            _SVALBARD,
            datetime(2015, 12, 15, 12, tzinfo=dt_util.UTC),
            False,
        ),
        (
            "sun.is_polar_night",
            _SVALBARD,
            datetime(2015, 12, 15, 12, tzinfo=dt_util.UTC),
            True,
        ),
        (
            "sun.is_polar_night",
            _SVALBARD,
            datetime(2015, 6, 15, 12, tzinfo=dt_util.UTC),
            False,
        ),
        # San Diego has neither a midnight sun nor a polar night.
        (
            "sun.is_midnight_sun",
            _SAN_DIEGO,
            datetime(2015, 6, 15, 12, tzinfo=dt_util.UTC),
            False,
        ),
        (
            "sun.is_polar_night",
            _SAN_DIEGO,
            datetime(2015, 12, 15, 12, tzinfo=dt_util.UTC),
            False,
        ),
    ],
)
async def test_midnight_sun_polar_night_condition(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    condition_key: str,
    location: tuple[float, float, str],
    now: datetime,
    expected: bool,
) -> None:
    """Test the midnight sun/polar night conditions from the sun's daily extreme."""
    latitude, longitude, time_zone = location
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {"condition": condition_key},
                "action": {"service": "test.automation"},
            }
        },
    )

    with freeze_time(now):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()

    assert bool(service_calls) is expected


@pytest.mark.parametrize(
    ("condition_key", "crossing", "before_expected", "after_expected"),
    [
        # The condition must flip at the same solar noon/midnight where its
        # start/end trigger fires (Svalbard crossings, truncated to whole seconds).
        # Midnight sun starts at this solar midnight (elevation crosses above).
        (
            "sun.is_midnight_sun",
            datetime(2015, 4, 18, 22, 56, 36, tzinfo=dt_util.UTC),
            False,
            True,
        ),
        # Midnight sun ends at this solar midnight (crosses below).
        (
            "sun.is_midnight_sun",
            datetime(2015, 8, 25, 22, 59, 19, tzinfo=dt_util.UTC),
            True,
            False,
        ),
        # Polar night ends at this solar noon (crosses above).
        (
            "sun.is_polar_night",
            datetime(2015, 2, 15, 11, 11, 34, tzinfo=dt_util.UTC),
            True,
            False,
        ),
        # Polar night starts at this solar noon (crosses below).
        (
            "sun.is_polar_night",
            datetime(2015, 10, 28, 10, 41, 13, tzinfo=dt_util.UTC),
            False,
            True,
        ),
    ],
)
async def test_midnight_sun_polar_night_condition_flips_at_crossing(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    condition_key: str,
    crossing: datetime,
    before_expected: bool,
    after_expected: bool,
) -> None:
    """Test the conditions flip at the same solar extreme as the start/end trigger."""
    latitude, longitude, time_zone = _SVALBARD
    await hass.config.async_set_time_zone(time_zone)
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "condition": {"condition": condition_key},
                "action": {"service": "test.automation"},
            }
        },
    )

    # A minute before the crossing the previous cycle's state still holds.
    with freeze_time(crossing - timedelta(minutes=1)):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
    assert bool(service_calls) is before_expected
    calls_before = len(service_calls)

    # A minute after the crossing the condition has flipped to the new state.
    with freeze_time(crossing + timedelta(minutes=1)):
        hass.bus.async_fire("test_event")
        await hass.async_block_till_done()
    assert (len(service_calls) > calls_before) is after_expected


@pytest.mark.parametrize(
    ("condition_key", "period", "expectation"),
    [
        ("sun.is_golden_hour", "any", nullcontext()),
        ("sun.is_golden_hour", "morning", nullcontext()),
        ("sun.is_golden_hour", "evening", nullcontext()),
        ("sun.is_golden_hour", "invalid", pytest.raises(probatio.Invalid)),
        ("sun.is_blue_hour", "any", nullcontext()),
        ("sun.is_blue_hour", "morning", nullcontext()),
        ("sun.is_blue_hour", "evening", nullcontext()),
        ("sun.is_blue_hour", "invalid", pytest.raises(probatio.Invalid)),
    ],
)
async def test_golden_blue_hour_condition_period_validation(
    hass: HomeAssistant,
    condition_key: str,
    period: str,
    expectation: AbstractContextManager,
) -> None:
    """Test the golden/blue hour conditions validate the period option."""
    config = {"condition": condition_key, "options": {"period": period}}
    with expectation:
        await async_validate_condition_config(hass, config)


@pytest.mark.parametrize(
    ("config", "expected_errors"),
    [
        pytest.param(
            {"condition": "sun", "after": "bad"},
            [(["after"], "expected 'sunset' or 'sunrise' at 'after'")],
            id="top_level",
        ),
        pytest.param(
            {"condition": "sun", "after": "bad", "before_offset": "bad"},
            [
                (
                    ["before_offset"],
                    "offset bad should be format 'HH:MM', 'HH:MM:SS' or 'HH:MM:SS.F' at 'before_offset'",
                ),
                (["after"], "expected 'sunset' or 'sunrise' at 'after'"),
            ],
            id="top_level_multiple",
        ),
        pytest.param(
            {"condition": "sun", "options": {"after": "bad"}},
            [
                (
                    ["options", "after"],
                    "expected 'sunset' or 'sunrise' at 'options.after'",
                )
            ],
            id="options",
        ),
        pytest.param(
            {"condition": "sun"},
            [([], "at least one of ['before', 'after'] is required")],
            id="top_level_missing_fields",
        ),
        pytest.param(
            {"condition": "sun", "options": {}},
            [
                (
                    ["options"],
                    "at least one of ['before', 'after'] is required at 'options'",
                )
            ],
            id="options_missing_fields",
        ),
    ],
)
async def test_legacy_condition_error_paths(
    hass: HomeAssistant,
    config: dict[str, Any],
    expected_errors: list[tuple[list[Any], str]],
) -> None:
    """Test errors are reported where the fields were set."""
    with pytest.raises(probatio.MultipleInvalid) as exc_info:
        await async_validate_condition_config(hass, config)

    assert [(err.path, str(err)) for err in exc_info.value.errors] == expected_errors
