"""The tests for Lutron Caséta device triggers."""

from collections.abc import Awaitable, Callable
from typing import Any

import probatio
from pylutron_caseta import BUTTON_STATUS_PRESSED
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_get_device_automations,
)
from pytest_unordered import unordered

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.lutron_caseta import (
    ATTR_ACTION,
    ATTR_AREA_NAME,
    ATTR_DEVICE_NAME,
    ATTR_SERIAL,
    ATTR_TYPE,
)
from homeassistant.components.lutron_caseta.const import (
    ACTION_LONG_PRESS,
    ACTION_PRESS,
    ACTION_RELEASE,
    ATTR_BUTTON_NUMBER,
    ATTR_BUTTON_TYPE,
    ATTR_LEAP_BUTTON_NUMBER,
    BUTTON_STATUS_LONG_HOLD,
    CONF_CA_CERTS,
    CONF_CERTFILE,
    CONF_KEYFILE,
    DOMAIN,
    LUTRON_CASETA_BUTTON_EVENT,
)
from homeassistant.components.lutron_caseta.device_trigger import (
    CONF_SUBTYPE,
    TRIGGER_SCHEMA,
    async_validate_trigger_config,
)
from homeassistant.components.lutron_caseta.models import LutronCasetaData
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_ID,
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_HOST,
    CONF_PLATFORM,
    CONF_TYPE,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr, trigger as trigger_helper
from homeassistant.helpers.script_variables import ScriptVariables
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component

from . import MockBridge, async_setup_integration

MOCK_BUTTON_DEVICES = [
    {
        "device_id": "9",
        "Name": "Dining Room_Pico",
        "ID": 2,
        "Area": {"Name": "Back Hall"},
        "Buttons": [
            {"Number": 2},
            {"Number": 3},
            {"Number": 4},
            {"Number": 5},
            {"Number": 6},
        ],
        "leap_name": "Dining Room_Pico",
        "type": "Pico3ButtonRaiseLower",
        "model": "PJ2-3BRL-GXX-X01",
        "serial": 68551522,
    },
    {
        "device_id": "1355",
        "Name": "Main Stairs Position 1 Keypad",
        "ID": 3,
        "Area": {"Name": "Front Steps"},
        "Buttons": [
            {"Number": 7},
            {"Number": 8},
            {"Number": 9},
            {"Number": 10},
            {"Number": 11},
        ],
        "leap_name": "Front Steps_Front Steps Sunnata Keypad",
        "type": "SunnataKeypad",
        "model": "RRST-W4B-XX",
        "serial": 66286451,
    },
    {
        "device_id": "786",
        "Name": "Example Homeowner Keypad",
        "ID": 4,
        "Area": {"Name": "Front Steps"},
        "Buttons": [
            {"Number": 12},
            {"Number": 13},
            {"Number": 14},
            {"Number": 15},
            {"Number": 16},
            {"Number": 17},
            {"Number": 18},
        ],
        "leap_name": "Front Steps_Example Homeowner Keypad",
        "type": "HomeownerKeypad",
        "model": "Homeowner Keypad",
        "serial": "1234_786",
    },
]


async def _async_setup_lutron_with_picos(
    hass: HomeAssistant, bridge_class: type[MockBridge] = MockBridge
) -> str:
    """Set up a lutron bridge with picos."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "1.1.1.1",
            CONF_KEYFILE: "",
            CONF_CERTFILE: "",
            CONF_CA_CERTS: "",
        },
        unique_id="abc",
    )
    config_entry.add_to_hass(hass)

    await async_setup_integration(hass, bridge_class, config_entry.entry_id)

    return config_entry.entry_id


async def test_get_triggers(hass: HomeAssistant) -> None:
    """Test we get the expected triggers from a lutron pico."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    # Fetching the config entry runtime_data is a legacy pattern
    # and should not be copied for new integrations
    data: LutronCasetaData = hass.config_entries.async_get_entry(
        config_entry_id
    ).runtime_data
    keypads = data.keypad_data.keypads
    device_id = keypads[list(keypads)[0]]["dr_device_id"]

    expected_triggers = [
        {
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_PLATFORM: "device",
            CONF_SUBTYPE: subtype,
            CONF_TYPE: "press",
            "metadata": {},
        }
        for subtype in ("on", "stop", "off", "raise", "lower")
    ]
    expected_triggers += [
        {
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_PLATFORM: "device",
            CONF_SUBTYPE: subtype,
            CONF_TYPE: "release",
            "metadata": {},
        }
        for subtype in ("on", "stop", "off", "raise", "lower")
    ]
    expected_triggers += [
        {
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_PLATFORM: "device",
            CONF_SUBTYPE: subtype,
            CONF_TYPE: "multi_tap",
            "metadata": {},
        }
        for subtype in ("on", "stop", "off", "raise", "lower")
    ]

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_id
    )

    assert triggers == unordered(expected_triggers)


def _make_processor_bridge(device_type: str) -> type[MockBridge]:
    """Build a MockBridge subclass reporting the given processor DeviceType."""

    class _MockProcessorBridge(MockBridge):
        """Mock bridge that reports as a specific Lutron processor."""

        def load_devices(self):
            """Load mock devices with the processor type under test."""
            devices = super().load_devices()
            devices["1"]["type"] = device_type
            return devices

    return _MockProcessorBridge


@pytest.mark.parametrize("processor_type", ["HWQSProcessor", "AthenaProcessor"])
async def test_get_triggers_processor_includes_long_press(
    hass: HomeAssistant, processor_type: str
) -> None:
    """Test long_press is offered for processors that emit LongHold."""
    config_entry_id = await _async_setup_lutron_with_picos(
        hass, _make_processor_bridge(processor_type)
    )

    data: LutronCasetaData = hass.config_entries.async_get_entry(
        config_entry_id
    ).runtime_data
    keypads = data.keypad_data.keypads
    device_id = keypads[list(keypads)[0]]["dr_device_id"]

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_id
    )
    trigger_types = {t[CONF_TYPE] for t in triggers}

    assert ACTION_LONG_PRESS in trigger_types


async def test_get_triggers_non_qsx_excludes_long_press(hass: HomeAssistant) -> None:
    """Test that long_press trigger is not included for non-QSX bridges."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    data: LutronCasetaData = hass.config_entries.async_get_entry(
        config_entry_id
    ).runtime_data
    keypads = data.keypad_data.keypads
    device_id = keypads[list(keypads)[0]]["dr_device_id"]

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_id
    )
    trigger_types = {t[CONF_TYPE] for t in triggers}

    assert ACTION_LONG_PRESS not in trigger_types


async def test_get_triggers_for_invalid_device_id(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test error raised for invalid lutron device_id."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)

    invalid_device = device_registry.async_get_or_create(
        config_entry_id=config_entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, invalid_device.id
    )

    assert triggers == []


async def test_get_triggers_for_non_button_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test error raised for invalid lutron device_id."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)

    invalid_device = device_registry.async_get_or_create(
        config_entry_id=config_entry_id,
        identifiers={(DOMAIN, "invdevserial")},
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, invalid_device.id
    )

    assert triggers == []


async def test_none_serial_keypad(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test serial assignment for keypads without serials."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)

    keypad_device = device_registry.async_get_or_create(
        config_entry_id=config_entry_id,
        identifiers={(DOMAIN, "1234_786")},
    )

    assert keypad_device is not None


async def test_if_fires_on_button_event(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for press trigger firing."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)

    device = MOCK_BUTTON_DEVICES[0]
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    device_id = dr_device.id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: "press",
                        CONF_SUBTYPE: "on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )

    message = {
        ATTR_SERIAL: device.get("serial"),
        ATTR_TYPE: device.get("type"),
        ATTR_LEAP_BUTTON_NUMBER: 0,
        ATTR_DEVICE_NAME: device["Name"],
        ATTR_AREA_NAME: device.get("Area", {}).get("Name"),
        ATTR_ACTION: "press",
        ATTR_DEVICE_ID: device_id,
        ATTR_BUTTON_TYPE: "on",
    }
    hass.bus.async_fire(LUTRON_CASETA_BUTTON_EVENT, message)
    await hass.async_block_till_done()

    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "test_trigger_button_press"


async def test_if_fires_on_long_press_button_event(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for long_press trigger firing on a QSX bridge."""
    config_entry_id = await _async_setup_lutron_with_picos(
        hass, _make_processor_bridge("HWQSProcessor")
    )

    device = MOCK_BUTTON_DEVICES[0]
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    device_id = dr_device.id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: ACTION_LONG_PRESS,
                        CONF_SUBTYPE: "on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_long_press"},
                    },
                },
            ]
        },
    )

    message = {
        ATTR_SERIAL: device.get("serial"),
        ATTR_TYPE: device.get("type"),
        ATTR_LEAP_BUTTON_NUMBER: 0,
        ATTR_DEVICE_NAME: device["Name"],
        ATTR_AREA_NAME: device.get("Area", {}).get("Name"),
        ATTR_ACTION: ACTION_LONG_PRESS,
        ATTR_DEVICE_ID: device_id,
        ATTR_BUTTON_TYPE: "on",
    }
    hass.bus.async_fire(LUTRON_CASETA_BUTTON_EVENT, message)
    await hass.async_block_till_done()

    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "test_trigger_long_press"


async def test_long_hold_leap_event_maps_to_long_press_action(
    hass: HomeAssistant,
) -> None:
    """Test that a LongHold LEAP event is mapped to a long_press bus event."""
    config_entry_id = await _async_setup_lutron_with_picos(
        hass, _make_processor_bridge("HWQSProcessor")
    )
    bridge = hass.config_entries.async_get_entry(config_entry_id).runtime_data.bridge
    captured = async_capture_events(hass, LUTRON_CASETA_BUTTON_EVENT)

    bridge.call_button_subscribers("111", BUTTON_STATUS_LONG_HOLD)
    await hass.async_block_till_done()

    assert len(captured) == 1
    assert captured[0].data[ATTR_ACTION] == ACTION_LONG_PRESS


async def test_unknown_leap_event_type_maps_to_release_action(
    hass: HomeAssistant,
) -> None:
    """Test that an unrecognized LEAP event type falls back to release."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    bridge = hass.config_entries.async_get_entry(config_entry_id).runtime_data.bridge
    captured = async_capture_events(hass, LUTRON_CASETA_BUTTON_EVENT)

    bridge.call_button_subscribers("111", "UnknownEventType")
    await hass.async_block_till_done()

    assert len(captured) == 1
    assert captured[0].data[ATTR_ACTION] == ACTION_RELEASE


class MockUnknownButtonBridge(MockBridge):
    """Mock bridge with a button number its keypad type doesn't list."""

    def load_buttons(self):
        """Load mock buttons with an unknown button number."""
        buttons = super().load_buttons()
        buttons["111"]["button_number"] = 26
        return buttons


async def test_unknown_leap_button_number_fires_event(
    hass: HomeAssistant,
) -> None:
    """Test a button number missing from the keypad mapping still fires an event."""
    config_entry_id = await _async_setup_lutron_with_picos(
        hass, MockUnknownButtonBridge
    )
    bridge = hass.config_entries.async_get_entry(config_entry_id).runtime_data.bridge
    captured = async_capture_events(hass, LUTRON_CASETA_BUTTON_EVENT)

    bridge.call_button_subscribers("111", BUTTON_STATUS_PRESSED)
    await hass.async_block_till_done()

    assert len(captured) == 1
    assert captured[0].data[ATTR_LEAP_BUTTON_NUMBER] == 26
    assert captured[0].data[ATTR_BUTTON_NUMBER] is None
    assert captured[0].data[ATTR_ACTION] == ACTION_PRESS


async def test_if_fires_on_button_event_without_lip(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for press trigger firing on a device that does not support lip."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    device = MOCK_BUTTON_DEVICES[1]
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    device_id = dr_device.id
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: "press",
                        CONF_SUBTYPE: "Kitchen Pendants",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )

    message = {
        ATTR_SERIAL: device.get("serial"),
        ATTR_TYPE: device.get("type"),
        ATTR_LEAP_BUTTON_NUMBER: 3,
        ATTR_DEVICE_NAME: device["Name"],
        ATTR_AREA_NAME: device.get("Area", {}).get("Name"),
        ATTR_ACTION: "press",
        ATTR_DEVICE_ID: device_id,
        ATTR_BUTTON_TYPE: "Kitchen Pendants",
    }
    hass.bus.async_fire(LUTRON_CASETA_BUTTON_EVENT, message)
    await hass.async_block_till_done()

    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "test_trigger_button_press"


async def test_validate_trigger_config_no_device(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test for no press with no device."""

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: "no_device",
                        CONF_TYPE: "press",
                        CONF_SUBTYPE: "on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )
    message = {
        ATTR_SERIAL: "123",
        ATTR_TYPE: "any",
        ATTR_LEAP_BUTTON_NUMBER: 0,
        ATTR_DEVICE_NAME: "any",
        ATTR_AREA_NAME: "area",
        ATTR_ACTION: "press",
    }
    hass.bus.async_fire(LUTRON_CASETA_BUTTON_EVENT, message)
    await hass.async_block_till_done()

    assert len(service_calls) == 0


async def test_validate_trigger_config_unknown_device(
    hass: HomeAssistant, service_calls: list[ServiceCall]
) -> None:
    """Test for no press with an unknown device."""

    config_entry_id = await _async_setup_lutron_with_picos(hass)
    # Fetching the config entry runtime_data is a legacy pattern
    # and should not be copied for new integrations
    data: LutronCasetaData = hass.config_entries.async_get_entry(
        config_entry_id
    ).runtime_data
    keypads = data.keypad_data.keypads
    lutron_device_id = list(keypads)[0]
    keypad = keypads[lutron_device_id]
    device_id = keypad["dr_device_id"]
    keypad["type"] = "unknown"

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: "press",
                        CONF_SUBTYPE: "on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )
    message = {
        ATTR_SERIAL: "123",
        ATTR_TYPE: "any",
        ATTR_LEAP_BUTTON_NUMBER: 0,
        ATTR_DEVICE_NAME: "any",
        ATTR_AREA_NAME: "area",
        ATTR_ACTION: "press",
    }
    hass.bus.async_fire(LUTRON_CASETA_BUTTON_EVENT, message)
    await hass.async_block_till_done()

    assert len(service_calls) == 0


async def test_validate_trigger_invalid_triggers(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test for click_event with invalid triggers."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    # Fetching the config entry runtime_data is a legacy pattern
    # and should not be copied for new integrations
    data: LutronCasetaData = hass.config_entries.async_get_entry(
        config_entry_id
    ).runtime_data
    keypads = data.keypad_data.keypads
    lutron_device_id = list(keypads)[0]
    keypad = keypads[lutron_device_id]
    device_id = keypad["dr_device_id"]

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: "invalid",
                        CONF_SUBTYPE: "on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )

    assert "value must be one of" in caplog.text
    assert ACTION_LONG_PRESS in caplog.text


async def test_if_fires_on_button_event_late_setup(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for press trigger firing with integration getting setup late."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    await hass.config_entries.async_unload(config_entry_id)
    await hass.async_block_till_done()

    device = MOCK_BUTTON_DEVICES[0]
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    device_id = dr_device.id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: "press",
                        CONF_SUBTYPE: "on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )

    await async_setup_integration(hass, MockBridge, config_entry_id)

    message = {
        ATTR_SERIAL: device.get("serial"),
        ATTR_TYPE: device.get("type"),
        ATTR_LEAP_BUTTON_NUMBER: 0,
        ATTR_DEVICE_NAME: device["Name"],
        ATTR_AREA_NAME: device.get("Area", {}).get("Name"),
        ATTR_ACTION: "press",
        ATTR_DEVICE_ID: device_id,
        ATTR_BUTTON_TYPE: "on",
    }
    hass.bus.async_fire(LUTRON_CASETA_BUTTON_EVENT, message)
    await hass.async_block_till_done()

    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "test_trigger_button_press"


async def _async_setup_unloaded_lutron_with_picos(hass: HomeAssistant) -> str:
    """Set up a lutron bridge with picos and unload it again."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    await hass.config_entries.async_unload(config_entry_id)
    await hass.async_block_till_done()
    return config_entry_id


@pytest.mark.parametrize(
    ("device", "subtypes"),
    [
        pytest.param(
            MOCK_BUTTON_DEVICES[0], {"on", "stop", "off", "raise", "lower"}, id="pico"
        ),
        pytest.param(MOCK_BUTTON_DEVICES[1], {"Kitchen Pendants"}, id="keypad"),
    ],
)
async def test_listed_triggers_pass_validation(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    device: dict[str, Any],
    subtypes: set[str],
) -> None:
    """Test listed triggers pass the static schema and the dynamic validator."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    triggers = [
        trigger
        for trigger in await async_get_device_automations(
            hass, DeviceAutomationType.TRIGGER, dr_device.id
        )
        if trigger[CONF_DOMAIN] == DOMAIN
    ]
    expected = [
        {key: value for key, value in trigger.items() if key != "metadata"}
        for trigger in triggers
    ]

    assert {trigger[CONF_SUBTYPE] for trigger in triggers} == subtypes
    assert [TRIGGER_SCHEMA(trigger) for trigger in triggers] == expected
    assert [
        await async_validate_trigger_config(hass, trigger) for trigger in triggers
    ] == expected


@pytest.mark.parametrize(
    ("extra", "key", "expected_type"),
    [
        pytest.param(
            {"variables": {"a": 1, "b": "{{ 2 }}"}},
            "variables",
            ScriptVariables,
            id="variables",
        ),
        pytest.param({"enabled": "{{ true }}"}, "enabled", Template, id="template"),
        pytest.param({"enabled": False}, "enabled", bool, id="bool"),
    ],
)
@pytest.mark.parametrize(
    "device",
    [
        pytest.param(MOCK_BUTTON_DEVICES[0], id="pico"),
        pytest.param(MOCK_BUTTON_DEVICES[1], id="keypad"),
    ],
)
async def test_validate_trigger_base_options(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    device: dict[str, Any],
    extra: dict[str, Any],
    key: str,
    expected_type: type,
) -> None:
    """Test base trigger options are validated once when the bridge is loaded."""
    config_entry_id = await _async_setup_lutron_with_picos(hass)
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    trigger = next(
        trigger
        for trigger in await async_get_device_automations(
            hass, DeviceAutomationType.TRIGGER, dr_device.id
        )
        if trigger[CONF_DOMAIN] == DOMAIN
    )

    validated = await trigger_helper.async_validate_trigger_config(
        hass, [trigger | extra]
    )

    assert isinstance(validated[0][key], expected_type)


@pytest.mark.parametrize(
    ("config", "error"),
    [
        pytest.param(
            {CONF_TYPE: "invalid", CONF_SUBTYPE: "Kitchen Pendants"},
            r"value must be one of \[.*\] at 'type'",
            id="invalid_type",
        ),
        pytest.param(
            {CONF_TYPE: "press"},
            "required key not provided at 'subtype'",
            id="no_subtype",
        ),
        pytest.param(
            {CONF_TYPE: "press", CONF_SUBTYPE: 1},
            "expected str at 'subtype'",
            id="invalid_subtype",
        ),
    ],
)
def test_trigger_schema_rejects_invalid_trigger(
    config: dict[str, str | int], error: str
) -> None:
    """Test the static schema rejects structurally invalid triggers."""
    with pytest.raises(probatio.Invalid, match=error):
        TRIGGER_SCHEMA(
            {
                CONF_PLATFORM: "device",
                CONF_DOMAIN: DOMAIN,
                CONF_DEVICE_ID: "abc",
                **config,
            }
        )


@pytest.mark.parametrize(
    ("async_setup_lutron", "expected_state"),
    [
        pytest.param(
            _async_setup_lutron_with_picos, ConfigEntryState.LOADED, id="loaded"
        ),
        pytest.param(
            _async_setup_unloaded_lutron_with_picos,
            ConfigEntryState.NOT_LOADED,
            id="not_loaded",
        ),
    ],
)
@pytest.mark.parametrize(
    ("device", "subtype"),
    [
        pytest.param(MOCK_BUTTON_DEVICES[0], "on", id="pico"),
        pytest.param(MOCK_BUTTON_DEVICES[1], "Kitchen Pendants", id="keypad"),
    ],
)
async def test_if_fires_on_button_event_config_entry_state(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    async_setup_lutron: Callable[[HomeAssistant], Awaitable[str]],
    expected_state: ConfigEntryState,
    device: dict[str, Any],
    subtype: str,
) -> None:
    """Test a trigger is accepted and fires with the bridge loaded or not loaded."""
    config_entry_id = await async_setup_lutron(hass)
    config_entry = hass.config_entries.async_get_entry(config_entry_id)
    assert config_entry.state is expected_state

    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, device["serial"]), config_entry_id
    )
    device_id = dr_device.id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: "press",
                        CONF_SUBTYPE: subtype,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )

    hass.bus.async_fire(
        LUTRON_CASETA_BUTTON_EVENT,
        {
            ATTR_ACTION: "press",
            ATTR_DEVICE_ID: device_id,
            ATTR_BUTTON_TYPE: subtype,
        },
    )
    await hass.async_block_till_done()

    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "test_trigger_button_press"


@pytest.mark.parametrize(
    "async_setup_lutron",
    [
        pytest.param(_async_setup_lutron_with_picos, id="loaded"),
        pytest.param(_async_setup_unloaded_lutron_with_picos, id="not_loaded"),
    ],
)
@pytest.mark.parametrize(
    ("config", "error"),
    [
        pytest.param(
            {CONF_TYPE: "invalid", CONF_SUBTYPE: "Kitchen Pendants"},
            "value must be one of ['long_press', 'multi_tap', 'press', 'release'] "
            "at 'trigger.type'. Got 'invalid'",
            id="invalid_type",
        ),
        pytest.param(
            {CONF_TYPE: "invalid", CONF_SUBTYPE: "unknown"},
            "value must be one of ['long_press', 'multi_tap', 'press', 'release'] "
            "at 'trigger.type'. Got 'invalid'",
            id="invalid_type_unknown_subtype",
        ),
        pytest.param(
            {CONF_TYPE: "press"},
            "required key not provided at 'trigger.subtype'",
            id="no_subtype",
        ),
    ],
)
async def test_invalid_trigger_config_entry_state(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    async_setup_lutron: Callable[[HomeAssistant], Awaitable[str]],
    config: dict[str, str],
    error: str,
) -> None:
    """Test an invalid trigger is rejected with the bridge loaded or not loaded."""
    config_entry_id = await async_setup_lutron(hass)
    dr_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_BUTTON_DEVICES[1]["serial"]), config_entry_id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: dr_device.id,
                        **config,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {"some": "test_trigger_button_press"},
                    },
                },
            ]
        },
    )

    assert (
        f"Unnamed automation failed to setup triggers and has been disabled: {error}"
    ) in caplog.text
    assert "Error setting up trigger" not in caplog.text
    assert "KeyError" not in caplog.text
