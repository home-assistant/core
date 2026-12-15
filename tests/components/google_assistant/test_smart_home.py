"""Test Google Smart Home."""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntityPlatform,
    async_capture_events,
)
from pytest_unordered import unordered

from homeassistant.components.camera import CameraEntityFeature
from homeassistant.components.climate import ClimateEntityCapabilityAttribute, HVACMode

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.demo.binary_sensor import DemoBinarySensor

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.demo.cover import DemoCover

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.demo.light import LIGHT_EFFECT_LIST, DemoLight

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.demo.media_player import AbstractDemoPlayer

# pylint: disable-next=home-assistant-component-root-import
from homeassistant.components.demo.switch import DemoSwitch
from homeassistant.components.google_assistant import const, smart_home as sh, trait
from homeassistant.components.google_assistant.const import (
    EVENT_COMMAND_RECEIVED,
    EVENT_QUERY_RECEIVED,
    EVENT_SYNC_RECEIVED,
)
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    Platform,
    UnitOfTemperature,
    __version__,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_platform,
    entity_registry as er,
)
from homeassistant.helpers.entity import EntityPlatformState
from homeassistant.setup import async_setup_component

from . import BASIC_CONFIG, MockConfig

REQ_ID = "ff36a3cc-ec34-11e6-b1a0-64510650abcf"


@pytest.fixture
async def light_only() -> None:
    """Enable only the light platform."""
    with patch(
        "homeassistant.components.demo.COMPONENTS_WITH_CONFIG_ENTRY_DEMO_PLATFORM",
        [Platform.LIGHT],
    ):
        yield


@pytest.fixture
def registries(
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> SimpleNamespace:
    """Registry mock setup."""
    ret = SimpleNamespace()
    ret.entity = entity_registry
    ret.device = device_registry
    ret.area = area_registry
    return ret


async def test_async_handle_message(hass: HomeAssistant) -> None:
    """Test the async handle message method."""
    config = MockConfig(
        should_expose=lambda entity_id: entity_id != "light.not_expose",
        entity_config={
            "light.demo_light": {
                const.CONF_ROOM_HINT: "Living Room",
                const.CONF_ALIASES: ["Hello", "World"],
            }
        },
    )

    result = await sh.async_handle_message(
        hass,
        config,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {"intent": "action.devices.SYNC"},
                {"intent": "action.devices.SYNC"},
            ],
        },
        const.SOURCE_CLOUD,
    )
    assert result == {
        "requestId": REQ_ID,
        "payload": {"errorCode": const.ERR_PROTOCOL_ERROR},
    }

    await hass.async_block_till_done()

    result = await sh.async_handle_message(
        hass,
        config,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {"intent": "action.devices.DOES_NOT_EXIST"},
            ],
        },
        const.SOURCE_CLOUD,
    )
    assert result == {
        "requestId": REQ_ID,
        "payload": {"errorCode": const.ERR_PROTOCOL_ERROR},
    }

    await hass.async_block_till_done()


async def test_sync_message(hass: HomeAssistant, registries) -> None:
    """Test a sync message."""
    entity = registries.entity.async_get_or_create(
        "light",
        "test",
        "unique-demo-light",
        original_name="Demo Light",
        suggested_object_id="demo_light",
    )
    registries.entity.async_update_entity(
        entity.entity_id,
        aliases=[er.COMPUTED_NAME, "Stay", "Healthy"],
    )

    light = DemoLight(
        "unique-demo-light",
        "Demo Light",
        state=False,
        hs_color=(180, 75),
        effect_list=LIGHT_EFFECT_LIST,
        effect=LIGHT_EFFECT_LIST[0],
    )
    light.hass = hass
    light.platform = MockEntityPlatform(hass)
    light.entity_id = "light.demo_light"
    light._attr_device_info = None
    light._attr_name = "Demo Light"
    light._platform_state = EntityPlatformState.ADDED
    light.async_write_ha_state()

    # This should not show up in the sync request
    hass.states.async_set("sensor.no_match", "something")

    # Excluded via config
    hass.states.async_set("light.not_expose", "on")

    config = MockConfig(
        should_expose=lambda entity_id: entity_id != "light.not_expose",
        entity_config={
            "light.demo_light": {
                const.CONF_ROOM_HINT: "Living Room",
                const.CONF_ALIASES: ["Hello", "World"],
            }
        },
    )

    events = async_capture_events(hass, EVENT_SYNC_RECEIVED)

    result = await sh.async_handle_message(
        hass,
        config,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "id": "light.demo_light",
                    "name": {
                        "name": "Demo Light",
                        "nicknames": unordered(
                            [
                                "Demo Light",
                                "Hello",
                                "World",
                                "Stay",
                                "Healthy",
                            ]
                        ),
                    },
                    "traits": [
                        trait.TRAIT_BRIGHTNESS,
                        trait.TRAIT_ON_OFF,
                        trait.TRAIT_COLOR_SETTING,
                        trait.TRAIT_MODES,
                    ],
                    "type": const.TYPE_LIGHT,
                    "willReportState": False,
                    "attributes": {
                        "availableModes": [
                            {
                                "name": "effect",
                                "name_values": [
                                    {"lang": "en", "name_synonym": ["effect"]}
                                ],
                                "ordered": False,
                                "settings": [
                                    {
                                        "setting_name": "rainbow",
                                        "setting_values": [
                                            {
                                                "lang": "en",
                                                "setting_synonym": ["rainbow"],
                                            }
                                        ],
                                    },
                                    {
                                        "setting_name": "off",
                                        "setting_values": [
                                            {
                                                "lang": "en",
                                                "setting_synonym": ["off"],
                                            }
                                        ],
                                    },
                                ],
                            }
                        ],
                        "colorModel": "hsv",
                        "colorTemperatureRange": {
                            "temperatureMinK": 2000,
                            "temperatureMaxK": 6535,
                        },
                    },
                    "roomHint": "Living Room",
                }
            ],
        },
    }
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].event_type == EVENT_SYNC_RECEIVED
    assert events[0].data == {"request_id": REQ_ID, "source": "cloud"}


@pytest.mark.parametrize(
    ("area_on_device", "expected_name"),
    [
        pytest.param(True, "Test Device Demo Light", id="area_on_device"),
        # The entity has an area of its own, so its name skips the device
        pytest.param(False, "Demo Light", id="area_on_entity"),
    ],
)
async def test_sync_in_area(
    area_on_device: bool,
    expected_name: str,
    hass: HomeAssistant,
    registries: SimpleNamespace,
) -> None:
    """Test a sync message where room hint comes from area."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    area = registries.area.async_create("Living Room")

    device = registries.device.async_get_or_create(
        config_entry_id=entry.entry_id,
        manufacturer="Someone",
        model="Some model",
        sw_version="Some Version",
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
        name="Test Device",
    )
    registries.device.async_update_device(
        device.id, area_id=area.id if area_on_device else None
    )

    entity = registries.entity.async_get_or_create(
        "light",
        "test",
        "1235",
        original_name="Demo Light",
        suggested_object_id="demo_light",
        device_id=device.id,
    )
    entity = registries.entity.async_update_entity(
        entity.entity_id, area_id=area.id if not area_on_device else None
    )

    light = DemoLight(
        None,
        "Demo Light",
        state=False,
        hs_color=(180, 75),
        effect_list=LIGHT_EFFECT_LIST,
        effect=LIGHT_EFFECT_LIST[0],
    )
    light.hass = hass
    light.platform = MockEntityPlatform(hass)
    light.entity_id = entity.entity_id
    light._attr_device_info = None
    light._attr_name = "Demo Light"
    light._platform_state = EntityPlatformState.ADDED
    light.async_write_ha_state()

    config = MockConfig(should_expose=lambda _: True, entity_config={})

    events = async_capture_events(hass, EVENT_SYNC_RECEIVED)

    result = await sh.async_handle_message(
        hass,
        config,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "id": "light.demo_light",
                    "name": {"name": expected_name},
                    "traits": [
                        trait.TRAIT_BRIGHTNESS,
                        trait.TRAIT_ON_OFF,
                        trait.TRAIT_COLOR_SETTING,
                        trait.TRAIT_MODES,
                    ],
                    "type": const.TYPE_LIGHT,
                    "willReportState": False,
                    "attributes": {
                        "availableModes": [
                            {
                                "name": "effect",
                                "name_values": [
                                    {"lang": "en", "name_synonym": ["effect"]}
                                ],
                                "ordered": False,
                                "settings": [
                                    {
                                        "setting_name": "rainbow",
                                        "setting_values": [
                                            {
                                                "lang": "en",
                                                "setting_synonym": ["rainbow"],
                                            }
                                        ],
                                    },
                                    {
                                        "setting_name": "off",
                                        "setting_values": [
                                            {"lang": "en", "setting_synonym": ["off"]}
                                        ],
                                    },
                                ],
                            }
                        ],
                        "colorModel": "hsv",
                        "colorTemperatureRange": {
                            "temperatureMinK": 2000,
                            "temperatureMaxK": 6535,
                        },
                    },
                    "deviceInfo": {
                        "manufacturer": "Someone",
                        "model": "Some model",
                        "swVersion": "Some Version",
                    },
                    "roomHint": "Living Room",
                }
            ],
        },
    }
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].event_type == EVENT_SYNC_RECEIVED
    assert events[0].data == {"request_id": REQ_ID, "source": "cloud"}


async def test_query_message(hass: HomeAssistant) -> None:
    """Test a sync message."""
    light = DemoLight(
        None,
        "Demo Light",
        state=False,
        hs_color=(180, 75),
        effect_list=LIGHT_EFFECT_LIST,
        effect=LIGHT_EFFECT_LIST[0],
    )
    light.hass = hass
    light.platform = MockEntityPlatform(hass)
    light.entity_id = "light.demo_light"
    light._attr_device_info = None
    light._attr_name = "Demo Light"
    light._platform_state = EntityPlatformState.ADDED
    light.async_write_ha_state()

    light2 = DemoLight(
        None, "Another Light", state=True, hs_color=(180, 75), ct=2500, brightness=78
    )
    light2.hass = hass
    light2.platform = MockEntityPlatform(hass)
    light2.entity_id = "light.another_light"
    light2._attr_device_info = None
    light2._attr_name = "Another Light"
    light2._platform_state = EntityPlatformState.ADDED
    light2.async_write_ha_state()

    light3 = DemoLight(None, "Color temp Light", state=True, ct=2500, brightness=200)
    light3.hass = hass
    light3.platform = MockEntityPlatform(hass)
    light3.entity_id = "light.color_temp_light"
    light3._attr_device_info = None
    light3._attr_name = "Color temp Light"
    light3._platform_state = EntityPlatformState.ADDED
    light3.async_write_ha_state()

    events = async_capture_events(hass, EVENT_QUERY_RECEIVED)

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.QUERY",
                    "payload": {
                        "devices": [
                            {"id": "light.demo_light"},
                            {"id": "light.another_light"},
                            {"id": "light.color_temp_light"},
                            {"id": "light.non_existing"},
                        ]
                    },
                }
            ],
        },
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "devices": {
                "light.non_existing": {"online": False},
                "light.demo_light": {"on": False, "online": True},
                "light.another_light": {
                    "on": True,
                    "online": True,
                    "brightness": 31,
                    "color": {
                        "spectrumHsv": {
                            "hue": 180,
                            "saturation": 0.75,
                            "value": 0.3058823529411765,
                        },
                    },
                },
                "light.color_temp_light": {
                    "on": True,
                    "online": True,
                    "brightness": 78,
                    "color": {"temperatureK": 2500},
                },
            }
        },
    }

    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].event_type == EVENT_QUERY_RECEIVED
    assert events[0].data == {
        "request_id": REQ_ID,
        "entity_id": [
            "light.demo_light",
            "light.another_light",
            "light.color_temp_light",
            "light.non_existing",
        ],
        "source": "cloud",
    }


@pytest.mark.parametrize(
    ("report_state", "on", "brightness", "value"),
    [(False, True, 20, 0.2), (True, ANY, ANY, ANY)],
)
async def test_execute(
    hass: HomeAssistant, light_only, report_state, on, brightness, value
) -> None:
    """Test an execute command."""
    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "light", {"light": {"platform": "demo"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": "light.ceiling_lights"}, blocking=True
    )
    await hass.async_block_till_done()

    events = async_capture_events(hass, EVENT_COMMAND_RECEIVED)
    service_events = async_capture_events(hass, EVENT_CALL_SERVICE)

    result = await sh.async_handle_message(
        hass,
        MockConfig(should_report_state=report_state),
        None,
        None,
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.EXECUTE",
                    "payload": {
                        "commands": [
                            {
                                "devices": [
                                    {"id": "light.non_existing"},
                                    {"id": "light.ceiling_lights"},
                                    {"id": "light.kitchen_lights"},
                                ],
                                "execution": [
                                    {
                                        "command": "action.devices.commands.OnOff",
                                        "params": {"on": True},
                                    },
                                    {
                                        "command": "action.devices.commands"
                                        ".BrightnessAbsolute",
                                        "params": {"brightness": 20},
                                    },
                                ],
                            }
                        ]
                    },
                }
            ],
        },
        const.SOURCE_CLOUD,
    )
    await hass.async_block_till_done()

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "commands": [
                {
                    "ids": ["light.non_existing"],
                    "status": "ERROR",
                    "errorCode": "deviceOffline",
                },
                {
                    "ids": ["light.ceiling_lights"],
                    "status": "SUCCESS",
                    "states": {
                        "on": on,
                        "online": True,
                        "brightness": brightness,
                        "color": {"temperatureK": 2631},
                    },
                },
                {
                    "ids": ["light.kitchen_lights"],
                    "status": "SUCCESS",
                    "states": {
                        "on": True,
                        "online": True,
                        "brightness": brightness,
                        "color": {
                            "spectrumHsv": {
                                "hue": 345,
                                "saturation": 0.75,
                                "value": value,
                            },
                        },
                    },
                },
            ]
        },
    }

    assert len(events) == 1
    assert events[0].event_type == EVENT_COMMAND_RECEIVED
    assert events[0].data == {
        "request_id": REQ_ID,
        "entity_id": [
            "light.non_existing",
            "light.ceiling_lights",
            "light.kitchen_lights",
        ],
        "execution": [
            {
                "command": "action.devices.commands.OnOff",
                "params": {"on": True},
            },
            {
                "command": "action.devices.commands.BrightnessAbsolute",
                "params": {"brightness": 20},
            },
        ],
        "source": "cloud",
    }

    service_events = sorted(
        service_events, key=lambda ev: ev.data["service_data"]["entity_id"]
    )
    assert len(service_events) == 4
    assert service_events[0].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"entity_id": "light.ceiling_lights"},
    }
    assert service_events[1].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"brightness_pct": 20, "entity_id": "light.ceiling_lights"},
    }
    assert service_events[0].context == events[0].context
    assert service_events[1].context == events[0].context
    assert service_events[2].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"entity_id": "light.kitchen_lights"},
    }
    assert service_events[3].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"brightness_pct": 20, "entity_id": "light.kitchen_lights"},
    }
    assert service_events[2].context == events[0].context
    assert service_events[3].context == events[0].context


@pytest.mark.parametrize(
    ("report_state", "on", "brightness", "value"), [(False, False, ANY, ANY)]
)
async def test_execute_times_out(
    hass: HomeAssistant, light_only, report_state, on, brightness, value
) -> None:
    """Test an execute command which times out."""
    orig_execute_limit = sh.EXECUTE_LIMIT
    sh.EXECUTE_LIMIT = 0.02  # Decrease timeout to 20ms
    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "light", {"light": {"platform": "demo"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": "light.ceiling_lights"}, blocking=True
    )
    await hass.async_block_till_done()

    events = async_capture_events(hass, EVENT_COMMAND_RECEIVED)
    service_events = async_capture_events(hass, EVENT_CALL_SERVICE)

    platforms = entity_platform.async_get_platforms(hass, "demo")
    assert platforms[0].domain == "light"
    assert platforms[0].entities["light.ceiling_lights"]

    turn_on_wait = asyncio.Event()

    async def slow_turn_on(*args, **kwargs):
        # Make DemoLigt.async_turn_on hang waiting for the turn_on_wait event
        await turn_on_wait.wait()

    with patch.object(DemoLight, "async_turn_on", wraps=slow_turn_on):
        result = await sh.async_handle_message(
            hass,
            MockConfig(should_report_state=report_state),
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [
                                        {"id": "light.non_existing"},
                                        {"id": "light.ceiling_lights"},
                                        {"id": "light.kitchen_lights"},
                                    ],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.OnOff",
                                            "params": {"on": True},
                                        },
                                        {
                                            "command": "action.devices.commands"
                                            ".BrightnessAbsolute",
                                            "params": {"brightness": 20},
                                        },
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

        turn_on_wait.set()
        await hass.async_block_till_done()
        await hass.async_block_till_done()

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "commands": [
                {
                    "ids": ["light.non_existing"],
                    "status": "ERROR",
                    "errorCode": "deviceOffline",
                },
                {
                    "ids": ["light.ceiling_lights"],
                    "status": "SUCCESS",
                    "states": {
                        "on": on,
                        "online": True,
                    },
                },
                {
                    "ids": ["light.kitchen_lights"],
                    "status": "SUCCESS",
                    "states": {
                        "on": True,
                        "online": True,
                        "brightness": brightness,
                        "color": {
                            "spectrumHsv": {
                                "hue": 345,
                                "saturation": 0.75,
                                "value": value,
                            },
                        },
                    },
                },
            ]
        },
    }

    assert len(events) == 1
    assert events[0].event_type == EVENT_COMMAND_RECEIVED
    assert events[0].data == {
        "request_id": REQ_ID,
        "entity_id": [
            "light.non_existing",
            "light.ceiling_lights",
            "light.kitchen_lights",
        ],
        "execution": [
            {
                "command": "action.devices.commands.OnOff",
                "params": {"on": True},
            },
            {
                "command": "action.devices.commands.BrightnessAbsolute",
                "params": {"brightness": 20},
            },
        ],
        "source": "cloud",
    }

    service_events = sorted(
        service_events, key=lambda ev: ev.data["service_data"]["entity_id"]
    )
    assert len(service_events) == 4
    assert service_events[0].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"entity_id": "light.ceiling_lights"},
    }
    assert service_events[1].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"brightness_pct": 20, "entity_id": "light.ceiling_lights"},
    }
    assert service_events[0].context == events[0].context
    assert service_events[1].context == events[0].context
    assert service_events[2].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"entity_id": "light.kitchen_lights"},
    }
    assert service_events[3].data == {
        "domain": "light",
        "service": "turn_on",
        "service_data": {"brightness_pct": 20, "entity_id": "light.kitchen_lights"},
    }
    assert service_events[2].context == events[0].context
    assert service_events[3].context == events[0].context

    sh.EXECUTE_LIMIT = orig_execute_limit


@pytest.fixture
async def ceiling_light_off(hass: HomeAssistant, light_only: None) -> None:
    """Set up the demo lights with the ceiling light off."""
    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "light", {"light": {"platform": "demo"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light", "turn_off", {"entity_id": "light.ceiling_lights"}, blocking=True
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("ceiling_light_off")
@pytest.mark.parametrize("should_report_state", [False, True])
async def test_execute_waits_for_state_report(
    hass: HomeAssistant, should_report_state: bool
) -> None:
    """EXECUTE returns the state reported after the command was executed."""
    orig_turn_on = DemoLight.async_turn_on

    async def delayed_turn_on(self, **kwargs) -> None:
        """Report the new state after the service call has already returned."""

        async def _report() -> None:
            await asyncio.sleep(0.1)
            await orig_turn_on(self, **kwargs)

        hass.async_create_task(_report())

    with patch.object(DemoLight, "async_turn_on", delayed_turn_on):
        result = await sh.async_handle_message(
            hass,
            MockConfig(should_report_state=should_report_state),
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": "light.ceiling_lights"}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.OnOff",
                                            "params": {"on": True},
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

    assert result["payload"]["commands"][0]["status"] == "SUCCESS"
    assert result["payload"]["commands"][0]["states"]["on"] is True


@pytest.mark.usefixtures("ceiling_light_off")
@pytest.mark.parametrize("should_report_state", [False, True])
async def test_execute_survives_silent_device(
    hass: HomeAssistant, should_report_state: bool
) -> None:
    """EXECUTE does not hang when the device never reports its new state."""
    with (
        patch.object(DemoLight, "async_turn_on", AsyncMock()),
        patch.object(sh, "EXECUTE_STATE_TIMEOUT", 0.05),
    ):
        result = await sh.async_handle_message(
            hass,
            MockConfig(should_report_state=should_report_state),
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": "light.ceiling_lights"}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.OnOff",
                                            "params": {"on": True},
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

    assert result["payload"]["commands"][0]["status"] == "SUCCESS"
    assert result["payload"]["commands"][0]["states"]["on"] is False


@pytest.mark.usefixtures("ceiling_light_off")
@pytest.mark.parametrize(
    ("execution", "reported_attributes", "state_path", "expected_state"),
    [
        pytest.param(
            {
                "command": "action.devices.commands.ColorAbsolute",
                "params": {"color": {"temperature": 2700}},
            },
            {
                "color_mode": "color_temp",
                "color_temp_kelvin": 2702,
                "brightness": 255,
                "supported_color_modes": ["color_temp"],
            },
            ("color", "temperatureK"),
            2702,
            id="color_temperature_mired_rounding",
        ),
        pytest.param(
            {
                "command": "action.devices.commands.BrightnessAbsolute",
                "params": {"brightness": 50},
            },
            {
                "color_mode": "brightness",
                "brightness": 129,
                "supported_color_modes": ["brightness"],
            },
            ("brightness",),
            51,
            id="brightness_zwave_rounding",
        ),
    ],
)
async def test_execute_accepts_device_rounding(
    hass: HomeAssistant,
    execution: dict[str, Any],
    reported_attributes: dict[str, Any],
    state_path: tuple[str, ...],
    expected_state: Any,
) -> None:
    """EXECUTE accepts a device that reports a rounded value."""

    async def reported_turn_on(self, **kwargs) -> None:
        """Report the rounded value after the service call has returned."""

        async def _report() -> None:
            await asyncio.sleep(0.05)
            hass.states.async_set("light.ceiling_lights", "on", reported_attributes)

        hass.async_create_task(_report())

    started = asyncio.get_running_loop().time()
    with (
        patch.object(DemoLight, "async_turn_on", reported_turn_on),
        patch.object(sh, "EXECUTE_STATE_TIMEOUT", 5),
    ):
        result = await sh.async_handle_message(
            hass,
            MockConfig(should_report_state=False),
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": "light.ceiling_lights"}],
                                    "execution": [execution],
                                }
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

    states: Any = result["payload"]["commands"][0]["states"]
    for key in state_path:
        states = states[key]
    assert states == expected_state
    assert asyncio.get_running_loop().time() - started < 1


@pytest.mark.usefixtures("ceiling_light_off")
async def test_execute_keeps_error_when_confirmation_hits_deadline(
    hass: HomeAssistant,
) -> None:
    """A command error is reported when another entity's confirmation waits."""
    hass.states.async_set(
        "climate.bla",
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: 15,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 30,
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()

    with (
        patch.object(DemoLight, "async_turn_on", AsyncMock()),
        patch.object(sh, "EXECUTE_LIMIT", 0.1),
    ):
        result = await sh.async_handle_message(
            hass,
            MockConfig(should_report_state=False),
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": "climate.bla"}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands."
                                            "ThermostatTemperatureSetpoint",
                                            "params": {
                                                "thermostatTemperatureSetpoint": 10
                                            },
                                        }
                                    ],
                                },
                                {
                                    "devices": [{"id": "light.ceiling_lights"}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.OnOff",
                                            "params": {"on": True},
                                        }
                                    ],
                                },
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

    commands = {command["ids"][0]: command for command in result["payload"]["commands"]}
    assert commands["climate.bla"] == {
        "ids": ["climate.bla"],
        "status": "ERROR",
        "errorCode": "valueOutOfRange",
    }
    assert commands["light.ceiling_lights"]["status"] == "SUCCESS"
    assert commands["light.ceiling_lights"]["states"]["on"] is False


@pytest.mark.parametrize(
    ("state", "execution", "expected"),
    [
        pytest.param(
            State("light.test", "off"),
            {
                "command": "action.devices.commands.OnOff",
                "params": {"on": True},
            },
            [("on_off", True)],
            id="on_off",
        ),
        pytest.param(
            State("camera.test", "idle"),
            {
                "command": "action.devices.commands.GetCameraStream",
                "params": {"StreamToChromecast": True},
            },
            None,
            id="camera_stream_changes_no_state",
        ),
        pytest.param(
            State("light.test", "off"),
            {
                "command": "action.devices.commands.BrightnessAbsolute",
                "params": {"brightness": 50},
            },
            [("brightness", 50), ("on_off", True)],
            id="brightness",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 255}),
            {
                "command": "action.devices.commands.ColorAbsolute",
                "params": {"color": {"temperature": 2700}},
            },
            [("color_temp", 2700), ("on_off", True)],
            id="color_temperature",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 255}),
            {
                "command": "action.devices.commands.ColorAbsolute",
                "params": {"color": {"spectrumRGB": 0xFF0000}},
            },
            [("color_hs", (0.0, 100.0)), ("on_off", True)],
            id="color_rgb",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 255}),
            {
                "command": "action.devices.commands.ColorAbsolute",
                "params": {
                    "color": {
                        "spectrumHSV": {"hue": 120, "saturation": 0.25, "value": 0.5}
                    }
                },
            },
            [("color_hs", (120, 25.0)), ("brightness", 50), ("on_off", True)],
            id="color_hsv",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 255}),
            {
                "command": "action.devices.commands.ColorAbsolute",
                "params": {"color": {}},
            },
            None,
            id="color_without_a_model",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 255}),
            {
                "command": "action.devices.commands.ColorAbsolute",
                "params": {
                    "color": {"spectrumHSV": {"hue": 0, "saturation": 0, "value": 0}}
                },
            },
            [("on_off", False)],
            id="hsv_zero_value_turns_off",
        ),
        pytest.param(
            State("light.test", "off"),
            {
                "command": "action.devices.commands.BrightnessAbsolute",
                "params": {"brightness": 0},
            },
            [("on_off", False)],
            id="brightness_zero_turns_off",
        ),
        pytest.param(
            State("lock.test", "unlocked"),
            {
                "command": "action.devices.commands.LockUnlock",
                "params": {"lock": True},
            },
            [("locked", True)],
            id="lock_unlock",
        ),
        pytest.param(
            State("cover.test", "closed"),
            {
                "command": "action.devices.commands.OpenClose",
                "params": {"openPercent": 100},
            },
            [("position", 100)],
            id="open_close",
        ),
        pytest.param(
            State("climate.test", "off"),
            {
                "command": "action.devices.commands.ThermostatSetMode",
                "params": {"thermostatMode": "heatcool"},
            },
            [("hvac_mode", "heat_cool")],
            id="thermostat_heatcool",
        ),
        pytest.param(
            State("climate.test", "off"),
            {
                "command": "action.devices.commands.ThermostatSetMode",
                "params": {"thermostatMode": "eco"},
            },
            [("preset", "eco")],
            id="thermostat_eco_preset",
        ),
        pytest.param(
            State("climate.test", "off"),
            {
                "command": "action.devices.commands.ThermostatSetMode",
                "params": {"thermostatMode": "on"},
            },
            [("on_off", True)],
            id="thermostat_on",
        ),
        pytest.param(
            State("climate.test", "heat"),
            {
                "command": "action.devices.commands.ThermostatSetMode",
                "params": {"thermostatMode": "off"},
            },
            [("on_off", False)],
            id="thermostat_off",
        ),
        pytest.param(
            State("climate.test", "heat"),
            {
                "command": "action.devices.commands.ThermostatSetMode",
                "params": {"thermostatMode": "not-a-mode"},
            },
            None,
            id="thermostat_unknown_mode_is_unmapped",
        ),
        pytest.param(
            State("climate.test", "heat"),
            {
                "command": "action.devices.commands.ThermostatTemperatureSetpoint",
                "params": {"thermostatTemperatureSetpoint": 21.5},
            },
            [("setpoint", 21.5)],
            id="thermostat_setpoint",
        ),
        pytest.param(
            State("climate.test", "off", {"fan_mode": "low"}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {"fanSpeed": "high"},
            },
            [("fan_mode", "high")],
            id="climate_fan_mode",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {"fanSpeedPercent": 66},
            },
            [("fan_percentage", 66), ("on_off", True)],
            id="fan_percentage",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {"fanSpeedPercent": 0},
            },
            [("on_off", False)],
            id="fan_percentage_zero_turns_off",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33, "percentage_step": 33.33}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {"fanSpeed": "2/3"},
            },
            [("fan_percentage", 66), ("on_off", True)],
            id="ordered_fan_speed",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {"fanSpeed": "2/3"},
            },
            None,
            id="ordered_fan_speed_is_unmapped",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33, "percentage_step": 33.33}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {"fanSpeed": "4/3"},
            },
            None,
            id="unknown_ordered_fan_speed_is_unmapped",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33}),
            {
                "command": "action.devices.commands.SetFanSpeed",
                "params": {},
            },
            None,
            id="fan_speed_without_a_value_is_unmapped",
        ),
    ],
)
def test_expected_state(
    state: State, execution: dict[str, Any], expected: list[tuple[str, Any]] | None
) -> None:
    """Test the state attributes a command is expected to produce."""
    assert sh._expected_state(execution, state) == expected


@pytest.mark.parametrize(
    ("state", "expected", "strict", "tolerant"),
    [
        pytest.param(
            State("light.test", "on"), ("on_off", True), True, True, id="on_off_matches"
        ),
        pytest.param(
            State("light.test", "off"),
            ("on_off", True),
            False,
            False,
            id="on_off_differs",
        ),
        pytest.param(
            State("climate.test", "heat"),
            ("on_off", True),
            True,
            True,
            id="on_off_reports_a_powered_state",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 128}),
            ("brightness", 50),
            True,
            True,
            id="brightness_matches",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 128}),
            ("brightness", 80),
            False,
            False,
            id="brightness_differs",
        ),
        pytest.param(
            State("light.test", "on", {"color_temp_kelvin": 2700}),
            ("color_temp", 2700),
            True,
            True,
            id="color_temp_matches",
        ),
        pytest.param(
            State("light.test", "on", {"color_temp_kelvin": 2700}),
            ("color_temp", 3000),
            False,
            False,
            id="color_temp_differs",
        ),
        pytest.param(
            State("light.test", "on", {"color_temp_kelvin": 2702}),
            ("color_temp", 2700),
            True,
            True,
            id="color_temp_mired_rounding",
        ),
        pytest.param(
            State("light.test", "on", {"color_temp_kelvin": 6535}),
            ("color_temp", 6500),
            True,
            True,
            id="color_temp_mired_rounding_at_the_top",
        ),
        pytest.param(
            State("light.test", "on", {"color_temp_kelvin": 0}),
            ("color_temp", 2700),
            False,
            False,
            id="color_temp_zero",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 129}),
            ("brightness", 50),
            False,
            True,
            id="brightness_zwave_rounding",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 135}),
            ("brightness", 50),
            False,
            False,
            id="brightness_off_by_two",
        ),
        pytest.param(
            State("light.test", "on", {"color_mode": "hs", "hs_color": (30, 80)}),
            ("color_hs", (32, 82)),
            True,
            True,
            id="hs_matches",
        ),
        pytest.param(
            State("light.test", "on", {"color_mode": "hs"}),
            ("color_hs", (30, 80)),
            False,
            False,
            id="hs_without_a_color",
        ),
        pytest.param(
            State(
                "light.test",
                "on",
                {"color_mode": "color_temp", "hs_color": (30, 80)},
            ),
            ("color_hs", (30, 80)),
            False,
            False,
            id="hs_is_ignored_in_color_temp_mode",
        ),
        pytest.param(
            State("lock.test", "locked"),
            ("locked", True),
            True,
            True,
            id="locked_matches",
        ),
        pytest.param(
            State("lock.test", "unlocked"),
            ("locked", True),
            False,
            False,
            id="locked_differs",
        ),
        pytest.param(
            State("cover.test", "open", {"current_position": 60}),
            ("position", 60),
            True,
            True,
            id="position_matches",
        ),
        pytest.param(
            State("cover.test", "open", {"current_position": 60}),
            ("position", 70),
            False,
            False,
            id="position_differs",
        ),
        pytest.param(
            State("cover.test", "closing"),
            ("position", 0),
            False,
            False,
            id="still_closing",
        ),
        pytest.param(
            State("cover.test", "closed"), ("position", 0), True, True, id="closed"
        ),
        pytest.param(
            State("cover.test", "opening"), ("position", 100), True, True, id="opening"
        ),
        pytest.param(
            State("cover.test", "open"),
            ("position", 40),
            False,
            False,
            id="no_position",
        ),
        pytest.param(
            State("climate.test", "heat_cool"),
            ("hvac_mode", "heat_cool"),
            True,
            True,
            id="hvac_mode_matches",
        ),
        pytest.param(
            State("climate.test", "heat", {"preset_mode": "away"}),
            ("preset", "eco"),
            False,
            False,
            id="preset_differs",
        ),
        pytest.param(
            State("climate.test", "heat"),
            ("setpoint", 21.5),
            False,
            False,
            id="setpoint_without_a_target",
        ),
        pytest.param(
            State("climate.test", "heat", {"temperature": 21.5}),
            ("setpoint", 21.5),
            True,
            True,
            id="setpoint_matches",
        ),
        pytest.param(
            State("climate.test", "heat", {"temperature": 20.0}),
            ("setpoint", 21.5),
            False,
            False,
            id="setpoint_differs",
        ),
        pytest.param(
            State(
                "climate.test",
                "heat",
                {"temperature": 71, "temperature_unit": "°F"},
            ),
            ("setpoint", 21.5),
            True,
            True,
            id="setpoint_in_fahrenheit",
        ),
        pytest.param(
            State("climate.test", "heat", {"fan_mode": "high"}),
            ("fan_mode", "high"),
            True,
            True,
            id="fan_mode_matches",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 66}),
            ("fan_percentage", 66),
            True,
            True,
            id="fan_percentage_matches",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 33}),
            ("fan_percentage", 66),
            False,
            False,
            id="fan_percentage_differs",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": 70, "percentage_step": 10}),
            ("fan_percentage", 66),
            False,
            True,
            id="fan_percentage_snaps_to_step",
        ),
        pytest.param(
            State("fan.test", "on", {"percentage": None}),
            ("fan_percentage", 66),
            False,
            False,
            id="fan_percentage_without_a_speed",
        ),
        pytest.param(
            State("light.test", "on"),
            ("not-a-dimension", 1),
            False,
            False,
            id="unknown_kind",
        ),
    ],
)
def test_state_matches(
    state: State,
    expected: tuple[str, Any],
    strict: bool,
    tolerant: bool,
) -> None:
    """Test whether a state reflects an expected attribute value."""
    assert sh._state_matches(state, expected, tolerant=False) is strict
    assert sh._state_matches(state, expected, tolerant=True) is tolerant


async def test_confirm_state_skips_used_up_deadline(
    hass: HomeAssistant,
) -> None:
    """Test the confirmation does not wait when the EXECUTE budget is used up."""
    hass.states.async_set("light.test", "off")
    state = hass.states.get("light.test")
    assert state is not None
    entity = sh.GoogleEntity(hass, MockConfig(), state)

    await sh._async_confirm_state(
        entity,
        [{"command": "action.devices.commands.OnOff", "params": {"on": True}}],
        asyncio.get_running_loop().time(),
    )


@pytest.mark.parametrize(
    ("state", "executions", "expected"),
    [
        pytest.param(
            State("climate.test", "heat"),
            [
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "heat"},
                },
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "off"},
                },
            ],
            {"on_off": False},
            id="mode_then_off",
        ),
        pytest.param(
            State("light.test", "on"),
            [
                {
                    "command": "action.devices.commands.BrightnessAbsolute",
                    "params": {"brightness": 50},
                },
                {"command": "action.devices.commands.OnOff", "params": {"on": False}},
            ],
            {"on_off": False},
            id="brightness_then_off",
        ),
        pytest.param(
            State("light.test", "on", {"brightness": 255}),
            [
                {
                    "command": "action.devices.commands.ColorAbsolute",
                    "params": {
                        "color": {
                            "spectrumHSV": {"hue": 120, "saturation": 1, "value": 1}
                        }
                    },
                },
                {
                    "command": "action.devices.commands.ColorAbsolute",
                    "params": {"color": {"temperature": 2700}},
                },
            ],
            {"brightness": 100, "color_temp": 2700, "on_off": True},
            id="hsv_then_color_temperature",
        ),
        pytest.param(
            State("climate.test", "heat"),
            [
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "heat"},
                },
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "eco"},
                },
            ],
            {"preset": "eco"},
            id="mode_then_preset",
        ),
        pytest.param(
            State("climate.test", "heat"),
            [
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "eco"},
                },
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "cool"},
                },
            ],
            {"hvac_mode": "cool"},
            id="preset_then_mode",
        ),
        pytest.param(
            State("camera.test", "idle"),
            [
                {
                    "command": "action.devices.commands.GetCameraStream",
                    "params": {"StreamToChromecast": True},
                },
                {"command": "action.devices.commands.OnOff", "params": {"on": True}},
            ],
            {"on_off": True},
            id="camera_stream_is_ignored",
        ),
        pytest.param(
            State("fan.test", "off"),
            [
                {"command": "action.devices.commands.OnOff", "params": {"on": False}},
                {
                    "command": "action.devices.commands.SetFanSpeed",
                    "params": {"fanSpeedPercent": 60},
                },
            ],
            {"fan_percentage": 60, "on_off": True},
            id="off_then_fan_speed",
        ),
        pytest.param(
            State("media_player.test", "off"),
            [
                {"command": "action.devices.commands.OnOff", "params": {"on": True}},
                {
                    "command": "action.devices.commands.SetVolume",
                    "params": {"volumeLevel": 40},
                },
            ],
            {"on_off": True},
            id="mapped_and_unmapped",
        ),
        pytest.param(
            State("camera.test", "idle"),
            [
                {
                    "command": "action.devices.commands.GetCameraStream",
                    "params": {"StreamToChromecast": True},
                }
            ],
            {},
            id="command_without_expectation_is_not_awaited",
        ),
    ],
)
def test_expected_states_supersede_earlier_commands(
    state: State,
    executions: list[dict[str, Any]],
    expected: dict[str, Any],
) -> None:
    """Test later commands drop the expectations they make unreachable."""
    assert sh._expected_states(state, executions) == expected


async def test_confirm_state_requires_every_dimension_on_each_report(
    hass: HomeAssistant,
) -> None:
    """Test an intermediate report does not complete an already matching mode."""
    hass.states.async_set("climate.test", "heat", {"temperature": 20})
    state = hass.states.get("climate.test")
    assert state is not None
    entity = sh.GoogleEntity(hass, MockConfig(), state)

    task = hass.async_create_task(
        sh._async_confirm_state(
            entity,
            [
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "cool"},
                },
                {
                    "command": "action.devices.commands.ThermostatSetMode",
                    "params": {"thermostatMode": "heat"},
                },
                {
                    "command": "action.devices.commands.ThermostatTemperatureSetpoint",
                    "params": {"thermostatTemperatureSetpoint": 22},
                },
            ],
            asyncio.get_running_loop().time() + 1,
        )
    )
    await asyncio.sleep(0)

    hass.states.async_set("climate.test", "cool", {"temperature": 22})
    await asyncio.sleep(0)
    assert not task.done()

    hass.states.async_set("climate.test", "heat", {"temperature": 22})
    await asyncio.wait_for(task, timeout=1)


async def test_confirm_state_waits_for_pending_dimensions(
    hass: HomeAssistant,
) -> None:
    """Test an unmapped report does not end the wait while power is pending."""
    hass.states.async_set("media_player.test", "off", {"volume_level": 0.3})
    baseline = hass.states.get("media_player.test")
    assert baseline is not None
    entity = sh.GoogleEntity(hass, MockConfig(), baseline)

    # The blocking volume call reported before confirmation started.
    hass.states.async_set("media_player.test", "off", {"volume_level": 0.6})

    task = hass.async_create_task(
        sh._async_confirm_state(
            entity,
            [
                {"command": "action.devices.commands.OnOff", "params": {"on": True}},
                {
                    "command": "action.devices.commands.SetVolume",
                    "params": {"volumeLevel": 60},
                },
            ],
            asyncio.get_running_loop().time() + 1,
        )
    )
    await asyncio.sleep(0)
    assert not task.done()

    hass.states.async_set("media_player.test", "on", {"volume_level": 0.6})
    await asyncio.wait_for(task, timeout=1)


async def test_confirm_state_does_not_treat_tolerance_as_no_op(
    hass: HomeAssistant,
) -> None:
    """Test a value within the rounding tolerance still waits for a report."""
    hass.states.async_set("fan.test", "on", {"percentage": 50, "percentage_step": 10})
    state = hass.states.get("fan.test")
    assert state is not None
    entity = sh.GoogleEntity(hass, MockConfig(), state)

    task = hass.async_create_task(
        sh._async_confirm_state(
            entity,
            [
                {
                    "command": "action.devices.commands.SetFanSpeed",
                    "params": {"fanSpeedPercent": 60},
                }
            ],
            asyncio.get_running_loop().time() + 1,
        )
    )
    await asyncio.sleep(0)
    assert not task.done()

    hass.states.async_set("fan.test", "on", {"percentage": 60, "percentage_step": 10})
    await asyncio.wait_for(task, timeout=1)


async def test_confirm_state_accepts_an_already_reported_rounded_value(
    hass: HomeAssistant,
) -> None:
    """Test a snapped value reported during the service call is accepted."""
    hass.states.async_set("fan.test", "on", {"percentage": 50, "percentage_step": 10})
    baseline = hass.states.get("fan.test")
    assert baseline is not None
    entity = sh.GoogleEntity(hass, MockConfig(), baseline)

    hass.states.async_set("fan.test", "on", {"percentage": 60, "percentage_step": 10})
    await asyncio.wait_for(
        sh._async_confirm_state(
            entity,
            [
                {
                    "command": "action.devices.commands.SetFanSpeed",
                    "params": {"fanSpeedPercent": 60},
                }
            ],
            asyncio.get_running_loop().time() + 1,
        ),
        timeout=0.5,
    )


@pytest.mark.usefixtures("ceiling_light_off")
async def test_execute_propagates_unexpected_error(
    hass: HomeAssistant,
) -> None:
    """Test an unexpected error while executing is not reported as success."""

    async def _raise_error(*args, **kwargs) -> None:
        raise ValueError("boom")

    with patch.object(sh, "_entity_execute", _raise_error):
        result = await sh.async_handle_message(
            hass,
            MockConfig(should_report_state=False),
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": "light.ceiling_lights"}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.OnOff",
                                            "params": {"on": True},
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

    assert result["payload"] == {"errorCode": "unknownError"}


async def test_raising_error_trait(hass: HomeAssistant) -> None:
    """Test raising an error while executing a trait command."""
    hass.states.async_set(
        "climate.bla",
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.MIN_TEMP: 15,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 30,
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        },
    )

    events = async_capture_events(hass, EVENT_COMMAND_RECEIVED)
    await hass.async_block_till_done()

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.EXECUTE",
                    "payload": {
                        "commands": [
                            {
                                "devices": [{"id": "climate.bla"}],
                                "execution": [
                                    {
                                        "command": "action.devices.commands."
                                        "ThermostatTemperatureSetpoint",
                                        "params": {"thermostatTemperatureSetpoint": 10},
                                    }
                                ],
                            }
                        ]
                    },
                }
            ],
        },
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "commands": [
                {
                    "ids": ["climate.bla"],
                    "status": "ERROR",
                    "errorCode": "valueOutOfRange",
                }
            ]
        },
    }

    assert len(events) == 1
    assert events[0].event_type == EVENT_COMMAND_RECEIVED
    assert events[0].data == {
        "request_id": REQ_ID,
        "entity_id": ["climate.bla"],
        "execution": [
            {
                "command": "action.devices.commands.ThermostatTemperatureSetpoint",
                "params": {"thermostatTemperatureSetpoint": 10},
            }
        ],
        "source": "cloud",
    }


async def test_serialize_input_boolean(hass: HomeAssistant) -> None:
    """Test serializing an input boolean entity."""
    state = State("input_boolean.bla", "on")
    entity = sh.GoogleEntity(hass, BASIC_CONFIG, state)
    result = entity.sync_serialize(None, "mock-uuid")
    assert result == {
        "id": "input_boolean.bla",
        "attributes": {},
        "name": {"name": "bla"},
        "traits": ["action.devices.traits.OnOff"],
        "type": "action.devices.types.SWITCH",
        "willReportState": False,
    }


async def test_unavailable_state_does_sync(hass: HomeAssistant) -> None:
    """Test that an unavailable entity does sync over."""
    light = DemoLight(
        None,
        "Demo Light",
        state=False,
        hs_color=(180, 75),
        effect_list=LIGHT_EFFECT_LIST,
        effect=LIGHT_EFFECT_LIST[0],
    )
    light.hass = hass
    light.platform = MockEntityPlatform(hass)
    light.entity_id = "light.demo_light"
    light._available = False
    light._attr_device_info = None
    light._attr_name = "Demo Light"
    light._platform_state = EntityPlatformState.ADDED
    light.async_write_ha_state()

    events = async_capture_events(hass, EVENT_SYNC_RECEIVED)

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "id": "light.demo_light",
                    "name": {"name": "Demo Light"},
                    "traits": [
                        trait.TRAIT_BRIGHTNESS,
                        trait.TRAIT_ON_OFF,
                        trait.TRAIT_COLOR_SETTING,
                        trait.TRAIT_MODES,
                    ],
                    "type": const.TYPE_LIGHT,
                    "willReportState": False,
                    "attributes": {
                        "availableModes": [
                            {
                                "name": "effect",
                                "name_values": [
                                    {"lang": "en", "name_synonym": ["effect"]}
                                ],
                                "ordered": False,
                                "settings": [
                                    {
                                        "setting_name": "rainbow",
                                        "setting_values": [
                                            {
                                                "lang": "en",
                                                "setting_synonym": ["rainbow"],
                                            }
                                        ],
                                    },
                                    {
                                        "setting_name": "off",
                                        "setting_values": [
                                            {"lang": "en", "setting_synonym": ["off"]}
                                        ],
                                    },
                                ],
                            }
                        ],
                        "colorModel": "hsv",
                        "colorTemperatureRange": {
                            "temperatureMinK": 2000,
                            "temperatureMaxK": 6535,
                        },
                    },
                }
            ],
        },
    }
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].event_type == EVENT_SYNC_RECEIVED
    assert events[0].data == {"request_id": REQ_ID, "source": "cloud"}


@pytest.mark.parametrize(
    ("device_class", "google_type"),
    [
        ("non_existing_class", "action.devices.types.SWITCH"),
        ("switch", "action.devices.types.SWITCH"),
        ("outlet", "action.devices.types.OUTLET"),
    ],
)
async def test_device_class_switch(
    hass: HomeAssistant, device_class, google_type
) -> None:
    """Test that a cover entity syncs to the correct device type."""
    switch = DemoSwitch(
        None,
        "Demo switch",
        state=False,
        assumed=False,
        device_class=device_class,
    )
    switch.hass = hass
    switch.platform = MockEntityPlatform(hass)
    switch.entity_id = "switch.demo_switch"
    switch._attr_device_info = None
    switch._attr_name = "Demo Switch"
    switch._platform_state = EntityPlatformState.ADDED
    switch.async_write_ha_state()

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "attributes": {},
                    "id": "switch.demo_switch",
                    "name": {"name": "Demo Switch"},
                    "traits": ["action.devices.traits.OnOff"],
                    "type": google_type,
                    "willReportState": False,
                }
            ],
        },
    }


@pytest.mark.parametrize(
    ("device_class", "google_type"),
    [
        ("door", "action.devices.types.DOOR"),
        ("garage_door", "action.devices.types.GARAGE"),
        ("lock", "action.devices.types.SENSOR"),
        ("opening", "action.devices.types.SENSOR"),
        ("window", "action.devices.types.WINDOW"),
    ],
)
async def test_device_class_binary_sensor(
    hass: HomeAssistant, device_class, google_type
) -> None:
    """Test that a binary entity syncs to the correct device type."""
    binary_sensor = DemoBinarySensor(
        None, "Demo Binary Sensor", state=False, device_class=device_class
    )
    binary_sensor.hass = hass
    binary_sensor.platform = MockEntityPlatform(hass)
    binary_sensor.entity_id = "binary_sensor.demo_binary_sensor"
    binary_sensor._attr_device_info = None
    binary_sensor._attr_name = "Demo Binary Sensor"
    binary_sensor._platform_state = EntityPlatformState.ADDED
    binary_sensor.async_write_ha_state()

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "attributes": {
                        "queryOnlyOpenClose": True,
                        "discreteOnlyOpenClose": True,
                    },
                    "id": "binary_sensor.demo_binary_sensor",
                    "name": {"name": "Demo Binary Sensor"},
                    "traits": ["action.devices.traits.OpenClose"],
                    "type": google_type,
                    "willReportState": False,
                }
            ],
        },
    }


@pytest.mark.parametrize("device_class", ["motion", "occupancy"])
async def test_occupancy_binary_sensor(hass: HomeAssistant, device_class: str) -> None:
    """Test that motion and occupancy binary sensors sync and report their state."""
    hass.states.async_set(
        "binary_sensor.office_occupancy",
        "on",
        {"device_class": device_class, "friendly_name": "Office occupancy"},
    )

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "attributes": {},
                    "id": "binary_sensor.office_occupancy",
                    "name": {"name": "Office occupancy"},
                    "traits": ["action.devices.traits.OccupancySensing"],
                    "type": "action.devices.types.SENSOR",
                    "willReportState": False,
                }
            ],
        },
    }

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.QUERY",
                    "payload": {"devices": [{"id": "binary_sensor.office_occupancy"}]},
                }
            ],
        },
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "devices": {
                "binary_sensor.office_occupancy": {
                    "online": True,
                    "occupancy": "OCCUPIED",
                }
            }
        },
    }


async def test_presence_binary_sensor_not_synced(hass: HomeAssistant) -> None:
    """Test that presence binary sensors are not synced."""
    hass.states.async_set("binary_sensor.test", "on", {"device_class": "presence"})

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result["payload"]["devices"] == []


@pytest.mark.parametrize(
    ("device_class", "google_type"),
    [
        ("non_existing_class", "action.devices.types.BLINDS"),
        ("door", "action.devices.types.DOOR"),
        ("garage", "action.devices.types.GARAGE"),
        ("gate", "action.devices.types.GATE"),
        ("awning", "action.devices.types.AWNING"),
        ("shutter", "action.devices.types.SHUTTER"),
        ("curtain", "action.devices.types.CURTAIN"),
        ("window", "action.devices.types.WINDOW"),
    ],
)
async def test_device_class_cover(
    hass: HomeAssistant, device_class, google_type
) -> None:
    """Test that a cover entity syncs to the correct device type."""
    cover = DemoCover(None, hass, "Demo Cover", device_class=device_class)
    cover.hass = hass
    cover.platform = MockEntityPlatform(hass)
    cover.entity_id = "cover.demo_cover"
    cover._attr_device_info = None
    cover._attr_name = "Demo Cover"
    cover._platform_state = EntityPlatformState.ADDED
    cover.async_write_ha_state()

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "attributes": {"discreteOnlyOpenClose": True},
                    "id": "cover.demo_cover",
                    "name": {"name": "Demo Cover"},
                    "traits": [
                        "action.devices.traits.StartStop",
                        "action.devices.traits.OpenClose",
                    ],
                    "type": google_type,
                    "willReportState": False,
                }
            ],
        },
    }


@pytest.mark.parametrize(
    ("device_class", "google_type"),
    [
        ("non_existing_class", "action.devices.types.SETTOP"),
        ("tv", "action.devices.types.TV"),
        ("speaker", "action.devices.types.SPEAKER"),
        ("receiver", "action.devices.types.AUDIO_VIDEO_RECEIVER"),
    ],
)
async def test_device_media_player(
    hass: HomeAssistant, device_class, google_type
) -> None:
    """Test that a binary entity syncs to the correct device type."""
    media_player = AbstractDemoPlayer("Demo", device_class=device_class)
    media_player.hass = hass
    media_player.platform = MockEntityPlatform(hass)
    media_player.entity_id = "media_player.demo"
    media_player._platform_state = EntityPlatformState.ADDED
    media_player.async_write_ha_state()

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "attributes": {
                        "supportActivityState": True,
                        "supportPlaybackState": True,
                    },
                    "id": media_player.entity_id,
                    "name": {"name": media_player.name},
                    "traits": [
                        "action.devices.traits.OnOff",
                        "action.devices.traits.MediaState",
                    ],
                    "type": google_type,
                    "willReportState": False,
                }
            ],
        },
    }


async def test_query_disconnect(hass: HomeAssistant) -> None:
    """Test a disconnect message."""
    config = MockConfig(hass=hass)
    config.async_enable_report_state()
    assert config._unsub_report_state is not None
    with patch.object(config, "async_disconnect_agent_user") as mock_disconnect:
        result = await sh.async_handle_message(
            hass,
            config,
            "test-agent",
            "test-agent",
            {"inputs": [{"intent": "action.devices.DISCONNECT"}], "requestId": REQ_ID},
            const.SOURCE_CLOUD,
        )
    assert result is None
    assert len(mock_disconnect.mock_calls) == 1


async def test_trait_execute_adding_query_data(hass: HomeAssistant) -> None:
    """Test a trait execute influencing query data."""
    await async_process_ha_core_config(
        hass,
        {"external_url": "https://example.com"},
    )
    hass.states.async_set(
        "camera.office",
        "idle",
        {"supported_features": CameraEntityFeature.STREAM},
    )

    with (
        patch(
            "homeassistant.components.camera.async_request_stream",
            return_value="/api/streams/bla",
        ),
        patch(
            "homeassistant.components.google_assistant.trait.CameraStreamTrait.supported_by_entity",
            return_value=True,
        ),
    ):
        result = await sh.async_handle_message(
            hass,
            BASIC_CONFIG,
            None,
            None,
            {
                "requestId": REQ_ID,
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": "camera.office"}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands"
                                            ".GetCameraStream",
                                            "params": {
                                                "StreamToChromecast": True,
                                                "SupportedStreamProtocols": [
                                                    "progressive_mp4",
                                                    "hls",
                                                    "dash",
                                                    "smooth_stream",
                                                ],
                                            },
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
            const.SOURCE_CLOUD,
        )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "commands": [
                {
                    "ids": ["camera.office"],
                    "status": "SUCCESS",
                    "states": {
                        "online": True,
                        "cameraStreamAccessUrl": "https://example.com/api/streams/bla",
                        "cameraStreamReceiverAppId": "B45F4572",
                    },
                }
            ]
        },
    }


async def test_identify(hass: HomeAssistant) -> None:
    """Test identify message."""
    user_agent_id = "mock-user-id"
    proxy_device_id = user_agent_id
    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        user_agent_id,
        user_agent_id,
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.IDENTIFY",
                    "payload": {
                        "device": {
                            "mdnsScanData": {
                                "additionals": [  # codespell:ignore additionals
                                    {
                                        "type": "TXT",
                                        "class": "IN",
                                        "name": "devhome._home-assistant._tcp.local",
                                        "ttl": 4500,
                                        "data": [
                                            "version=0.101.0.dev0",
                                            "base_url=http://192.168.1.101:8123",
                                            "requires_api_password=true",
                                        ],
                                    }
                                ]
                            }
                        },
                        "structureData": {},
                    },
                }
            ],
            "devices": [
                {
                    "id": "light.ceiling_lights",
                    "customData": {
                        "httpPort": 8123,
                        "httpSSL": False,
                        "proxyDeviceId": proxy_device_id,
                        "webhookId": (
                            "dde3b9800a905e886cc4d38e226a6e7e"
                            "3f2a6993d2b9b9f63d13e42ee7de3219"
                        ),
                    },
                }
            ],
        },
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "device": {
                "id": proxy_device_id,
                "isLocalOnly": True,
                "isProxy": True,
                "deviceInfo": {
                    "hwVersion": "UNKNOWN_HW_VERSION",
                    "manufacturer": "Home Assistant",
                    "model": "Home Assistant",
                    "swVersion": __version__,
                },
            }
        },
    }


async def test_reachable_devices(hass: HomeAssistant) -> None:
    """Test REACHABLE_DEVICES intent."""
    # Matching passed in device.
    hass.states.async_set("light.ceiling_lights", "on")

    # Unsupported entity
    hass.states.async_set("not_supported.entity", "something")

    # Excluded via config
    hass.states.async_set("light.not_expose", "on")

    # Not passed in as google_id
    hass.states.async_set("light.not_mentioned", "on")

    # Has 2FA
    hass.states.async_set("lock.has_2fa", "on")

    config = MockConfig(
        should_expose=lambda entity_id: entity_id != "light.not_expose",
    )

    user_agent_id = "mock-user-id"
    proxy_device_id = user_agent_id

    result = await sh.async_handle_message(
        hass,
        config,
        user_agent_id,
        user_agent_id,
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.REACHABLE_DEVICES",
                    "payload": {
                        "device": {
                            "proxyDevice": {
                                "id": proxy_device_id,
                                "customData": "{}",
                                "proxyData": "{}",
                            }
                        },
                        "structureData": {},
                    },
                }
            ],
            "devices": [
                {
                    "id": "light.ceiling_lights",
                    "customData": {
                        "httpPort": 8123,
                        "httpSSL": False,
                        "proxyDeviceId": proxy_device_id,
                        "webhookId": (
                            "dde3b9800a905e886cc4d38e226a6e7e"
                            "3f2a6993d2b9b9f63d13e42ee7de3219"
                        ),
                    },
                },
                {
                    "id": "light.not_expose",
                    "customData": {
                        "httpPort": 8123,
                        "httpSSL": False,
                        "proxyDeviceId": proxy_device_id,
                        "webhookId": (
                            "dde3b9800a905e886cc4d38e226a6e7e"
                            "3f2a6993d2b9b9f63d13e42ee7de3219"
                        ),
                    },
                },
                {
                    "id": "lock.has_2fa",
                    "customData": {
                        "httpPort": 8123,
                        "httpSSL": False,
                        "proxyDeviceId": proxy_device_id,
                        "webhookId": (
                            "dde3b9800a905e886cc4d38e226a6e7e"
                            "3f2a6993d2b9b9f63d13e42ee7de3219"
                        ),
                    },
                },
                {"id": proxy_device_id, "customData": {}},
            ],
        },
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {"devices": [{"verificationId": "light.ceiling_lights"}]},
    }


async def test_sync_message_recovery(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a sync message recovers from bad entities."""
    light = DemoLight(
        None,
        "Demo Light",
        state=False,
        hs_color=(180, 75),
    )
    light.hass = hass
    light.platform = MockEntityPlatform(hass)
    light.entity_id = "light.demo_light"
    light._attr_device_info = None
    light._attr_name = "Demo Light"
    light._platform_state = EntityPlatformState.ADDED
    light.async_write_ha_state()

    hass.states.async_set(
        "light.bad_light",
        "on",
        {
            "max_color_temp_kelvin": "badvalue",
            "supported_color_modes": ["color_temp"],
        },
    )

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {"requestId": REQ_ID, "inputs": [{"intent": "action.devices.SYNC"}]},
        const.SOURCE_CLOUD,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "agentUserId": "test-agent",
            "devices": [
                {
                    "id": "light.demo_light",
                    "name": {"name": "Demo Light"},
                    "attributes": {
                        "colorModel": "hsv",
                        "colorTemperatureRange": {
                            "temperatureMaxK": 6535,
                            "temperatureMinK": 2000,
                        },
                    },
                    "traits": [
                        "action.devices.traits.Brightness",
                        "action.devices.traits.OnOff",
                        "action.devices.traits.ColorSetting",
                    ],
                    "willReportState": False,
                    "type": "action.devices.types.LIGHT",
                },
            ],
        },
    }

    assert "Error serializing light.bad_light" in caplog.text


async def test_query_recover(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that we recover if an entity raises during query."""

    hass.states.async_set(
        "light.good",
        "on",
        {
            "supported_color_modes": ["brightness"],
            "brightness": 50,
        },
    )
    hass.states.async_set(
        "light.bad",
        "on",
        {
            "supported_color_modes": ["brightness"],
            "brightness": "shoe",
        },
    )

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.QUERY",
                    "payload": {
                        "devices": [
                            {"id": "light.good"},
                            {"id": "light.bad"},
                        ]
                    },
                }
            ],
        },
        const.SOURCE_CLOUD,
    )

    assert (
        f"Unexpected error serializing query for {hass.states.get('light.bad')}"
        in caplog.text
    )
    assert result == {
        "requestId": REQ_ID,
        "payload": {
            "devices": {
                "light.bad": {"online": False},
                "light.good": {"on": True, "online": True, "brightness": 20},
            }
        },
    }


async def test_proxy_selected(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that we handle proxy selected."""

    result = await sh.async_handle_message(
        hass,
        BASIC_CONFIG,
        "test-agent",
        "test-agent",
        {
            "requestId": REQ_ID,
            "inputs": [
                {
                    "intent": "action.devices.PROXY_SELECTED",
                    "payload": {
                        "device": {
                            "id": "abcdefg",
                            "customData": {},
                        },
                        "structureData": {},
                    },
                }
            ],
        },
        const.SOURCE_LOCAL,
    )

    assert result == {
        "requestId": REQ_ID,
        "payload": {},
    }
