"""The tests for the logbook component."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from unittest.mock import ANY, patch

import attr
from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant.components.recorder.common import (
    async_block_recorder,
    async_recorder_block_till_done,
    async_wait_recording_done,
)
from pytest_homeassistant.typing import RecorderInstanceGenerator, WebSocketGenerator

from homeassistant import core
from homeassistant.components import logbook, recorder
from homeassistant.components.automation import ATTR_SOURCE, EVENT_AUTOMATION_TRIGGERED
from homeassistant.components.logbook import DOMAIN, websocket_api
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.util import get_instance
from homeassistant.components.script import EVENT_SCRIPT_STARTED
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
)
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.const import (
    ATTR_DOMAIN,
    ATTR_ENTITY_ID,
    ATTR_NAME,
    CONF_DOMAINS,
    CONF_ENTITIES,
    CONF_EXCLUDE,
    CONF_INCLUDE,
    EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_START,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Event, HomeAssistant, ServiceCall, State, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entityfilter import CONF_ENTITY_GLOBS
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .common import (
    assert_thermostat_context_chain_events,
    setup_thermostat_context_test_entities,
    simulate_thermostat_context_chain,
)

CLIMATE_ENTITY_ID = "climate.hallway"
FAN_ENTITY_ID = "fan.hallway"
LIGHT_ENTITY_ID = "light.hallway"
WATER_HEATER_ENTITY_ID = "water_heater.boiler"
# Changed after the other entities, to know when the live stream has listed them all
LAST_ENTITY_ID = "switch.last"


def listeners_without_writes(listeners: dict[str, int]) -> dict[str, int]:
    """Return listeners without core startup and final write listeners."""
    return {
        key: value
        for key, value in listeners.items()
        if key not in (EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_FINAL_WRITE)
    }


async def _async_mock_logbook_platform_with_broken_describe(
    hass: HomeAssistant,
) -> None:
    class MockLogbookPlatform:
        """Mock a logbook platform with broken describe."""

        @core.callback
        def async_describe_events(
            hass: HomeAssistant,  # noqa: N805
            async_describe_event: Callable[
                [str, str, Callable[[Event], dict[str, str]]], None
            ],
        ) -> None:
            """Describe logbook events."""

            @core.callback
            def async_describe_test_event(event: Event) -> dict[str, str]:
                """Describe mock logbook event."""
                raise ValueError("Broken")

            async_describe_event("test", "mock_event", async_describe_test_event)

    logbook._process_logbook_platform(hass, "test", MockLogbookPlatform)


async def _async_mock_logbook_platform(
    hass: HomeAssistant, domain: str = "test", event_name: str = "mock_event"
) -> None:
    class MockLogbookPlatform:
        """Mock a logbook platform."""

        @core.callback
        def async_describe_events(
            hass: HomeAssistant,  # noqa: N805
            async_describe_event: Callable[
                [str, str, Callable[[Event], dict[str, str]]], None
            ],
        ) -> None:
            """Describe logbook events."""

            @core.callback
            def async_describe_test_event(event: Event) -> dict[str, str]:
                """Describe mock logbook event."""
                return {
                    "name": "device name",
                    "message": event.data.get("message", "is on fire"),
                }

            async_describe_event(domain, event_name, async_describe_test_event)

    logbook._process_logbook_platform(hass, domain, MockLogbookPlatform)


async def _async_mock_entity_with_broken_logbook_platform(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> er.RegistryEntry:
    """Mock an integration with an entity that raises in logbook."""
    entry = MockConfigEntry(domain="test", data={"first": True}, options=None)
    entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        platform="test",
        domain="sensor",
        config_entry=entry,
        unique_id="1234",
        suggested_object_id="test",
    )
    await _async_mock_logbook_platform_with_broken_describe(hass)
    return entry


async def _async_mock_entity_with_logbook_platform(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> er.RegistryEntry:
    """Mock an integration that provides an entity that are described by the logbook."""
    entry = MockConfigEntry(domain="test", data={"first": True}, options=None)
    entry.add_to_hass(hass)
    entry = entity_registry.async_get_or_create(
        platform="test",
        domain="sensor",
        config_entry=entry,
        unique_id="1234",
        suggested_object_id="test",
    )
    await _async_mock_logbook_platform(hass)
    return entry


async def _async_mock_devices_with_logbook_platform(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> list[dr.DeviceEntry]:
    """Mock an integration that provides a device that are described by the logbook."""
    entry = MockConfigEntry(domain="test", data={"first": True}, options=None)
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
        identifiers={("bridgeid", "0123")},
        sw_version="sw-version",
        name="device name",
        manufacturer="manufacturer",
        model="model",
        suggested_area="Game Room",
    )
    device2 = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:CC")},
        identifiers={("bridgeid", "4567")},
        sw_version="sw-version",
        name="device name",
        manufacturer="manufacturer",
        model="model",
        suggested_area="Living Room",
    )
    await _async_mock_logbook_platform(hass)
    return [device, device2]


async def test_get_events(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook get_events."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await async_recorder_block_till_done(hass)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)

    hass.states.async_set("light.kitchen", STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 100})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 200})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 300})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 400})
    await hass.async_block_till_done()
    context = core.Context(
        id="01GTDGKBCH00GW0X276W5TEDDD",
        user_id="b400facee45711eaa9308bfd3d19e474",
    )

    hass.states.async_set("light.kitchen", STATE_OFF, context=context)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "end_time": now.isoformat(),
            "entity_ids": ["light.kitchen"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == []

    await client.send_json(
        {
            "id": 2,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.test"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2
    assert response["result"] == []

    await client.send_json(
        {
            "id": 3,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": ["light.kitchen"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 3

    results = response["result"]
    assert results[0]["entity_id"] == "light.kitchen"
    assert results[0]["state"] == "on"
    assert results[1]["entity_id"] == "light.kitchen"
    assert results[1]["state"] == "off"

    await client.send_json(
        {
            "id": 4,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 4

    results = response["result"]
    assert len(results) == 3
    assert results[0]["message"] == "started"
    assert results[1]["entity_id"] == "light.kitchen"
    assert results[1]["state"] == "on"
    assert isinstance(results[1]["when"], float)
    assert results[2]["entity_id"] == "light.kitchen"
    assert results[2]["state"] == "off"
    assert isinstance(results[2]["when"], float)

    await client.send_json(
        {
            "id": 5,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "context_id": "01GTDGKBCH00GW0X276W5TEDDD",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 5

    results = response["result"]
    assert len(results) == 1
    assert results[0]["entity_id"] == "light.kitchen"
    assert results[0]["state"] == "off"
    assert isinstance(results[0]["when"], float)


async def test_get_events_automation_and_script_run_ids(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test entries of an automation and the scripts it calls identify their runs."""
    now = dt_util.utcnow()
    assert await async_setup_component(hass, "logbook", {})
    assert await async_setup_component(
        hass, "script", {"script": {"callee": {"sequence": {"event": "callee_event"}}}}
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "caller",
                "alias": "Caller",
                "triggers": {"trigger": "event", "event_type": "test_event"},
                "actions": [{"action": "script.callee"}, {"action": "script.callee"}],
            }
        },
    )
    await async_recorder_block_till_done(hass)

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id({"type": "trace/list", "domain": "automation"})
    response = await client.receive_json()
    assert response["success"]
    automation_run_ids = [trace["run_id"] for trace in response["result"]]
    await client.send_json_auto_id({"type": "trace/list", "domain": "script"})
    response = await client.receive_json()
    assert response["success"]
    script_run_ids = [trace["run_id"] for trace in response["result"]]
    assert len(automation_run_ids) == 1
    assert len(script_run_ids) == 2

    await client.send_json_auto_id(
        {"type": "logbook/get_events", "start_time": now.isoformat()}
    )
    response = await client.receive_json()
    assert response["success"]
    entries = [entry for entry in response["result"] if "run_id" in entry]

    # One shared context, but each entry points to the trace of its own run
    assert len({entry["context_id"] for entry in entries}) == 1
    assert [
        (entry["domain"], entry["item_id"], entry["run_id"], entry["message"])
        for entry in entries
    ] == [
        (
            "automation",
            "caller",
            automation_run_ids[0],
            "triggered by event 'test_event'",
        ),
        ("script", "callee", script_run_ids[0], "started"),
        ("script", "callee", script_run_ids[1], "started"),
    ]


async def test_get_events_entities_filtered_away(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook get_events all entities filtered away."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await async_recorder_block_till_done(hass)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)

    hass.states.async_set("light.kitchen", STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set(
        "sensor.filtered",
        STATE_ON,
        {"brightness": 100, EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"},
    )
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_OFF, {"brightness": 200})
    await hass.async_block_till_done()
    hass.states.async_set(
        "sensor.filtered",
        STATE_OFF,
        {"brightness": 300, EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"},
    )

    await async_wait_recording_done(hass)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": ["light.kitchen"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1

    results = response["result"]
    assert results[0]["entity_id"] == "light.kitchen"
    assert results[0]["state"] == "off"

    await client.send_json(
        {
            "id": 2,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.filtered"],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2

    results = response["result"]
    assert len(results) == 0


async def test_get_events_future_start_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get_events with a future start time."""
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)
    future = dt_util.utcnow() + timedelta(hours=10)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": future.isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1

    results = response["result"]
    assert isinstance(results, list)
    assert len(results) == 0


async def test_get_events_bad_start_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get_events bad start time."""
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": "cats",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_start_time"


async def test_get_events_bad_end_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get_events bad end time."""
    now = dt_util.utcnow()
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "end_time": "dogs",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_end_time"


async def test_get_events_invalid_filters(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get_events invalid filters."""
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "entity_ids": [],
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_format"
    await client.send_json(
        {
            "id": 2,
            "type": "logbook/get_events",
            "device_ids": [],
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_format"


async def test_get_events_with_device_ids(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test logbook get_events for device ids."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )

    devices = await _async_mock_devices_with_logbook_platform(hass, device_registry)
    device = devices[0]
    device2 = devices[1]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    hass.bus.async_fire("mock_event", {"device_id": device.id})
    hass.bus.async_fire("mock_event", {"device_id": device2.id})

    hass.states.async_set("light.kitchen", STATE_OFF)
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 100})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 200})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 300})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", STATE_ON, {"brightness": 400})
    await hass.async_block_till_done()
    context = core.Context(
        id="01GTDGKBCH00GW0X276W5TEDDD",
        user_id="b400facee45711eaa9308bfd3d19e474",
    )

    hass.states.async_set("light.kitchen", STATE_OFF, context=context)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "device_ids": [device.id, device2.id],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1

    results = response["result"]
    assert len(results) == 2
    assert results[0]["name"] == "device name"
    assert results[0]["message"] == "is on fire"
    assert isinstance(results[0]["when"], float)
    assert results[1]["name"] == "device name"
    assert results[1]["message"] == "is on fire"
    assert isinstance(results[1]["when"], float)

    await client.send_json(
        {
            "id": 2,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": ["light.kitchen"],
            "device_ids": [device.id],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2

    results = response["result"]
    assert results[0]["domain"] == "test"
    assert results[0]["message"] == "is on fire"
    assert results[0]["name"] == "device name"
    assert results[1]["entity_id"] == "light.kitchen"
    assert results[1]["state"] == "on"
    assert results[2]["entity_id"] == "light.kitchen"
    assert results[2]["state"] == "off"

    await client.send_json(
        {
            "id": 3,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 3

    results = response["result"]
    assert len(results) == 5
    assert results[0]["message"] == "started"
    assert results[1]["name"] == "device name"
    assert results[1]["message"] == "is on fire"
    assert isinstance(results[1]["when"], float)
    assert results[2]["name"] == "device name"
    assert results[2]["message"] == "is on fire"
    assert isinstance(results[2]["when"], float)
    assert results[3]["entity_id"] == "light.kitchen"
    assert results[3]["state"] == "on"
    assert isinstance(results[3]["when"], float)
    assert results[4]["entity_id"] == "light.kitchen"
    assert results[4]["state"] == "off"
    assert isinstance(results[4]["when"], float)


async def test_get_events_with_composite_device_id(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test logbook get_events for a pre-migration composite device id.

    The composite device spans two config entries with different domains, so the
    external logbook events of both domains must be returned. A composite reports
    only one of the two as its config_entry_id, so the union of its config entries
    is what makes both domains interesting.
    """
    composite_id = "composite00000000000000000000ab"
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )

    entry_a = MockConfigEntry(domain="test_a")
    entry_a.add_to_hass(hass)
    entry_b = MockConfigEntry(domain="test_b")
    entry_b.add_to_hass(hass)
    await _async_mock_logbook_platform(hass, "test_a", "mock_event_a")
    await _async_mock_logbook_platform(hass, "test_b", "mock_event_b")

    device_a = device_registry.async_get_or_create(
        config_entry_id=entry_a.entry_id, identifiers={("test_a", "0123")}
    )
    device_b = device_registry.async_get_or_create(
        config_entry_id=entry_b.entry_id, identifiers={("test_b", "0123")}
    )
    # Simulate a migration split: both devices carry the pre-migration composite id
    device_registry._devices[device_a.id] = attr.evolve(
        device_a, composite_device_id=composite_id
    )
    device_registry._devices[device_b.id] = attr.evolve(
        device_b, composite_device_id=composite_id
    )
    assert device_registry.async_get(composite_id).is_composite_device is True

    # No entity_ids are requested, so the composite device is the only route by which
    # either domain can become interesting
    hass.bus.async_fire("mock_event_a", {"device_id": composite_id})
    hass.bus.async_fire("mock_event_b", {"device_id": composite_id})
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "device_ids": [composite_id],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1

    results = response["result"]
    assert len(results) == 2
    assert {result["domain"] for result in results} == {"test_a", "test_b"}
    assert {result["message"] for result in results} == {"is on fire"}


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_excluded_entities(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream with excluded entities."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "automation", "script")
        ]
    )
    await async_setup_component(
        hass,
        logbook.DOMAIN,
        {
            logbook.DOMAIN: {
                CONF_EXCLUDE: {
                    CONF_ENTITIES: ["light.exc"],
                    CONF_DOMAINS: ["switch"],
                    CONF_ENTITY_GLOBS: ["*.excluded"],
                }
            },
        },
    )
    await hass.async_block_till_done()

    hass.states.async_set("light.exc", STATE_ON)
    hass.states.async_set("light.exc", STATE_OFF)
    hass.states.async_set("switch.any", STATE_ON)
    hass.states.async_set("switch.any", STATE_OFF)
    hass.states.async_set("cover.excluded", STATE_ON)
    hass.states.async_set("cover.excluded", STATE_OFF)

    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]
    assert msg["event"]["start_time"] == now.timestamp()
    assert msg["event"]["end_time"] > msg["event"]["start_time"]
    assert msg["event"]["partial"] is True

    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == []

    hass.states.async_set("light.exc", STATE_ON)
    hass.states.async_set("light.exc", STATE_OFF)
    hass.states.async_set("switch.any", STATE_ON)
    hass.states.async_set("switch.any", STATE_OFF)
    hass.states.async_set("cover.excluded", STATE_ON)
    hass.states.async_set("cover.excluded", STATE_OFF)
    hass.states.async_set("light.alpha", "on")
    hass.states.async_set("light.alpha", "off")
    alpha_off_state: State = hass.states.get("light.alpha")
    hass.states.async_set("light.zulu", "on", {"color": "blue"})
    hass.states.async_set("light.zulu", "off", {"effect": "help"})
    zulu_off_state: State = hass.states.get("light.zulu")
    hass.states.async_set(
        "light.zulu", "on", {"effect": "help", "color": ["blue", "green"]}
    )
    zulu_on_state: State = hass.states.get("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_remove("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_set("light.zulu", "on", {"effect": "help", "color": "blue"})
    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "light.alpha",
            "state": "off",
            "when": alpha_off_state.last_updated_timestamp,
        },
        {
            "entity_id": "light.zulu",
            "state": "off",
            "when": zulu_off_state.last_updated_timestamp,
        },
        {
            "entity_id": "light.zulu",
            "state": "on",
            "when": zulu_on_state.last_updated_timestamp,
        },
    ]

    await async_wait_recording_done(hass)
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "cover.excluded"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {
            ATTR_NAME: "Mock automation switch matching entity",
            ATTR_ENTITY_ID: "switch.match_domain",
        },
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation switch matching domain", ATTR_DOMAIN: "switch"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation matches nothing"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "light.keep"},
    )
    hass.states.async_set("cover.excluded", STATE_ON)
    hass.states.async_set("cover.excluded", STATE_OFF)
    await hass.async_block_till_done()
    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": None,
            "message": "triggered",
            "name": "Mock automation matches nothing",
            "source": None,
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": "light.keep",
            "message": "triggered",
            "name": "Mock automation 3",
            "source": None,
            "when": ANY,
        },
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_included_entities(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream with included entities."""
    test_entities = (
        "light.inc",
        "switch.any",
        "cover.included",
        "cover.not_included",
        "automation.not_included",
        "binary_sensor.is_light",
    )

    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "automation", "script")
        ]
    )
    await async_setup_component(
        hass,
        logbook.DOMAIN,
        {
            logbook.DOMAIN: {
                CONF_INCLUDE: {
                    CONF_ENTITIES: ["light.inc"],
                    CONF_DOMAINS: ["switch"],
                    CONF_ENTITY_GLOBS: ["*.included"],
                }
            },
        },
    )
    await hass.async_block_till_done()

    for entity_id in test_entities:
        hass.states.async_set(entity_id, STATE_ON)
        hass.states.async_set(entity_id, STATE_OFF)

    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"entity_id": "light.inc", "state": "off", "when": ANY},
        {"entity_id": "switch.any", "state": "off", "when": ANY},
        {"entity_id": "cover.included", "state": "off", "when": ANY},
    ]
    assert msg["event"]["start_time"] == now.timestamp()
    assert msg["event"]["end_time"] > msg["event"]["start_time"]
    assert msg["event"]["partial"] is True

    await hass.async_block_till_done()
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == []

    for entity_id in test_entities:
        hass.states.async_set(entity_id, STATE_ON)
        hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()

    hass.states.async_remove("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_set("light.zulu", "on", {"effect": "help", "color": "blue"})
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == [
        {"entity_id": "light.inc", "state": "on", "when": ANY},
        {"entity_id": "light.inc", "state": "off", "when": ANY},
        {"entity_id": "switch.any", "state": "on", "when": ANY},
        {"entity_id": "switch.any", "state": "off", "when": ANY},
        {"entity_id": "cover.included", "state": "on", "when": ANY},
        {"entity_id": "cover.included", "state": "off", "when": ANY},
    ]

    for _ in range(3):
        for entity_id in test_entities:
            hass.states.async_set(entity_id, STATE_ON)
            hass.states.async_set(entity_id, STATE_OFF)
        await async_wait_recording_done(hass)

        msg = await websocket_client.receive_json()
        assert msg["id"] == 7
        assert msg["type"] == "event"
        assert msg["event"]["events"] == [
            {"entity_id": "light.inc", "state": "on", "when": ANY},
            {"entity_id": "light.inc", "state": "off", "when": ANY},
            {"entity_id": "switch.any", "state": "on", "when": ANY},
            {"entity_id": "switch.any", "state": "off", "when": ANY},
            {"entity_id": "cover.included", "state": "on", "when": ANY},
            {"entity_id": "cover.included", "state": "off", "when": ANY},
        ]

    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "cover.included"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "cover.excluded"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {
            ATTR_NAME: "Mock automation switch matching entity",
            ATTR_ENTITY_ID: "switch.match_domain",
        },
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation switch matching domain", ATTR_DOMAIN: "switch"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation matches nothing"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "light.inc"},
    )

    await hass.async_block_till_done()

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": "cover.included",
            "message": "triggered",
            "name": "Mock automation 3",
            "source": None,
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": "switch.match_domain",
            "message": "triggered",
            "name": "Mock automation switch matching entity",
            "source": None,
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": None,
            "message": "triggered",
            "name": "Mock automation switch matching domain",
            "source": None,
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": None,
            "message": "triggered",
            "name": "Mock automation matches nothing",
            "source": None,
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": "light.inc",
            "message": "triggered",
            "name": "Mock automation 3",
            "source": None,
            "when": ANY,
        },
    ]
    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logbook_stream_excluded_entities_inherits_filters_from_recorder(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream inherits filters from recorder."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "automation", "script")
        ]
    )
    await async_setup_component(
        hass,
        logbook.DOMAIN,
        {
            logbook.DOMAIN: {
                CONF_EXCLUDE: {
                    CONF_ENTITIES: ["light.additional_excluded"],
                }
            },
            recorder.DOMAIN: {
                CONF_EXCLUDE: {
                    CONF_ENTITIES: ["light.exc"],
                    CONF_DOMAINS: ["switch"],
                    CONF_ENTITY_GLOBS: ["*.excluded", "*.no_matches"],
                }
            },
        },
    )
    await hass.async_block_till_done()

    hass.states.async_set("light.exc", STATE_ON)
    hass.states.async_set("light.exc", STATE_OFF)
    hass.states.async_set("switch.any", STATE_ON)
    hass.states.async_set("switch.any", STATE_OFF)
    hass.states.async_set("cover.excluded", STATE_ON)
    hass.states.async_set("cover.excluded", STATE_OFF)
    hass.states.async_set("light.additional_excluded", STATE_ON)
    hass.states.async_set("light.additional_excluded", STATE_OFF)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]
    assert msg["event"]["start_time"] == now.timestamp()
    assert msg["event"]["end_time"] > msg["event"]["start_time"]
    assert msg["event"]["partial"] is True

    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == []

    hass.states.async_set("light.exc", STATE_ON)
    hass.states.async_set("light.exc", STATE_OFF)
    hass.states.async_set("switch.any", STATE_ON)
    hass.states.async_set("switch.any", STATE_OFF)
    hass.states.async_set("cover.excluded", STATE_ON)
    hass.states.async_set("cover.excluded", STATE_OFF)
    hass.states.async_set("light.additional_excluded", STATE_ON)
    hass.states.async_set("light.additional_excluded", STATE_OFF)
    hass.states.async_set("light.alpha", "on")
    hass.states.async_set("light.alpha", "off")
    alpha_off_state: State = hass.states.get("light.alpha")
    hass.states.async_set("light.zulu", "on", {"color": "blue"})
    hass.states.async_set("light.zulu", "off", {"effect": "help"})
    zulu_off_state: State = hass.states.get("light.zulu")
    hass.states.async_set(
        "light.zulu", "on", {"effect": "help", "color": ["blue", "green"]}
    )
    zulu_on_state: State = hass.states.get("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_remove("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_set("light.zulu", "on", {"effect": "help", "color": "blue"})
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "light.alpha",
            "state": "off",
            "when": alpha_off_state.last_updated_timestamp,
        },
        {
            "entity_id": "light.zulu",
            "state": "off",
            "when": zulu_off_state.last_updated_timestamp,
        },
        {
            "entity_id": "light.zulu",
            "state": "on",
            "when": zulu_on_state.last_updated_timestamp,
        },
    ]

    await async_wait_recording_done(hass)
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "cover.excluded"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {
            ATTR_NAME: "Mock automation switch matching entity",
            ATTR_ENTITY_ID: "switch.match_domain",
        },
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation switch matching domain", ATTR_DOMAIN: "switch"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation matches nothing"},
    )
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: "light.keep"},
    )
    hass.states.async_set("cover.excluded", STATE_ON)
    hass.states.async_set("cover.excluded", STATE_OFF)
    await hass.async_block_till_done()
    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": None,
            "message": "triggered",
            "name": "Mock automation matches nothing",
            "source": None,
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": "light.keep",
            "message": "triggered",
            "name": "Mock automation 3",
            "source": None,
            "when": ANY,
        },
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )

    await hass.async_block_till_done()

    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]
    assert msg["event"]["start_time"] == now.timestamp()
    assert msg["event"]["end_time"] > msg["event"]["start_time"]
    assert msg["event"]["partial"] is True

    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == []

    hass.states.async_set("light.alpha", "on")
    hass.states.async_set("light.alpha", "off")
    alpha_off_state: State = hass.states.get("light.alpha")
    hass.states.async_set("light.zulu", "on", {"color": "blue"})
    hass.states.async_set("light.zulu", "off", {"effect": "help"})
    zulu_off_state: State = hass.states.get("light.zulu")
    hass.states.async_set(
        "light.zulu", "on", {"effect": "help", "color": ["blue", "green"]}
    )
    zulu_on_state: State = hass.states.get("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_remove("light.zulu")
    await hass.async_block_till_done()

    hass.states.async_set("light.zulu", "on", {"effect": "help", "color": "blue"})

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "light.alpha",
            "state": "off",
            "when": alpha_off_state.last_updated_timestamp,
        },
        {
            "entity_id": "light.zulu",
            "state": "off",
            "when": zulu_off_state.last_updated_timestamp,
        },
        {
            "entity_id": "light.zulu",
            "state": "on",
            "when": zulu_on_state.last_updated_timestamp,
        },
    ]

    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {
            ATTR_NAME: "Mock automation",
            ATTR_ENTITY_ID: "automation.mock_automation",
            ATTR_SOURCE: "numeric state of sensor.hungry_dogs",
        },
    )
    hass.bus.async_fire(
        EVENT_SCRIPT_STARTED,
        {
            ATTR_NAME: "Mock script",
            ATTR_ENTITY_ID: "script.mock_script",
            ATTR_SOURCE: "numeric state of sensor.hungry_dogs",
        },
    )
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_id": ANY,
            "domain": "automation",
            "entity_id": "automation.mock_automation",
            "message": "triggered by numeric state of sensor.hungry_dogs",
            "name": "Mock automation",
            "source": "numeric state of sensor.hungry_dogs",
            "when": ANY,
        },
        {
            "context_id": ANY,
            "domain": "script",
            "entity_id": "script.mock_script",
            "message": "started",
            "name": "Mock script",
            "when": ANY,
        },
        {
            "domain": "homeassistant",
            "icon": "mdi:home-assistant",
            "message": "started",
            "name": "Home Assistant",
            "when": ANY,
        },
    ]

    context = core.Context(
        id="01GTDGKBCH00GW0X276W5TEDDD",
        user_id="b400facee45711eaa9308bfd3d19e474",
    )
    automation_entity_id_test = "automation.alarm"
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {
            ATTR_NAME: "Mock automation",
            ATTR_ENTITY_ID: automation_entity_id_test,
            ATTR_SOURCE: "state of binary_sensor.dog_food_ready",
        },
        context=context,
    )
    hass.bus.async_fire(
        EVENT_SCRIPT_STARTED,
        {ATTR_NAME: "Mock script", ATTR_ENTITY_ID: "script.mock_script"},
        context=context,
    )
    hass.states.async_set(
        automation_entity_id_test,
        STATE_ON,
        {EntityStateAttribute.FRIENDLY_NAME: "Alarm Automation"},
        context=context,
    )
    entity_id_test = "alarm_control_panel.area_001"
    hass.states.async_set(entity_id_test, STATE_OFF, context=context)
    hass.states.async_set(entity_id_test, STATE_ON, context=context)
    entity_id_second = "alarm_control_panel.area_002"
    hass.states.async_set(entity_id_second, STATE_OFF, context=context)
    hass.states.async_set(entity_id_second, STATE_ON, context=context)

    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_id": "01GTDGKBCH00GW0X276W5TEDDD",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "domain": "automation",
            "entity_id": "automation.alarm",
            "message": "triggered by state of binary_sensor.dog_food_ready",
            "name": "Mock automation",
            "source": "state of binary_sensor.dog_food_ready",
            "when": ANY,
        },
        {
            "context_domain": "automation",
            "context_entity_id": "automation.alarm",
            "context_event_type": "automation_triggered",
            "context_id": "01GTDGKBCH00GW0X276W5TEDDD",
            "context_message": "triggered by state of binary_sensor.dog_food_ready",
            "context_name": "Mock automation",
            "context_source": "state of binary_sensor.dog_food_ready",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "domain": "script",
            "entity_id": "script.mock_script",
            "message": "started",
            "name": "Mock script",
            "when": ANY,
        },
        {
            "context_domain": "automation",
            "context_entity_id": "automation.alarm",
            "context_event_type": "automation_triggered",
            "context_message": "triggered by state of binary_sensor.dog_food_ready",
            "context_name": "Mock automation",
            "context_source": "state of binary_sensor.dog_food_ready",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "entity_id": "alarm_control_panel.area_001",
            "state": "on",
            "when": ANY,
        },
        {
            "context_domain": "automation",
            "context_entity_id": "automation.alarm",
            "context_event_type": "automation_triggered",
            "context_message": "triggered by state of binary_sensor.dog_food_ready",
            "context_name": "Mock automation",
            "context_source": "state of binary_sensor.dog_food_ready",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "entity_id": "alarm_control_panel.area_002",
            "state": "on",
            "when": ANY,
        },
    ]
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 2", ATTR_ENTITY_ID: automation_entity_id_test},
        context=context,
    )

    await hass.async_block_till_done()

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_domain": "automation",
            "context_entity_id": "automation.alarm",
            "context_event_type": "automation_triggered",
            "context_id": "01GTDGKBCH00GW0X276W5TEDDD",
            "context_message": "triggered by state of binary_sensor.dog_food_ready",
            "context_name": "Mock automation",
            "context_source": "state of binary_sensor.dog_food_ready",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "domain": "automation",
            "entity_id": "automation.alarm",
            "message": "triggered",
            "name": "Mock automation 2",
            "source": None,
            "when": ANY,
        }
    ]

    await async_wait_recording_done(hass)
    hass.bus.async_fire(
        EVENT_AUTOMATION_TRIGGERED,
        {ATTR_NAME: "Mock automation 3", ATTR_ENTITY_ID: automation_entity_id_test},
        context=context,
    )

    await hass.async_block_till_done()
    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_domain": "automation",
            "context_entity_id": "automation.alarm",
            "context_event_type": "automation_triggered",
            "context_id": "01GTDGKBCH00GW0X276W5TEDDD",
            "context_message": "triggered by state of binary_sensor.dog_food_ready",
            "context_name": "Mock automation",
            "context_source": "state of binary_sensor.dog_food_ready",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "domain": "automation",
            "entity_id": "automation.alarm",
            "message": "triggered",
            "name": "Mock automation 3",
            "source": None,
            "when": ANY,
        }
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_logbook_stream_state_attributes(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the live logbook stream exposes allowlisted state attributes."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["partial"] is True

    await hass.async_block_till_done()
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert "partial" not in msg["event"]
    assert msg["event"]["events"] == []

    hass.states.async_set("event.doorbell", STATE_UNKNOWN, {"event_type": None})
    hass.states.async_set(
        "event.doorbell",
        "2024-01-01T00:00:00.000+00:00",
        {"event_type": "ring", "supported_features": 1},
    )
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "event.doorbell",
            "state": "2024-01-01T00:00:00.000+00:00",
            "attributes": {"event_type": "ring"},
            "when": ANY,
        }
    ]


async def _async_get_live_and_history_events(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    write_states: Callable[[], None],
    request_data: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the entries of the live stream and of the history for the same states."""
    start_time = dt_util.utcnow().isoformat()
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "logbook/event_stream", "start_time": start_time, **request_data}
    )
    msg = await asyncio.wait_for(client.receive_json(), 2)
    assert msg["success"]
    msg = await asyncio.wait_for(client.receive_json(), 2)
    assert msg["event"]["partial"] is True
    await async_wait_recording_done(hass)
    msg = await asyncio.wait_for(client.receive_json(), 2)
    assert "partial" not in msg["event"]

    hass.states.async_set(LAST_ENTITY_ID, STATE_OFF)
    write_states()
    hass.states.async_set(LAST_ENTITY_ID, STATE_ON)
    live: list[dict[str, Any]] = []
    while not live or live[-1].get("entity_id") != LAST_ENTITY_ID:
        msg = await asyncio.wait_for(client.receive_json(), 2)
        live.extend(msg["event"]["events"])

    await async_wait_recording_done(hass)
    await client.send_json_auto_id(
        {"type": "logbook/get_events", "start_time": start_time, **request_data}
    )
    msg = await asyncio.wait_for(client.receive_json(), 2)
    assert msg["success"]
    return live[:-1], msg["result"][:-1]


@pytest.mark.parametrize(
    "request_data",
    [
        pytest.param({}, id="all"),
        pytest.param(
            {"entity_ids": [CLIMATE_ENTITY_ID, LAST_ENTITY_ID]}, id="entities"
        ),
    ],
)
@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param(
            ("heat", {"temperature": 72, "current_temperature": 70}),
            ("heat", {"temperature": 68.5, "current_temperature": 70}),
            [
                {
                    "message": "set temperature to 68.5",
                    "attribute_changes": {"temperature": {"old": 72, "new": 68.5}},
                }
            ],
            id="target",
        ),
        pytest.param(
            ("heat_cool", {"target_temp_low": 66, "target_temp_high": 76}),
            ("heat_cool", {"target_temp_low": 68, "target_temp_high": 74}),
            [
                {
                    "message": "set target_temp_low to 68, target_temp_high to 74",
                    "attribute_changes": {
                        "target_temp_low": {"old": 66, "new": 68},
                        "target_temp_high": {"old": 76, "new": 74},
                    },
                }
            ],
            id="target range",
        ),
        pytest.param(
            ("heat_cool", {"target_temp_low": 67, "target_temp_high": 72}),
            ("heat_cool", {"target_temp_low": 67, "target_temp_high": 74}),
            [
                {
                    "message": "set target_temp_high to 74",
                    "attribute_changes": {"target_temp_high": {"old": 72, "new": 74}},
                }
            ],
            id="upper target only",
        ),
        pytest.param(
            ("heat_cool", {"target_temp_low": 67, "target_temp_high": 72}),
            ("heat_cool", {"target_temp_low": 65, "target_temp_high": 72}),
            [
                {
                    "message": "set target_temp_low to 65",
                    "attribute_changes": {"target_temp_low": {"old": 67, "new": 65}},
                }
            ],
            id="lower target only",
        ),
        pytest.param(
            ("heat", {"temperature": 72}),
            ("cool", {"temperature": 76}),
            [
                {
                    "state": "cool",
                    "attribute_changes": {"temperature": {"old": 72, "new": 76}},
                }
            ],
            id="mode and target",
        ),
        pytest.param(
            ("heat", {"temperature": 72, "current_temperature": 70}),
            ("cool", {"temperature": 72, "current_temperature": 71}),
            [{"state": "cool"}],
            id="mode only",
        ),
        pytest.param(
            ("heat", {"temperature": 68, "current_temperature": 70}),
            ("heat", {"temperature": 68.0, "current_temperature": 71}),
            [],
            id="target in another number format",
        ),
        pytest.param(
            ("heat", {"temperature": 68, "target_temp_low": None}),
            ("heat", {"temperature": None, "target_temp_low": None}),
            [],
            id="target becomes unknown",
        ),
        pytest.param(
            ("heat", {"temperature": 68}),
            (
                "heat_cool",
                {"temperature": None, "target_temp_low": 67, "target_temp_high": 72},
            ),
            [
                {
                    "state": "heat_cool",
                    "attribute_changes": {
                        "target_temp_low": {"new": 67},
                        "target_temp_high": {"new": 72},
                    },
                }
            ],
            id="target to range",
        ),
        pytest.param(
            (
                "heat_cool",
                {"temperature": None, "target_temp_low": 67, "target_temp_high": 72},
            ),
            ("heat", {"temperature": 68}),
            [{"state": "heat", "attribute_changes": {"temperature": {"new": 68}}}],
            id="range to target",
        ),
        pytest.param(
            (
                "auto",
                {"temperature": 19, "target_temp_low": None, "target_temp_high": None},
            ),
            (
                "auto",
                {"temperature": None, "target_temp_low": 20, "target_temp_high": 23},
            ),
            [
                {
                    "message": "set target_temp_low to 20, target_temp_high to 23",
                    "attribute_changes": {
                        "target_temp_low": {"new": 20},
                        "target_temp_high": {"new": 23},
                    },
                }
            ],
            id="target to range in the same mode",
        ),
        pytest.param(
            ("auto", {"target_temp_low": 20, "target_temp_high": 23}),
            ("auto", {"temperature": 19}),
            [
                {
                    "message": "set temperature to 19",
                    "attribute_changes": {"temperature": {"new": 19}},
                }
            ],
            id="range to target in the same mode",
        ),
        pytest.param(
            ("off", {}),
            ("heat", {"temperature": 68}),
            [{"state": "heat", "attribute_changes": {"temperature": {"new": 68}}}],
            id="off without target to target",
        ),
        pytest.param(
            ("unavailable", {"min_temp": 45}),
            (
                "heat_cool",
                {"min_temp": 45, "target_temp_low": 67, "target_temp_high": 72},
            ),
            [{"state": "heat_cool"}],
            id="unavailable to range",
        ),
        pytest.param(
            ("unknown", {"min_temp": 45}),
            ("heat", {"min_temp": 45, "temperature": 68}),
            [{"state": "heat"}],
            id="unknown to target",
        ),
        pytest.param(
            ("heat", {"temperature": 72, "current_temperature": 70, "fan_mode": "low"}),
            ("heat", {"temperature": 72, "current_temperature": 71, "fan_mode": "on"}),
            [],
            id="other attributes",
        ),
        pytest.param(
            ("off", {"temperature": None}),
            ("off", {"temperature": 72}),
            [
                {
                    "message": "set temperature to 72",
                    "attribute_changes": {"temperature": {"new": 72}},
                }
            ],
            id="first target in the same mode",
        ),
        pytest.param(
            ("heat_cool", {"target_temp_low": 67, "target_temp_high": None}),
            ("heat_cool", {"target_temp_low": 67, "target_temp_high": 72}),
            [
                {
                    "message": "set target_temp_high to 72",
                    "attribute_changes": {"target_temp_high": {"new": 72}},
                }
            ],
            id="second target of a range",
        ),
        pytest.param(
            ("heat", {"min_temp": 45, "temperature": 72}),
            ("unavailable", {"min_temp": 45}),
            [{"state": "unavailable"}],
            id="available to unavailable",
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logged_attribute_changes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    request_data: dict[str, Any],
    old: tuple[str, dict[str, Any]],
    new: tuple[str, dict[str, Any]],
    expected: list[dict[str, Any]],
) -> None:
    """Test the live stream and the history list the same attribute changes."""
    await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)

    @callback
    def write_states() -> None:
        hass.states.async_set(CLIMATE_ENTITY_ID, *old)
        hass.states.async_set(CLIMATE_ENTITY_ID, *new)

    live, history = await _async_get_live_and_history_events(
        hass, hass_ws_client, write_states, request_data
    )

    assert live == [
        {"entity_id": CLIMATE_ENTITY_ID, "when": ANY, **entry} for entry in expected
    ]
    assert history == live


@pytest.mark.parametrize(
    ("config", "request_data"),
    [
        pytest.param({}, {}, id="all"),
        pytest.param(
            {"logbook": {"include": {"domains": ["climate", "light"]}}},
            {},
            id="all with a filter",
        ),
        pytest.param({}, {"context_id": "01GTDGKBCH00GW0X276W5TEDDD"}, id="context"),
        pytest.param(
            {}, {"entity_ids": [CLIMATE_ENTITY_ID, LIGHT_ENTITY_ID]}, id="entities"
        ),
        pytest.param(
            {},
            {
                "entity_ids": [CLIMATE_ENTITY_ID, LIGHT_ENTITY_ID],
                "device_ids": ["device"],
            },
            id="entities and devices",
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_logged_attribute_changes_order(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    config: dict[str, Any],
    request_data: dict[str, Any],
) -> None:
    """Test attribute and state changes are listed once and in order."""
    await async_setup_component(hass, "logbook", config)
    await async_recorder_block_till_done(hass)
    start_time = dt_util.utcnow().isoformat()
    context = core.Context(id="01GTDGKBCH00GW0X276W5TEDDD")
    for entity_id, state, attributes in (
        (CLIMATE_ENTITY_ID, "heat", {"temperature": 72}),
        (LIGHT_ENTITY_ID, STATE_OFF, {}),
        (CLIMATE_ENTITY_ID, "heat", {"temperature": 68}),
        (LIGHT_ENTITY_ID, STATE_ON, {}),
        (CLIMATE_ENTITY_ID, "cool", {"temperature": 76}),
        (CLIMATE_ENTITY_ID, "cool", {"temperature": 76, "current_temperature": 80}),
        (CLIMATE_ENTITY_ID, "cool", {"temperature": 74, "current_temperature": 80}),
        (LIGHT_ENTITY_ID, STATE_OFF, {}),
    ):
        hass.states.async_set(entity_id, state, attributes, context=context)
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "logbook/get_events", "start_time": start_time, **request_data}
    )
    msg = await asyncio.wait_for(client.receive_json(), 2)

    assert [
        (entry["entity_id"], entry.get("state"), entry.get("attribute_changes"))
        for entry in msg["result"]
    ] == [
        (CLIMATE_ENTITY_ID, None, {"temperature": {"old": 72, "new": 68}}),
        (LIGHT_ENTITY_ID, STATE_ON, None),
        (CLIMATE_ENTITY_ID, "cool", {"temperature": {"old": 68, "new": 76}}),
        (CLIMATE_ENTITY_ID, None, {"temperature": {"old": 76, "new": 74}}),
        (LIGHT_ENTITY_ID, STATE_OFF, None),
    ]


@pytest.mark.usefixtures("recorder_mock")
@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logged_attribute_changes_other_domain(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the attributes are only logged for the domains that name them."""
    await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)

    @callback
    def write_states() -> None:
        hass.states.async_set(CLIMATE_ENTITY_ID, "heat", {"temperature": 72})
        hass.states.async_set(WATER_HEATER_ENTITY_ID, "eco", {"temperature": 120})
        hass.states.async_set(WATER_HEATER_ENTITY_ID, "eco", {"temperature": 130})
        hass.states.async_set(CLIMATE_ENTITY_ID, "heat", {"temperature": 68})

    live, history = await _async_get_live_and_history_events(
        hass, hass_ws_client, write_states, {}
    )

    assert [entry["entity_id"] for entry in live] == [CLIMATE_ENTITY_ID]
    assert history == live


@pytest.mark.usefixtures("recorder_mock")
@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logged_attribute_changes_context(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test an attribute change names the user or the automation that made it."""
    await async_setup_component(hass, "logbook", {})
    await async_setup_component(hass, "automation", {})
    await async_recorder_block_till_done(hass)
    user_context = core.Context(user_id="b400facee45711eaa9308bfd3d19e474")
    automation_context = core.Context()

    @callback
    def write_states() -> None:
        hass.states.async_set(CLIMATE_ENTITY_ID, "heat", {"temperature": 72})
        hass.bus.async_fire(
            EVENT_CALL_SERVICE,
            {
                "domain": "climate",
                "service": "set_temperature",
                "service_data": {ATTR_ENTITY_ID: CLIMATE_ENTITY_ID},
            },
            context=user_context,
        )
        hass.states.async_set(
            CLIMATE_ENTITY_ID, "heat", {"temperature": 70}, context=user_context
        )
        hass.bus.async_fire(
            EVENT_AUTOMATION_TRIGGERED,
            {ATTR_NAME: "Night setback", ATTR_ENTITY_ID: "automation.night_setback"},
            context=automation_context,
        )
        hass.states.async_set(
            CLIMATE_ENTITY_ID, "heat", {"temperature": 64}, context=automation_context
        )

    live, history = await _async_get_live_and_history_events(
        hass, hass_ws_client, write_states, {}
    )

    assert history == live
    by_user, _, by_automation = live
    assert by_user["attribute_changes"] == {"temperature": {"old": 72, "new": 70}}
    assert by_user["context_user_id"] == user_context.user_id
    assert by_user["context_service"] == "set_temperature"
    assert by_automation["attribute_changes"] == {"temperature": {"old": 70, "new": 64}}
    assert by_automation["context_event_type"] == EVENT_AUTOMATION_TRIGGERED
    assert by_automation["context_entity_id"] == "automation.night_setback"


@pytest.mark.usefixtures("recorder_mock")
@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_unlogged_attribute_change_is_not_a_cause(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the history does not name a skipped change as the cause of an entry."""
    await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)
    context = core.Context()

    @callback
    def write_states() -> None:
        hass.states.async_set(FAN_ENTITY_ID, STATE_OFF)
        hass.states.async_set(CLIMATE_ENTITY_ID, "heat", {"temperature": 72})
        hass.states.async_set(
            CLIMATE_ENTITY_ID, "heat", {"temperature": None}, context=context
        )
        hass.states.async_set(FAN_ENTITY_ID, STATE_ON, context=context)

    _, history = await _async_get_live_and_history_events(
        hass, hass_ws_client, write_states, {}
    )

    assert history == [{"entity_id": FAN_ENTITY_ID, "state": STATE_ON, "when": ANY}]


@pytest.mark.usefixtures("recorder_mock")
async def test_state_change_while_recorder_is_disabled(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a later update does not list a state change that was not recorded."""
    await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)
    start_time = dt_util.utcnow().isoformat()

    hass.states.async_set(LIGHT_ENTITY_ID, STATE_OFF)
    hass.states.async_set(CLIMATE_ENTITY_ID, "heat", {"temperature": 72})
    await async_wait_recording_done(hass)
    get_instance(hass).set_enable(False)
    hass.states.async_set(LIGHT_ENTITY_ID, STATE_ON)
    hass.states.async_set(CLIMATE_ENTITY_ID, "cool", {"temperature": 72})
    await async_wait_recording_done(hass)
    get_instance(hass).set_enable(True)
    hass.states.async_set(LIGHT_ENTITY_ID, STATE_ON, {"brightness": 100})
    hass.states.async_set(CLIMATE_ENTITY_ID, "cool", {"temperature": 76})
    hass.states.async_set(CLIMATE_ENTITY_ID, "cool", {"temperature": 78})
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "logbook/get_events", "start_time": start_time}
    )
    msg = await asyncio.wait_for(client.receive_json(), 2)

    assert msg["result"] == [
        {
            "entity_id": CLIMATE_ENTITY_ID,
            "message": "set temperature to 78",
            "attribute_changes": {"temperature": {"old": 76, "new": 78}},
            "when": ANY,
        }
    ]


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_entities(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream with specific entities."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )

    await hass.async_block_till_done()
    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": ["light.small", "binary_sensor.is_light"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "start_time" in msg["event"]
    assert "end_time" in msg["event"]
    assert msg["event"]["partial"] is True
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]

    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "start_time" in msg["event"]
    assert "end_time" in msg["event"]
    assert "partial" not in msg["event"]
    assert msg["event"]["events"] == []

    hass.states.async_set("light.alpha", STATE_ON)
    hass.states.async_set("light.alpha", STATE_OFF)
    hass.states.async_set("light.small", STATE_OFF, {"effect": "help", "color": "blue"})

    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "light.small",
            "state": "off",
            "when": ANY,
        },
    ]

    hass.states.async_remove("light.alpha")
    hass.states.async_remove("light.small")
    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_entities_with_end_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook stream with specific entities and an end_time."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )

    await hass.async_block_till_done()
    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "end_time": (now + timedelta(minutes=10)).isoformat(),
            "entity_ids": ["light.small", "binary_sensor.is_light"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["partial"] is True
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]

    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]
    assert msg["event"]["events"] == []

    hass.states.async_set("light.alpha", STATE_ON)
    hass.states.async_set("light.alpha", STATE_OFF)
    hass.states.async_set("light.small", STATE_OFF, {"effect": "help", "color": "blue"})

    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "light.small",
            "state": "off",
            "when": ANY,
        },
    ]

    hass.states.async_remove("light.alpha")
    hass.states.async_remove("light.small")
    await hass.async_block_till_done()

    async_fire_time_changed(hass, now + timedelta(minutes=11))
    await hass.async_block_till_done()

    # These states should not be sent since we should be unsubscribed
    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("light.small", STATE_OFF)
    await hass.async_block_till_done()

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_entities_past_only(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream with specific entities in the past."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )

    await hass.async_block_till_done()
    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "end_time": (dt_util.utcnow() - timedelta(microseconds=1)).isoformat(),
            "entity_ids": ["light.small", "binary_sensor.is_light"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]

    # These states should not be sent since we should be unsubscribed
    # since we only asked for the past
    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("light.small", STATE_OFF)
    await hass.async_block_till_done()

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_big_query(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream and ask for a large time frame.

    We should get the data for the first 24 hours in the first message, and
    anything older will come in a followup message.
    """
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )

    await hass.async_block_till_done()
    four_days_ago = now - timedelta(days=4)
    five_days_ago = now - timedelta(days=5)

    with freeze_time(four_days_ago):
        hass.states.async_set("binary_sensor.four_days_ago", STATE_ON)
        hass.states.async_set("binary_sensor.four_days_ago", STATE_OFF)
        four_day_old_state: State = hass.states.get("binary_sensor.four_days_ago")
        await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    # Verify our state was recorded in the past
    assert (now - four_day_old_state.last_updated).total_seconds() > 86400 * 3

    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    current_state: State = hass.states.get("binary_sensor.is_light")

    # Verify our new state was recorded in the recent timeframe
    assert (now - current_state.last_updated).total_seconds() < 2

    await async_wait_recording_done(hass)

    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": five_days_ago.isoformat(),
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # With a big query we get the current state first
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "on",
            "when": current_state.last_updated_timestamp,
        }
    ]

    # With a big query we get the old states second
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["partial"] is True
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.four_days_ago",
            "state": "off",
            "when": four_day_old_state.last_updated_timestamp,
        }
    ]

    # And finally a response without partial set to indicate no more
    # historical data is coming
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_unsubscribe_logbook_stream_device(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test subscribe/unsubscribe logbook stream with a device."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    devices = await _async_mock_devices_with_logbook_platform(hass, device_registry)
    device = devices[0]
    device2 = devices[1]

    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "device_ids": [device.id, device2.id],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    await async_wait_recording_done(hass)

    # There are no answers to our initial query
    # so we get an empty reply. This is to ensure
    # consumers of the api know there are no results
    # and its not a failure case. This is useful
    # in the frontend so we can tell the user there
    # are no results vs waiting for them to appear
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" in msg["event"]
    await async_wait_recording_done(hass)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" not in msg["event"]
    await async_wait_recording_done(hass)

    hass.states.async_set("binary_sensor.should_not_appear", STATE_ON)
    hass.states.async_set("binary_sensor.should_not_appear", STATE_OFF)
    hass.bus.async_fire("mock_event", {"device_id": device.id})
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"domain": "test", "message": "is on fire", "name": "device name", "when": ANY}
    ]

    for _ in range(3):
        hass.bus.async_fire("mock_event", {"device_id": device.id})
        hass.bus.async_fire("mock_event", {"device_id": device2.id})
        await hass.async_block_till_done()

        msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
        assert msg["id"] == 7
        assert msg["type"] == "event"
        assert msg["event"]["events"] == [
            {
                "domain": "test",
                "message": "is on fire",
                "name": "device name",
                "when": ANY,
            },
            {
                "domain": "test",
                "message": "is on fire",
                "name": "device name",
                "when": ANY,
            },
        ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


async def test_event_stream_bad_start_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test event_stream bad start time."""
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/event_stream",
            "start_time": "cats",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_start_time"


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logbook_stream_match_multiple_entities(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test logbook stream with a described integration that uses multiple entities."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    entry = await _async_mock_entity_with_logbook_platform(hass, entity_registry)
    entity_id = entry.entity_id
    hass.states.async_set(entity_id, STATE_ON)

    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": [entity_id],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # There are no answers to our initial query
    # so we get an empty reply. This is to ensure
    # consumers of the api know there are no results
    # and its not a failure case. This is useful
    # in the frontend so we can tell the user there
    # are no results vs waiting for them to appear
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" in msg["event"]
    await async_wait_recording_done(hass)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" not in msg["event"]
    await async_wait_recording_done(hass)

    hass.states.async_set("binary_sensor.should_not_appear", STATE_ON)
    hass.states.async_set("binary_sensor.should_not_appear", STATE_OFF)
    context = core.Context(
        id="01GTDGKBCH00GW0X276W5TEDDD",
        user_id="b400facee45711eaa9308bfd3d19e474",
    )
    hass.bus.async_fire(
        "mock_event", {"entity_id": ["sensor.any", entity_id]}, context=context
    )
    hass.bus.async_fire("mock_event", {"entity_id": [f"sensor.any,{entity_id}"]})
    hass.bus.async_fire("mock_event", {"entity_id": ["sensor.no_match", "light.off"]})
    hass.states.async_set(entity_id, STATE_OFF, context=context)
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "domain": "test",
            "message": "is on fire",
            "name": "device name",
            "when": ANY,
        },
        {
            "context_domain": "test",
            "context_event_type": "mock_event",
            "context_message": "is on fire",
            "context_name": "device name",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "entity_id": "sensor.test",
            "state": "off",
            "when": ANY,
        },
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logbook_stream_match_multiple_entities_one_with_broken_logbook_platform(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test logbook stream with a described integration that uses multiple entities.

    One of the entities has a broken logbook platform.
    """
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    entry = await _async_mock_entity_with_broken_logbook_platform(hass, entity_registry)
    entity_id = entry.entity_id
    hass.states.async_set(entity_id, STATE_ON)

    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": [entity_id],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # There are no answers to our initial query
    # so we get an empty reply. This is to ensure
    # consumers of the api know there are no results
    # and its not a failure case. This is useful
    # in the frontend so we can tell the user there
    # are no results vs waiting for them to appear
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" in msg["event"]
    await async_wait_recording_done(hass)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" not in msg["event"]
    await async_wait_recording_done(hass)

    hass.states.async_set("binary_sensor.should_not_appear", STATE_ON)
    hass.states.async_set("binary_sensor.should_not_appear", STATE_OFF)
    context = core.Context(
        id="01GTDGKBCH00GW0X276W5TEDDD",
        user_id="b400facee45711eaa9308bfd3d19e474",
    )
    hass.bus.async_fire(
        "mock_event", {"entity_id": ["sensor.any", entity_id]}, context=context
    )
    hass.bus.async_fire("mock_event", {"entity_id": [f"sensor.any,{entity_id}"]})
    hass.bus.async_fire("mock_event", {"entity_id": ["sensor.no_match", "light.off"]})
    hass.states.async_set(entity_id, STATE_OFF, context=context)
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "sensor.test",
            "context_domain": "test",
            "context_event_type": "mock_event",
            "context_user_id": "b400facee45711eaa9308bfd3d19e474",
            "state": "off",
            "when": ANY,
        },
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)

    assert "Error with test describe event" in caplog.text


async def test_event_stream_bad_end_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test event_stream bad end time."""
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)
    utc_now = dt_util.utcnow()

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "logbook/event_stream",
            "start_time": utc_now.isoformat(),
            "end_time": "cats",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_end_time"

    await client.send_json(
        {
            "id": 2,
            "type": "logbook/event_stream",
            "start_time": utc_now.isoformat(),
            "end_time": (utc_now - timedelta(hours=5)).isoformat(),
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_end_time"


async def test_live_stream_with_one_second_commit_interval(
    async_setup_recorder_instance: RecorderInstanceGenerator,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the recorder with a 1s commit interval."""
    config = {recorder.CONF_COMMIT_INTERVAL: 0.5}
    await async_setup_recorder_instance(hass, config)
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    devices = await _async_mock_devices_with_logbook_platform(hass, device_registry)
    device = devices[0]

    await hass.async_block_till_done()

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "1"})

    await async_wait_recording_done(hass)

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "2"})

    await hass.async_block_till_done()

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "3"})

    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "device_ids": [device.id],
        }
    )
    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "4"})

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "5"})

    received_rows = []
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    received_rows.extend(msg["event"]["events"])

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "6"})

    await hass.async_block_till_done()

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "7"})

    while len(received_rows) < 7:
        msg = await asyncio.wait_for(websocket_client.receive_json(), 2.5)
        assert msg["id"] == 7
        assert msg["type"] == "event"
        received_rows.extend(msg["event"]["events"])

    # Make sure we get rows back in order
    assert received_rows == [
        {"domain": "test", "message": "1", "name": "device name", "when": ANY},
        {"domain": "test", "message": "2", "name": "device name", "when": ANY},
        {"domain": "test", "message": "3", "name": "device name", "when": ANY},
        {"domain": "test", "message": "4", "name": "device name", "when": ANY},
        {"domain": "test", "message": "5", "name": "device name", "when": ANY},
        {"domain": "test", "message": "6", "name": "device name", "when": ANY},
        {"domain": "test", "message": "7", "name": "device name", "when": ANY},
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_disconnected(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test subscribe/unsubscribe logbook stream gets disconnected."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)

    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    # We will compare event subscriptions after closing the websocket connection,
    # count the listeners before setting it up
    init_listeners = hass.bus.async_listeners()
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": ["light.small", "binary_sensor.is_light"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]

    await websocket_client.close()
    await hass.async_block_till_done()

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_stream_consumer_stop_processing(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we unsubscribe if the stream consumer fails or is canceled."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)
    init_listeners = hass.bus.async_listeners()
    hass.states.async_set("light.small", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()

    after_ws_created_listeners = hass.bus.async_listeners()

    with (
        patch.object(websocket_api, "MAX_PENDING_LOGBOOK_EVENTS", 5),
        patch.object(websocket_api, "_async_events_consumer"),
    ):
        await websocket_client.send_json(
            {
                "id": 7,
                "type": "logbook/event_stream",
                "start_time": now.isoformat(),
                "entity_ids": ["light.small", "binary_sensor.is_light"],
            }
        )
        await async_wait_recording_done(hass)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) != listeners_without_writes(init_listeners)
    for _ in range(5):
        hass.states.async_set("binary_sensor.is_light", STATE_ON)
        hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    await async_wait_recording_done(hass)

    # Check our listener got unsubscribed because
    # the queue got full and the overload safety tripped
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(after_ws_created_listeners)
    await websocket_client.close()
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_recorder_is_far_behind(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test we still start live streaming if the recorder is far behind."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)
    devices = await _async_mock_devices_with_logbook_platform(hass, device_registry)
    device = devices[0]
    await async_wait_recording_done(hass)

    # Block the recorder queue
    await async_block_recorder(hass, 0.3)
    await hass.async_block_till_done()

    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "device_ids": [device.id],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # There are no answers to our initial query
    # so we get an empty reply. This is to ensure
    # consumers of the api know there are no results
    # and its not a failure case. This is useful
    # in the frontend so we can tell the user there
    # are no results vs waiting for them to appear
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    await async_wait_recording_done(hass)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "1"})
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"domain": "test", "message": "1", "name": "device name", "when": ANY}
    ]

    hass.bus.async_fire("mock_event", {"device_id": device.id, "message": "2"})
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"domain": "test", "message": "2", "name": "device name", "when": ANY}
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_all_entities_are_continuous(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook stream with always-filtered entities."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)
    entity_ids = ("sensor.uom", "sensor.uom_two")

    def _cycle_entities():
        for entity_id in entity_ids:
            for state in ("1", "2", "3"):
                hass.states.async_set(
                    entity_id, state, {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"}
                )
                hass.states.async_set("counter.any", state)
                hass.states.async_set("image.any", state)
                hass.states.async_set("proximity.any", state)

    # We will compare event subscriptions after closing the websocket connection,
    # count the listeners before setting it up
    init_listeners = hass.bus.async_listeners()
    _cycle_entities()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.uom", "counter.any", "image.any", "proximity.any"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    _cycle_entities()
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    await websocket_client.close()
    await hass.async_block_till_done()

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_all_entities_have_uom_multiple(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook stream for multiple always-filtered entities."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)
    entity_ids = ("sensor.uom", "sensor.uom_two")

    def _cycle_entities():
        for entity_id in entity_ids:
            for state in ("1", "2", "3"):
                hass.states.async_set(
                    entity_id, state, {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"}
                )

    # We will compare event subscriptions after closing the websocket connection,
    # count the listeners before setting it up
    init_listeners = hass.bus.async_listeners()
    _cycle_entities()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": [*entity_ids],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    _cycle_entities()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []

    await websocket_client.close()
    await hass.async_block_till_done()

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_entities_some_have_uom_multiple(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook stream with uom filtered entities and non-filtered entities."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)
    filtered_entity_ids = ("sensor.uom", "sensor.uom_two")
    non_filtered_entity_ids = ("sensor.keep", "sensor.keep_two")

    def _cycle_entities():
        for entity_id in filtered_entity_ids:
            for state in ("1", "2", "3"):
                hass.states.async_set(
                    entity_id, state, {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"}
                )
        for entity_id in non_filtered_entity_ids:
            for state in (STATE_ON, STATE_OFF):
                hass.states.async_set(entity_id, state)

    # We will compare event subscriptions after closing the websocket connection,
    # count the listeners before setting it up
    init_listeners = hass.bus.async_listeners()
    _cycle_entities()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": [*filtered_entity_ids, *non_filtered_entity_ids],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"entity_id": "sensor.keep", "state": "off", "when": ANY},
        {"entity_id": "sensor.keep_two", "state": "off", "when": ANY},
    ]
    assert msg["event"]["partial"] is True

    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]
    assert msg["event"]["events"] == []

    _cycle_entities()
    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()
    _cycle_entities()
    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"entity_id": "sensor.keep", "state": "on", "when": ANY},
        {"entity_id": "sensor.keep", "state": "off", "when": ANY},
        {"entity_id": "sensor.keep_two", "state": "on", "when": ANY},
        {"entity_id": "sensor.keep_two", "state": "off", "when": ANY},
    ]
    assert "partial" not in msg["event"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"entity_id": "sensor.keep", "state": "on", "when": ANY},
        {"entity_id": "sensor.keep", "state": "off", "when": ANY},
        {"entity_id": "sensor.keep_two", "state": "on", "when": ANY},
        {"entity_id": "sensor.keep_two", "state": "off", "when": ANY},
    ]

    assert "partial" not in msg["event"]

    await websocket_client.close()
    await hass.async_block_till_done()

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_logbook_stream_ignores_forced_updates(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test logbook live stream ignores forced updates."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )

    await hass.async_block_till_done()

    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    state: State = hass.states.get("binary_sensor.is_light")
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": "off",
            "when": state.last_updated_timestamp,
        }
    ]
    assert msg["event"]["start_time"] == now.timestamp()
    assert msg["event"]["end_time"] > msg["event"]["start_time"]
    assert msg["event"]["partial"] is True

    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == []

    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    hass.states.async_set("binary_sensor.is_light", STATE_OFF)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": STATE_ON,
            "when": ANY,
        },
        {
            "entity_id": "binary_sensor.is_light",
            "state": STATE_OFF,
            "when": ANY,
        },
    ]

    # Now we force an update to make sure we ignore
    # forced updates when the state has not actually changed

    hass.states.async_set("binary_sensor.is_light", STATE_ON)
    for _ in range(3):
        hass.states.async_set("binary_sensor.is_light", STATE_OFF, force_update=True)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]["events"]
    assert msg["event"]["events"] == [
        {
            "entity_id": "binary_sensor.is_light",
            "state": STATE_ON,
            "when": ANY,
        },
        # We should only get the first one and ignore
        # the other forced updates since the state
        # has not actually changed
        {
            "entity_id": "binary_sensor.is_light",
            "state": STATE_OFF,
            "when": ANY,
        },
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_subscribe_all_entities_are_continuous_with_device(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test logbook stream with always-filtered entities and device."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook", "automation", "script")
        ]
    )
    await async_wait_recording_done(hass)
    devices = await _async_mock_devices_with_logbook_platform(hass, device_registry)
    device = devices[0]
    device2 = devices[1]

    entity_ids = ("sensor.uom", "sensor.uom_two")

    def _create_events():
        for entity_id in entity_ids:
            for state in ("1", "2", "3"):
                hass.states.async_set(
                    entity_id, state, {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"}
                )
                hass.states.async_set("counter.any", state)
                hass.states.async_set("image.any", state)
                hass.states.async_set("proximity.any", state)
        hass.bus.async_fire("mock_event", {"device_id": device.id})
        hass.bus.async_fire("mock_event", {"device_id": device2.id})

    # We will compare event subscriptions after closing the websocket connection,
    # count the listeners before setting it up
    init_listeners = hass.bus.async_listeners()
    _create_events()

    await async_wait_recording_done(hass)
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.uom", "counter.any", "image.any", "proximity.any"],
            "device_ids": [device.id, device2.id],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == [
        {"domain": "test", "message": "is on fire", "name": "device name", "when": ANY},
        {"domain": "test", "message": "is on fire", "name": "device name", "when": ANY},
    ]
    assert msg["event"]["partial"] is True

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" not in msg["event"]

    for _ in range(2):
        _create_events()
        msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
        assert msg["id"] == 7
        assert msg["type"] == "event"
        assert msg["event"]["events"] == [
            {
                "domain": "test",
                "message": "is on fire",
                "name": "device name",
                "when": ANY,
            },
            {
                "domain": "test",
                "message": "is on fire",
                "name": "device name",
                "when": ANY,
            },
        ]
        assert "partial" not in msg["event"]

    await websocket_client.close()
    await hass.async_block_till_done()

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@pytest.mark.parametrize("params", [{"entity_ids": ["binary_sensor.is_light"]}, {}])
async def test_live_stream_with_changed_state_change(
    async_setup_recorder_instance: RecorderInstanceGenerator,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    params: dict[str, Any],
) -> None:
    """Test the live logbook stream with chained events."""
    config = {recorder.CONF_COMMIT_INTERVAL: 0.5}
    await async_setup_recorder_instance(hass, config)
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )

    hass.states.async_set("binary_sensor.is_light", "unavailable")
    hass.states.async_set("binary_sensor.is_light", "unknown")
    await async_wait_recording_done(hass)

    @callback
    def auto_off_listener(event):
        hass.states.async_set("binary_sensor.is_light", STATE_OFF)

    async_track_state_change_event(hass, ["binary_sensor.is_light"], auto_off_listener)

    websocket_client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            **params,
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.is_light", STATE_ON)

    received_rows = []
    while len(received_rows) < 3:
        msg = await asyncio.wait_for(websocket_client.receive_json(), 2.5)
        assert msg["id"] == 7
        assert msg["type"] == "event"
        received_rows.extend(msg["event"]["events"])

    # Make sure we get rows back in order
    assert received_rows == [
        {"entity_id": "binary_sensor.is_light", "state": "unknown", "when": ANY},
        {"entity_id": "binary_sensor.is_light", "state": "on", "when": ANY},
        {"entity_id": "binary_sensor.is_light", "state": "off", "when": ANY},
    ]

    await websocket_client.send_json(
        {"id": 8, "type": "unsubscribe_events", "subscription": 7}
    )
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)

    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@pytest.mark.parametrize(
    ("entity_id", "attributes", "result_count"),
    [
        (
            "light.kitchen",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any", "brightness": 100},
            1,  # Light is not a filterable domain
        ),
        (
            "sensor.sensor0",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"},
            0,  # Sensor with UoM is always filtered
        ),
        (
            "sensor.sensor1",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.AQI},
            0,  # Sensor with a numeric device class is always filtered
        ),
        (
            "sensor.sensor2",
            {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.ENUM},
            1,  # Sensor with a non-numeric device class is not filtered
        ),
        (
            "sensor.sensor3",
            {SensorEntityCapabilityAttribute.STATE_CLASS: "any"},
            0,  # Sensor with state class is always filtered
        ),
        (
            "sensor.sensor4",
            {},
            1,  # Sensor with no UoM, device_class, or state_class is not filtered
        ),
        (
            "number.number0",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"},
            1,  # Non-sensor domains are not filtered by presence of UoM
        ),
        (
            "number.number1",
            {},
            1,  # Not a filtered domain
        ),
        (
            "input_number.number0",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "any"},
            1,  # Non-sensor domains are not filtered by presence of UoM
        ),
        (
            "input_number.number1",
            {},
            1,  # Not a filtered domain
        ),
        (
            "counter.counter0",
            {},
            0,  # Counter is an always continuous domain
        ),
        (
            "image.map0",
            {},
            0,  # Image is an always continuous domain
        ),
        (
            "zone.home",
            {},
            1,  # Zone is not an always continuous domain
        ),
    ],
)
@patch("homeassistant.components.logbook.websocket_api.EVENT_COALESCE_TIME", 0)
async def test_consistent_stream_and_recorder_filtering(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entity_id: str,
    attributes: dict,
    result_count: int,
) -> None:
    """Test logbook stream and get_events use consistent filtering."""
    now = dt_util.utcnow()
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await async_recorder_block_till_done(hass)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)

    hass.states.async_set(entity_id, "1.0", attributes)
    hass.states.async_set("binary_sensor.other_entity", "off")

    await hass.async_block_till_done()

    await async_wait_recording_done(hass)

    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 1,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "entity_ids": [entity_id, "binary_sensor.other_entity"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 1
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" in msg["event"]
    await async_wait_recording_done(hass)

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 1
    assert msg["type"] == "event"
    assert msg["event"]["events"] == []
    assert "partial" not in msg["event"]
    await async_wait_recording_done(hass)

    hass.states.async_set(
        entity_id,
        "2.0",
        attributes,
    )
    hass.states.async_set("binary_sensor.other_entity", "on")
    await get_instance(hass).async_block_till_done()
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 1
    assert msg["type"] == "event"
    assert "partial" not in msg["event"]
    assert len(msg["event"]["events"]) == 1 + result_count

    await hass.async_block_till_done()

    await async_wait_recording_done(hass)

    await websocket_client.send_json(
        {
            "id": 2,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": [entity_id],
        }
    )
    response = await websocket_client.receive_json()
    assert response["success"]
    assert response["id"] == 2

    results = response["result"]
    assert len(results) == result_count


@pytest.mark.usefixtures("recorder_mock")
async def test_logbook_stream_user_id_from_parent_context(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test user attribution from parent context in live event stream.

    Simulates the generic_thermostat pattern where a child context
    (no user_id) is created for the heater service call, while the
    parent context (from the user's set_hvac_mode call) has the user_id.

    The live stream uses memoize_new_contexts=False, so context_lookup
    is empty. User_id must be resolved via the context_user_ids map.
    """
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    setup_thermostat_context_test_entities(hass)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    now = dt_util.utcnow()
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {"id": 7, "type": "logbook/event_stream", "start_time": now.isoformat()}
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Receive historical events (partial) and sync message
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["partial"] is True

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["events"] == []

    # Simulate the full generic_thermostat chain as live events
    parent_context, _ = simulate_thermostat_context_chain(hass)
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"

    assert_thermostat_context_chain_events(msg["event"]["events"], parent_context)


@pytest.mark.usefixtures("recorder_mock")
async def test_logbook_stream_user_id_from_parent_context_filtered(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test user attribution from parent context in filtered live event stream.

    Same scenario as test_logbook_stream_user_id_from_parent_context but
    with entity_ids in the subscription, matching what the frontend does.
    This exercises the filtered event subscription path where
    EVENT_CALL_SERVICE must be explicitly included and matched via
    service_data.
    """
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    setup_thermostat_context_test_entities(hass)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    now = dt_util.utcnow()
    websocket_client = await hass_ws_client()
    # Subscribe with entity_ids, matching what the frontend logbook card does
    end_time = now + timedelta(hours=3)
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["climate.living_room", "switch.heater"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Receive historical events (partial) and sync message
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["partial"] is True

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["events"] == []

    # Simulate the full chain as live events
    parent_context, _ = simulate_thermostat_context_chain(hass)
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"

    assert_thermostat_context_chain_events(msg["event"]["events"], parent_context)


@pytest.mark.usefixtures("recorder_mock")
async def test_logbook_stream_parent_context_bridges_historical_to_live(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test parent-context user attribution bridges the historical→live switch.

    Scenario: a user fires a service call (parent context) that triggers a
    child state change BEFORE the websocket subscription is opened. The
    parent's call_service event lives only in the historical window. After
    the historical backfill completes and the stream switches to live, a
    NEW state change reusing the same child context (whose parent_id points
    back at the historical parent) fires. The live event must inherit the
    user_id from the historical parent — which can only happen if the
    historical pre-pass populated the persistent LRU cache so the live
    consumer can find it.
    """
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    setup_thermostat_context_test_entities(hass)
    await hass.async_block_till_done()

    user_id = "b400facee45711eaa9308bfd3d19e474"
    parent_context = core.Context(
        id="01GTDGKBCH00GW0X476W5TVAAA",
        user_id=user_id,
    )
    child_context = core.Context(
        id="01GTDGKBCH00GW0X476W5TVDDD",
        parent_id=parent_context.id,
    )

    # Fire the parent service call and the first child state change BEFORE
    # the websocket subscription. These will live in the historical window.
    start_time = dt_util.utcnow()
    hass.bus.async_fire(
        EVENT_CALL_SERVICE,
        {
            "domain": "climate",
            "service": "set_hvac_mode",
            "service_data": {TargetKey.ENTITY_ID: "climate.living_room"},
        },
        context=parent_context,
    )
    hass.bus.async_fire(
        EVENT_CALL_SERVICE,
        {
            "domain": "homeassistant",
            "service": "turn_on",
            "service_data": {TargetKey.ENTITY_ID: "switch.heater"},
        },
        context=child_context,
    )
    hass.states.async_set(
        "switch.heater",
        STATE_ON,
        {EntityStateAttribute.FRIENDLY_NAME: "Heater"},
        context=child_context,
    )
    await async_wait_recording_done(hass)

    # Open a filtered subscription. The filtered query path excludes the
    # parent's set_hvac_mode call_service from the historical row stream
    # because its event_data references climate.living_room, not
    # switch.heater. The pre-pass must fetch the parent and populate the
    # persistent LRU so the upcoming live event can resolve attribution.
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": start_time.isoformat(),
            "entity_ids": ["switch.heater"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Drain the historical backfill messages.
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["partial"] is True
    historical_events = msg["event"]["events"]
    historical_heater = [
        e for e in historical_events if e.get("entity_id") == "switch.heater"
    ]
    assert len(historical_heater) == 1
    assert historical_heater[0]["context_user_id"] == user_id

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["events"] == []

    # Stream is now live. Fire a NEW switch.heater state change reusing
    # child_context — its parent_id still points at the historical parent.
    # The live consumer must resolve the user_id via the persistent LRU
    # populated during the historical pre-pass.
    hass.states.async_set(
        "switch.heater",
        STATE_OFF,
        {EntityStateAttribute.FRIENDLY_NAME: "Heater"},
        context=child_context,
    )
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    live_heater = [
        e for e in msg["event"]["events"] if e.get("entity_id") == "switch.heater"
    ]
    assert len(live_heater) == 1
    assert live_heater[0]["state"] == "off"
    assert live_heater[0]["context_user_id"] == user_id


@pytest.mark.usefixtures("recorder_mock")
async def test_logbook_get_events_user_id_from_parent_context(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test user attribution from parent context in unfiltered historical logbook.

    Uses logbook/get_events without entity_ids, which triggers the
    unfiltered SQL query path.
    """
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    setup_thermostat_context_test_entities(hass)
    await hass.async_block_till_done()

    now = dt_util.utcnow()

    parent_context, _ = simulate_thermostat_context_chain(hass)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)

    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
        }
    )
    response = await websocket_client.receive_json()
    assert response["success"]

    assert_thermostat_context_chain_events(response["result"], parent_context)


@pytest.mark.usefixtures("recorder_mock")
async def test_logbook_get_events_user_id_from_parent_context_filtered(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test user attribution from parent context with entity filter.

    Uses logbook/get_events with entity_ids, which triggers the filtered
    SQL query path. The query must also fetch parent context rows so that
    user_id can be inherited from the parent context.
    """
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    setup_thermostat_context_test_entities(hass)
    await hass.async_block_till_done()

    now = dt_util.utcnow()

    parent_context, _ = simulate_thermostat_context_chain(hass)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)

    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 1,
            "type": "logbook/get_events",
            "start_time": now.isoformat(),
            "entity_ids": ["climate.living_room", "switch.heater"],
        }
    )
    response = await websocket_client.receive_json()
    assert response["success"]

    assert_thermostat_context_chain_events(response["result"], parent_context)


@pytest.mark.usefixtures("recorder_mock")
async def test_logbook_stream_live_parent_service_call_only(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test user attribution when parent context only appears on a service call.

    In the thermostat pattern, the parent context also appears on a state
    change for climate.living_room. This test covers the case where the
    parent context ONLY fires a call_service event (no state change with
    the parent context for any subscribed entity). The live consumer must
    still resolve the child's user_id from the parent's call_service event.

    This fails if EVENT_CALL_SERVICE is not subscribed to in the live stream.
    """
    await asyncio.gather(
        *[
            async_setup_component(hass, domain, {})
            for domain in ("homeassistant", "logbook")
        ]
    )
    await hass.async_block_till_done()

    hass.states.async_set("switch.heater", STATE_OFF)
    await hass.async_block_till_done()

    await async_wait_recording_done(hass)
    now = dt_util.utcnow()
    websocket_client = await hass_ws_client()
    end_time = now + timedelta(hours=3)
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logbook/event_stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["switch.heater"],
        }
    )

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    # Drain historical backfill
    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["partial"] is True

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["event"]["events"] == []

    # Stream is now live. Fire a parent service call (no state change with
    # the parent context) followed by a child state change.
    user_id = "b400facee45711eaa9308bfd3d19e474"
    parent_context = core.Context(
        id="01GTDGKBCH00GW0X476W5TVAAA",
        user_id=user_id,
    )
    child_context = core.Context(
        id="01GTDGKBCH00GW0X476W5TVDDD",
        parent_id=parent_context.id,
    )

    # Only the service call carries the parent context — no state change
    # with parent_context for any subscribed entity.
    hass.bus.async_fire(
        EVENT_CALL_SERVICE,
        {
            "domain": "homeassistant",
            "service": "turn_on",
            "service_data": {TargetKey.ENTITY_ID: "switch.heater"},
        },
        context=parent_context,
    )

    # Child state change with no user_id on its context
    hass.states.async_set(
        "switch.heater",
        STATE_ON,
        {EntityStateAttribute.FRIENDLY_NAME: "Heater"},
        context=child_context,
    )
    await hass.async_block_till_done()

    msg = await asyncio.wait_for(websocket_client.receive_json(), 2)
    assert msg["id"] == 7
    assert msg["type"] == "event"

    heater_entries = [
        e for e in msg["event"]["events"] if e.get("entity_id") == "switch.heater"
    ]
    assert len(heater_entries) == 1
    assert heater_entries[0]["state"] == "on"
    assert heater_entries[0]["context_user_id"] == user_id


async def test_get_action_calls(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Test logbook get_action_calls describes what made each call."""
    now = dt_util.utcnow()
    assert await async_setup_component(hass, "logbook", {})
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "caller",
                "alias": "Caller",
                "triggers": {"trigger": "event", "event_type": "test_event"},
                "actions": {"action": "test.inner", "data": {"from": "automation"}},
            }
        },
    )
    async_mock_service(hass, "test", "inner")

    async def _async_outer(call: ServiceCall) -> None:
        await hass.services.async_call(
            "test", "inner", {"from": "outer"}, blocking=True, context=call.context
        )

    hass.services.async_register("test", "outer", _async_outer)
    await async_recorder_block_till_done(hass)

    user_context = core.Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        "test",
        "outer",
        {ATTR_ENTITY_ID: "light.kitchen"},
        blocking=True,
        context=user_context,
    )
    # The automation runs in a child context of the event, without a user
    hass.bus.async_fire("test_event", context=core.Context(user_id=hass_admin_user.id))
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {"type": "logbook/get_action_calls", "start_time": now.isoformat()}
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == [
        {
            "when": ANY,
            "domain": "test",
            "service": "outer",
            "service_data": {ATTR_ENTITY_ID: "light.kitchen"},
            "context_id": user_context.id,
            "context_user_id": hass_admin_user.id,
        },
        {
            "when": ANY,
            "domain": "test",
            "service": "inner",
            "service_data": {"from": "outer"},
            "context_id": user_context.id,
            "context_user_id": hass_admin_user.id,
            "context_event_type": EVENT_CALL_SERVICE,
            "context_domain": "test",
            "context_service": "outer",
        },
        {
            "when": ANY,
            "domain": "test",
            "service": "inner",
            "service_data": {"from": "automation"},
            "context_id": ANY,
            "context_user_id": hass_admin_user.id,
            "context_event_type": EVENT_AUTOMATION_TRIGGERED,
            "context_domain": "automation",
            "context_name": "Caller",
            "context_entity_id": "automation.caller",
            "context_message": "triggered by event 'test_event'",
            "context_source": "event 'test_event'",
        },
    ]
    assert isinstance(response["result"][0]["when"], float)

    await client.send_json_auto_id(
        {
            "type": "logbook/get_action_calls",
            "start_time": now.isoformat(),
            "end_time": now.isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == []


async def test_get_action_calls_context_older_than_start_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test an action call is described by a context that started before start_time."""
    now = dt_util.utcnow()
    assert await async_setup_component(hass, "logbook", {})
    assert await async_setup_component(hass, "script", {})
    async_mock_service(hass, "test", "inner")
    await async_recorder_block_till_done(hass)

    context = core.Context()
    with freeze_time(now - timedelta(hours=1)):
        hass.bus.async_fire(
            EVENT_SCRIPT_STARTED,
            {ATTR_NAME: "Mock script", ATTR_ENTITY_ID: "script.mock_script"},
            context=context,
        )
        await hass.async_block_till_done()
    await hass.services.async_call("test", "inner", blocking=True, context=context)
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "logbook/get_action_calls",
            "start_time": (now - timedelta(minutes=30)).isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == [
        {
            "when": ANY,
            "domain": "test",
            "service": "inner",
            "service_data": {},
            "context_id": context.id,
            "context_event_type": EVENT_SCRIPT_STARTED,
            "context_domain": "script",
            "context_name": "Mock script",
            "context_entity_id": "script.mock_script",
            "context_message": "started",
        },
    ]


async def _async_call_parent_action(hass: HomeAssistant, context: core.Context) -> None:
    """Call an action in the parent context."""
    await hass.services.async_call("test", "parent", blocking=True, context=context)


async def _async_set_parent_state(hass: HomeAssistant, context: core.Context) -> None:
    """Change a state in the parent context, like a sensor update."""
    hass.states.async_set("sensor.temperature", "18", context=context)


@pytest.mark.parametrize(
    ("async_make_parent", "parent_origin"),
    [
        pytest.param(
            _async_call_parent_action,
            {
                "context_event_type": EVENT_CALL_SERVICE,
                "context_domain": "test",
                "context_service": "parent",
            },
            id="action",
        ),
        pytest.param(
            _async_set_parent_state,
            {"context_state": "18", "context_entity_id": "sensor.temperature"},
            id="state",
        ),
    ],
)
async def test_get_action_calls_parent_context_older_than_start_time(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    async_make_parent: Callable[[HomeAssistant, core.Context], Awaitable[None]],
    parent_origin: dict[str, str],
) -> None:
    """Test an action call is described by a parent context from before start_time."""
    now = dt_util.utcnow()
    assert await async_setup_component(hass, "logbook", {})
    async_mock_service(hass, "test", "parent")
    async_mock_service(hass, "test", "child")
    await async_recorder_block_till_done(hass)

    parent_context = core.Context(user_id=hass_admin_user.id)
    with freeze_time(now - timedelta(hours=1)):
        await async_make_parent(hass, parent_context)
        await hass.async_block_till_done()
    # A child context, like a thermostat switching its heater
    child_context = core.Context(parent_id=parent_context.id)
    await hass.services.async_call(
        "test", "child", blocking=True, context=child_context
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "logbook/get_action_calls",
            "start_time": (now - timedelta(minutes=30)).isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == [
        {
            "when": ANY,
            "domain": "test",
            "service": "child",
            "service_data": {},
            "context_id": child_context.id,
            "context_user_id": hass_admin_user.id,
            **parent_origin,
        },
    ]


async def test_get_action_calls_future_start_time(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test get_action_calls with a future start time."""
    assert await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "logbook/get_action_calls",
            "start_time": (dt_util.utcnow() + timedelta(hours=1)).isoformat(),
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == []


@pytest.mark.parametrize(
    ("time_range", "error_code"),
    [
        pytest.param({"start_time": "cats"}, "invalid_start_time", id="start_time"),
        pytest.param(
            {"start_time": "2026-01-01T00:00:00+00:00", "end_time": "cats"},
            "invalid_end_time",
            id="end_time",
        ),
    ],
)
async def test_get_action_calls_bad_time(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    time_range: dict[str, str],
    error_code: str,
) -> None:
    """Test get_action_calls with an invalid time."""
    assert await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client()
    await client.send_json_auto_id({"type": "logbook/get_action_calls", **time_range})
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == error_code


async def test_get_action_calls_requires_admin(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test get_action_calls requires an admin, as action data can hold secrets."""
    assert await async_setup_component(hass, "logbook", {})
    await async_recorder_block_till_done(hass)

    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id(
        {"type": "logbook/get_action_calls", "start_time": dt_util.utcnow().isoformat()}
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "unauthorized"
