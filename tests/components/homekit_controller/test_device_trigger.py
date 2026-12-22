"""Test homekit_controller stateless triggers."""

from collections.abc import Callable

from aiohomekit.model import Accessory
from aiohomekit.model.characteristics import CharacteristicsTypes
from aiohomekit.model.services import ServicesTypes
import pytest
from pytest_homeassistant.common import async_get_device_automations
from pytest_unordered import unordered

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.homekit_controller.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .common import setup_test_component


def create_remote(accessory: Accessory) -> None:
    """Define characteristics for a button (that is inn a group)."""
    service_label = accessory.add_service(ServicesTypes.SERVICE_LABEL)

    char = service_label.add_char(CharacteristicsTypes.SERVICE_LABEL_NAMESPACE)
    char.value = 1

    for i in range(4):
        button = accessory.add_service(ServicesTypes.STATELESS_PROGRAMMABLE_SWITCH)
        button.linked.append(service_label)

        char = button.add_char(CharacteristicsTypes.INPUT_EVENT)
        char.value = 0
        char.perms = ["pw", "pr", "ev"]

        char = button.add_char(CharacteristicsTypes.NAME)
        char.value = f"Button {i + 1}"

        char = button.add_char(CharacteristicsTypes.SERVICE_LABEL_INDEX)
        char.value = i

    battery = accessory.add_service(ServicesTypes.BATTERY_SERVICE)
    battery.add_char(CharacteristicsTypes.BATTERY_LEVEL)


def create_button(accessory: Accessory) -> None:
    """Define a button (that is not in a group)."""
    button = accessory.add_service(ServicesTypes.STATELESS_PROGRAMMABLE_SWITCH)

    char = button.add_char(CharacteristicsTypes.INPUT_EVENT)
    char.value = 0
    char.perms = ["pw", "pr", "ev"]

    char = button.add_char(CharacteristicsTypes.NAME)
    char.value = "Button 1"

    battery = accessory.add_service(ServicesTypes.BATTERY_SERVICE)
    battery.add_char(CharacteristicsTypes.BATTERY_LEVEL)


def create_doorbell(accessory: Accessory) -> None:
    """Define a button (that is not in a group)."""
    button = accessory.add_service(ServicesTypes.DOORBELL)

    char = button.add_char(CharacteristicsTypes.INPUT_EVENT)
    char.value = 0
    char.perms = ["pw", "pr", "ev"]

    char = button.add_char(CharacteristicsTypes.NAME)
    char.value = "Doorbell"

    battery = accessory.add_service(ServicesTypes.BATTERY_SERVICE)
    battery.add_char(CharacteristicsTypes.BATTERY_LEVEL)


async def test_enumerate_remote(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    get_next_aid: Callable[[], int],
) -> None:
    """Test that remote is correctly enumerated."""
    await setup_test_component(hass, get_next_aid(), create_remote)

    bat_sensor = entity_registry.async_get("sensor.testdevice_battery")
    identify_button = entity_registry.async_get("button.testdevice_identify")

    device = device_registry.async_get(bat_sensor.device_id)

    expected = [
        {
            "device_id": device.id,
            "domain": "sensor",
            "entity_id": bat_sensor.id,
            "platform": "device",
            "type": "battery_level",
            "metadata": {"secondary": True},
        },
        {
            "device_id": device.id,
            "domain": "button",
            "entity_id": identify_button.id,
            "platform": "device",
            "type": "pressed",
            "metadata": {"secondary": True},
        },
    ]

    expected.extend(
        {
            "device_id": device.id,
            "domain": "homekit_controller",
            "platform": "device",
            "type": button,
            "subtype": subtype,
            "metadata": {},
        }
        for button in ("button1", "button2", "button3", "button4")
        for subtype in ("single_press", "double_press", "long_press")
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert triggers == unordered(expected)


async def test_enumerate_button(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    get_next_aid: Callable[[], int],
) -> None:
    """Test that a button is correctly enumerated."""
    await setup_test_component(hass, get_next_aid(), create_button)

    bat_sensor = entity_registry.async_get("sensor.testdevice_battery")
    identify_button = entity_registry.async_get("button.testdevice_identify")

    device = device_registry.async_get(bat_sensor.device_id)

    expected = [
        {
            "device_id": device.id,
            "domain": "sensor",
            "entity_id": bat_sensor.id,
            "platform": "device",
            "type": "battery_level",
            "metadata": {"secondary": True},
        },
        {
            "device_id": device.id,
            "domain": "button",
            "entity_id": identify_button.id,
            "platform": "device",
            "type": "pressed",
            "metadata": {"secondary": True},
        },
    ]

    expected.extend(
        {
            "device_id": device.id,
            "domain": "homekit_controller",
            "platform": "device",
            "type": "button1",
            "subtype": subtype,
            "metadata": {},
        }
        for subtype in ("single_press", "double_press", "long_press")
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert triggers == unordered(expected)


async def test_enumerate_doorbell(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    get_next_aid: Callable[[], int],
) -> None:
    """Test that a button is correctly enumerated."""
    await setup_test_component(hass, get_next_aid(), create_doorbell)

    bat_sensor = entity_registry.async_get("sensor.testdevice_battery")
    identify_button = entity_registry.async_get("button.testdevice_identify")

    device = device_registry.async_get(bat_sensor.device_id)

    expected = [
        {
            "device_id": device.id,
            "domain": "sensor",
            "entity_id": bat_sensor.id,
            "platform": "device",
            "type": "battery_level",
            "metadata": {"secondary": True},
        },
        {
            "device_id": device.id,
            "domain": "button",
            "entity_id": identify_button.id,
            "platform": "device",
            "type": "pressed",
            "metadata": {"secondary": True},
        },
    ]

    expected.extend(
        {
            "device_id": device.id,
            "domain": "homekit_controller",
            "platform": "device",
            "type": "doorbell",
            "subtype": subtype,
            "metadata": {},
        }
        for subtype in ("single_press", "double_press", "long_press")
    )

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device.id
    )
    assert triggers == unordered(expected)


async def test_handle_events(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    get_next_aid: Callable[[], int],
    service_calls: list[ServiceCall],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that events are handled."""
    helper = await setup_test_component(hass, get_next_aid(), create_remote)

    entry = entity_registry.async_get("sensor.testdevice_battery")

    device = device_registry.async_get(entry.device_id)

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "single_press",
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "button1",
                        "subtype": "single_press",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "{{ trigger.platform}} - "
                                "{{ trigger.type }} - {{ trigger.subtype }} - "
                                "{{ trigger.id }}"
                            )
                        },
                    },
                },
                {
                    "alias": "long_press",
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "button2",
                        "subtype": "long_press",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "{{ trigger.platform}} - "
                                "{{ trigger.type }} - {{ trigger.subtype }} - "
                                "{{ trigger.id }}"
                            )
                        },
                    },
                },
            ]
        },
    )

    # Make sure first automation (only) fires for single press
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 0}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "device - button1 - single_press - 0"

    # Make sure a value outside of the HomeKit specification is ignored
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 110}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert "Unhandled error when processing event" not in caplog.text

    # Make sure automation doesn't trigger for long press
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 1}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Make sure automation doesn't trigger for double press
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 2}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Make sure second automation fires for long press
    helper.pairing.testing.update_named_service(
        "Button 2", {CharacteristicsTypes.INPUT_EVENT: 2}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "device - button2 - long_press - 0"

    # Turn the automations off
    await hass.services.async_call(
        "automation",
        "turn_off",
        {"entity_id": "automation.long_press"},
        blocking=True,
    )
    assert len(service_calls) == 3

    await hass.services.async_call(
        "automation",
        "turn_off",
        {"entity_id": "automation.single_press"},
        blocking=True,
    )
    assert len(service_calls) == 4

    # Make sure event no longer fires
    helper.pairing.testing.update_named_service(
        "Button 2", {CharacteristicsTypes.INPUT_EVENT: 2}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 4


async def test_handle_events_late_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    get_next_aid: Callable[[], int],
    service_calls: list[ServiceCall],
) -> None:
    """Test that events are handled when setup happens after startup."""
    helper = await setup_test_component(hass, get_next_aid(), create_remote)

    entry = entity_registry.async_get("sensor.testdevice_battery")

    device = device_registry.async_get(entry.device_id)

    await hass.config_entries.async_unload(helper.config_entry.entry_id)
    await hass.async_block_till_done()
    assert helper.config_entry.state is ConfigEntryState.NOT_LOADED

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": "single_press",
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "button1",
                        "subtype": "single_press",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "{{ trigger.platform}} - "
                                "{{ trigger.type }} - {{ trigger.subtype }} - "
                                "{{ trigger.id }}"
                            )
                        },
                    },
                },
                {
                    "alias": "long_press",
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device.id,
                        "type": "button2",
                        "subtype": "long_press",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "{{ trigger.platform}} - "
                                "{{ trigger.type }} - {{ trigger.subtype }} - "
                                "{{ trigger.id }}"
                            )
                        },
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    await hass.config_entries.async_setup(helper.config_entry.entry_id)
    await hass.async_block_till_done()
    assert helper.config_entry.state is ConfigEntryState.LOADED

    # Make sure first automation (only) fires for single press
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 0}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "device - button1 - single_press - 0"

    # Make sure automation doesn't trigger for a polled None
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: None}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Make sure automation doesn't trigger for long press
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 1}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Make sure automation doesn't trigger for double press
    helper.pairing.testing.update_named_service(
        "Button 1", {CharacteristicsTypes.INPUT_EVENT: 2}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 1

    # Make sure second automation fires for long press
    helper.pairing.testing.update_named_service(
        "Button 2", {CharacteristicsTypes.INPUT_EVENT: 2}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "device - button2 - long_press - 0"

    # Turn the automations off
    await hass.services.async_call(
        "automation",
        "turn_off",
        {"entity_id": "automation.long_press"},
        blocking=True,
    )
    assert len(service_calls) == 3

    await hass.services.async_call(
        "automation",
        "turn_off",
        {"entity_id": "automation.single_press"},
        blocking=True,
    )
    assert len(service_calls) == 4

    # Make sure event no longer fires
    helper.pairing.testing.update_named_service(
        "Button 2", {CharacteristicsTypes.INPUT_EVENT: 2}
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 4
