"""Tests for the logbook LLM tools."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.logbook import DOMAIN
from homeassistant.components.recorder import Recorder
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

TOOL_NAME = "logbook__get_events"
LIGHT = "light.kitchen"
NOT_RECORDED = (
    "The logbook does not record the changes of these entities. It skips counters, "
    "images, proximity entities, and sensors with a unit of measurement, a state "
    "class or a numeric device class. history__get_history gives the statistics of "
    "these sensors, when they are recorded."
)
UNKNOWN_USER_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def recorder(recorder_mock: Recorder) -> None:
    """Set up the recorder before hass."""


@pytest.fixture
def llm_context() -> llm.LLMContext:
    """Return an LLM context."""
    return llm.LLMContext(
        platform="test",
        context=None,
        language="*",
        assistant="conversation",
        device_id=None,
    )


@pytest.fixture
async def llm_api(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    llm_context: llm.LLMContext,
    freezer: FrozenDateTimeFactory,
) -> llm.APIInstance:
    """Set up the logbook and return the Home Assistant LLM API."""
    freezer.move_to("2026-12-29T03:00:00+00:00")
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "llm", {})
    llm_context.context = Context(user_id=hass_admin_user.id)
    return await llm.async_get_api(hass, llm.LLM_API_HOME_ASSISTANT, llm_context)


async def _call(llm_api: llm.APIInstance, **tool_args: Any) -> dict[str, Any]:
    """Call the tool and return its data."""
    result = await llm_api.async_call_tool(llm.ToolInput(TOOL_NAME, tool_args))
    assert not result.error
    return result.data


async def _record_light_changes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, user_id: str
) -> None:
    """Record the light turned on by a user, then turned off."""
    hass.states.async_set(LIGHT, STATE_OFF)
    freezer.tick(60)
    hass.states.async_set(LIGHT, STATE_ON, context=Context(user_id=user_id))
    freezer.tick(60)
    hass.states.async_set(LIGHT, STATE_OFF)
    # The end time of the logbook is exclusive.
    freezer.tick(60)
    await async_wait_recording_done(hass)


async def test_tool_exposure_and_schema(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    llm_context: llm.LLMContext,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, llm_context)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


@pytest.mark.parametrize(
    "tool_args",
    [
        pytest.param({}, id="all"),
        pytest.param({"entity_ids": [LIGHT]}, id="entity"),
    ],
)
async def test_get_events(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    hass_admin_user: MockUser,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
    tool_args: dict[str, Any],
) -> None:
    """Test the entries are returned newest first, with the user who caused them."""
    await _record_light_changes(hass, freezer, hass_admin_user.id)

    assert await _call(llm_api, **tool_args) == snapshot


async def test_get_events_unknown_user(
    hass: HomeAssistant, llm_api: llm.APIInstance, freezer: FrozenDateTimeFactory
) -> None:
    """Test the user ID is kept when the user does not exist."""
    await _record_light_changes(hass, freezer, UNKNOWN_USER_ID)

    entries = (await _call(llm_api, entity_ids=[LIGHT]))["entries"]

    assert entries[1]["context_user"] == UNKNOWN_USER_ID


async def test_get_events_truncated(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    hass_admin_user: MockUser,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only the newest entries are returned."""
    await _record_light_changes(hass, freezer, hass_admin_user.id)

    with patch("homeassistant.components.logbook.llm._MAX_ENTRIES", 1):
        result = await _call(llm_api, entity_ids=[LIGHT])

    assert [entry["state"] for entry in result["entries"]] == [STATE_OFF]
    assert result["truncated"] is True
    assert result["total"] == 2


async def test_get_older_events_within_a_second(
    hass: HomeAssistant, llm_api: llm.APIInstance, freezer: FrozenDateTimeFactory
) -> None:
    """Test the time of the oldest entry gets the older entries of that second."""
    hass.states.async_set(LIGHT, STATE_OFF)
    freezer.tick(0.1)
    hass.states.async_set(LIGHT, STATE_ON)
    freezer.tick(0.8)
    hass.states.async_set(LIGHT, STATE_OFF)
    freezer.tick(60)
    await async_wait_recording_done(hass)

    with patch("homeassistant.components.logbook.llm._MAX_ENTRIES", 1):
        newest = await _call(llm_api, entity_ids=[LIGHT])
        older = await _call(
            llm_api, entity_ids=[LIGHT], end_time=newest["entries"][0]["when"]
        )

    assert newest["entries"][0]["when"] == "2026-12-28T19:00:00.900000-08:00"
    assert [entry["state"] for entry in older["entries"]] == [STATE_ON]


async def test_get_events_of_a_day_with_25_hours(llm_api: llm.APIInstance) -> None:
    """Test the local day that daylight saving time ends is not too long."""
    start_time = dt_util.utcnow() - timedelta(hours=25)

    assert await _call(llm_api, start_time=start_time.isoformat()) == {"entries": []}


async def test_get_events_in_the_future(llm_api: llm.APIInstance) -> None:
    """Test a time span that starts in the future has no entries."""
    assert await _call(
        llm_api,
        start_time="2026-12-30T00:00:00+00:00",
        end_time="2026-12-30T01:00:00+00:00",
    ) == {"entries": []}


def _create_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entity_id: str,
) -> str:
    """Create a device with one entity and return the device ID."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", entity_id)}
    )
    domain, object_id = entity_id.split(".")
    entity_registry.async_get_or_create(
        domain,
        "test",
        object_id,
        config_entry=entry,
        device_id=device.id,
        suggested_object_id=object_id,
    )
    return device.id


async def test_get_events_of_device(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entries of a device include the changes of its entities."""
    device_id = _create_device(hass, device_registry, entity_registry, LIGHT)
    await _record_light_changes(hass, freezer, hass_admin_user.id)

    entries = (await _call(llm_api, device_ids=[device_id]))["entries"]

    assert [entry["state"] for entry in entries] == [STATE_OFF, STATE_ON]


async def test_get_events_of_device_with_disabled_entity(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    hass_admin_user: MockUser,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the recorded changes of a disabled entity of a device are returned."""
    device_id = _create_device(hass, device_registry, entity_registry, LIGHT)
    await _record_light_changes(hass, freezer, hass_admin_user.id)
    entity_registry.async_update_entity(
        LIGHT, disabled_by=er.RegistryEntryDisabler.USER
    )

    entries = (await _call(llm_api, device_ids=[device_id]))["entries"]

    assert [entry["state"] for entry in entries] == [STATE_OFF, STATE_ON]


async def test_get_events_of_device_without_logbook_entities(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device with only continuous sensors gives no error."""
    device_id = _create_device(hass, device_registry, entity_registry, "sensor.power")
    hass.states.async_set("sensor.power", "10", {"unit_of_measurement": "W"})

    assert await _call(llm_api, device_ids=[device_id]) == {"entries": []}


@pytest.mark.parametrize(
    ("tool_args", "error"),
    [
        pytest.param({"end_time": "not a time"}, "Invalid end_time", id="end_time"),
        pytest.param(
            {"start_time": "not a time"}, "Invalid start_time", id="start_time"
        ),
        pytest.param(
            {
                "start_time": "2026-12-29T02:00:00+00:00",
                "end_time": "2026-12-29T01:00:00+00:00",
            },
            "start_time must be before end_time",
            id="order",
        ),
        pytest.param(
            {"start_time": "2026-12-27T00:00:00+00:00"},
            "The time span is too long without entity_ids or device_ids. Use a "
            "shorter time span or filter on entities or devices.",
            id="too_long",
        ),
        pytest.param(
            {"entity_ids": ["sensor.power"]},
            NOT_RECORDED,
            id="continuous_sensor",
        ),
        pytest.param(
            {"entity_ids": ["counter.visits"]},
            NOT_RECORDED,
            id="counter",
        ),
    ],
)
async def test_get_events_error(
    hass: HomeAssistant,
    llm_api: llm.APIInstance,
    tool_args: dict[str, Any],
    error: str,
) -> None:
    """Test the errors for arguments that do not give a logbook."""
    hass.states.async_set("sensor.power", "10", {"unit_of_measurement": "W"})

    result = await llm_api.async_call_tool(llm.ToolInput(TOOL_NAME, tool_args))

    assert result.error
    assert result.data == {"error": error}
