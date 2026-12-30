"""Test the Z-Wave JS number platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zwave_js_server.const import CommandClass
from zwave_js_server.const.command_class.sound_switch import DEFAULT_VOLUME_PROPERTY
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.zwave_js import DOMAIN
from homeassistant.const import STATE_UNKNOWN, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

NUMBER_ENTITY = "number.thermostat_hvac_valve_control"
VOLUME_NUMBER_ENTITY = "number.indoor_siren_6_default_volume_2"
ZSE43_WAKE_UP_INTERVAL_ENTITY = "number.tilt_shock_xs_sensor_wake_up_interval"
MULTISENSOR_6_WAKE_UP_INTERVAL_ENTITY = "number.multisensor_6_wake_up_interval"


async def test_number(
    hass: HomeAssistant, client, aeotec_radiator_thermostat, integration
) -> None:
    """Test the number entity."""
    node = aeotec_radiator_thermostat
    state = hass.states.get(NUMBER_ENTITY)

    assert state
    assert state.state == "75.0"

    # Test turn on setting value
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": NUMBER_ENTITY, "value": 30},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 4
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "targetValue",
    }
    assert args["value"] == 30.0

    client.async_send_command.reset_mock()

    # Test value update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 4,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 99,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(NUMBER_ENTITY)
    assert state.state == "99.0"


@pytest.fixture(name="no_target_value")
def mock_client_fixture():
    """Mock no target_value."""

    with patch(
        "homeassistant.components.zwave_js.number.ZwaveNumberEntity.get_zwave_value",
        return_value=None,
    ):
        yield


async def test_number_no_target_value(
    hass: HomeAssistant,
    client,
    no_target_value,
    aeotec_radiator_thermostat,
    integration,
) -> None:
    """Test the number entity with no target value."""
    # Test turn on setting value fails
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": NUMBER_ENTITY, "value": 30},
            blocking=True,
        )


async def test_number_writeable(
    hass: HomeAssistant, client, aeotec_radiator_thermostat
) -> None:
    """Test the number entity where current value is writeable."""
    aeotec_radiator_thermostat.values["4-38-0-currentValue"].metadata.data[
        "writeable"
    ] = True
    aeotec_radiator_thermostat.values.pop("4-38-0-targetValue")

    # set up config entry
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Test turn on setting value
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": NUMBER_ENTITY, "value": 30},
        blocking=True,
    )

    # Setup sends get_provisioning_entries and has_device_config_changed first
    assert len(client.async_send_command.call_args_list) == 3
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == 4
    assert args["valueId"] == {
        "commandClass": 38,
        "endpoint": 0,
        "property": "currentValue",
    }
    assert args["value"] == 30.0

    client.async_send_command.reset_mock()


async def test_volume_number(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    aeotec_zw164_siren,
    integration,
) -> None:
    """Test the volume number entity."""
    node = aeotec_zw164_siren
    entity_entry = entity_registry.async_get(VOLUME_NUMBER_ENTITY)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None

    state = hass.states.get(VOLUME_NUMBER_ENTITY)

    assert state
    assert state.state == "1.0"
    assert state.attributes["step"] == 0.01
    assert state.attributes["max"] == 1.0
    assert state.attributes["min"] == 0

    # Test turn on setting value
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": VOLUME_NUMBER_ENTITY, "value": 0.3},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 121,
        "property": "defaultVolume",
    }
    assert args["value"] == 30

    client.async_send_command.reset_mock()

    # Test value update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 4,
            "args": {
                "commandClassName": "Sound Switch",
                "commandClass": 121,
                "endpoint": 2,
                "property": "defaultVolume",
                "newValue": 30,
                "prevValue": 100,
                "propertyName": "defaultVolume",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(VOLUME_NUMBER_ENTITY)
    assert state.state == "0.3"

    # Test null value
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 4,
            "args": {
                "commandClassName": "Sound Switch",
                "commandClass": 121,
                "endpoint": 2,
                "property": "defaultVolume",
                "newValue": None,
                "prevValue": 30,
                "propertyName": "defaultVolume",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(VOLUME_NUMBER_ENTITY)
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("value_id_suffix", "entity_id"),
    [
        pytest.param("0-1", "number.keypad_v2_0_default_multilevel", id="key_1"),
        pytest.param("0-3", None, id="key_3"),
        pytest.param("0-4", None, id="key_4"),
        pytest.param("0-5", None, id="key_5"),
        pytest.param("0-9", "number.keypad_v2_0_default_sound_level", id="key_9"),
    ],
)
async def test_indicator_number_discovery(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    ring_keypad: Node,
    integration: MockConfigEntry,
    value_id_suffix: str,
    entity_id: str | None,
) -> None:
    """Test Indicator CC numbers are created for all property keys except 3 to 5."""
    unique_id = (
        f"{client.driver.controller.home_id}.{ring_keypad.node_id}"
        f"-{CommandClass.INDICATOR}-0-{value_id_suffix}"
    )
    assert (
        entity_registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, unique_id)
        == entity_id
    )


@pytest.mark.parametrize(
    ("endpoint", "entity_id"),
    [
        pytest.param(1, "number.indoor_siren_6_default_volume", id="endpoint_1"),
        pytest.param(2, None, id="endpoint_2_no_tone_id"),
        pytest.param(8, "number.indoor_siren_6_default_volume_8", id="endpoint_8"),
    ],
)
async def test_volume_number_requires_tone_id(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    aeotec_zw164_siren_no_tone_id_endpoint_2: Node,
    integration: MockConfigEntry,
    endpoint: int,
    entity_id: str | None,
) -> None:
    """Test a default volume number is only created on endpoints with a tone ID value."""
    unique_id = (
        f"{client.driver.controller.home_id}"
        f".{aeotec_zw164_siren_no_tone_id_endpoint_2.node_id}"
        f"-{CommandClass.SOUND_SWITCH}-{endpoint}-{DEFAULT_VOLUME_PROPERTY}"
    )
    assert (
        entity_registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, unique_id)
        == entity_id
    )


async def test_config_parameter_number(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000,
    integration,
) -> None:
    """Test config parameter number is created."""
    number_entity_id = "number.adc_t3000_heat_staging_delay"
    number_with_states_entity_id = "number.adc_t3000_calibration_temperature"
    for entity_id in (number_entity_id, number_with_states_entity_id):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry
        assert entity_entry.disabled
        assert entity_entry.entity_category == EntityCategory.CONFIG

    for entity_id in (number_entity_id, number_with_states_entity_id):
        updated_entry = entity_registry.async_update_entity(entity_id, disabled_by=None)
        assert updated_entry != entity_entry
        assert updated_entry.disabled is False

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(number_entity_id)
    assert state
    assert state.state == "30.0"
    assert "reserved_values" not in state.attributes

    state = hass.states.get(number_with_states_entity_id)
    assert state
    assert state.state == "0.0"
    assert "reserved_values" in state.attributes
    assert state.attributes["reserved_values"] == {-1: "Disabled"}


@pytest.mark.usefixtures("zooz_zse43", "integration")
async def test_wake_up_interval_number_disabled_by_default(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the wake-up interval number is a config entity disabled by default."""
    entity_entry = entity_registry.async_get(ZSE43_WAKE_UP_INTERVAL_ENTITY)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.CONFIG
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.translation_key == "wake_up_interval"


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "zooz_zse43", "integration"
)
async def test_wake_up_interval_number(hass: HomeAssistant) -> None:
    """Test the wake-up interval number takes its range from the allowed values."""
    state = hass.states.get(ZSE43_WAKE_UP_INTERVAL_ENTITY)
    assert state
    assert state.state == "21600.0"
    assert state.attributes == {
        "device_class": "duration",
        "friendly_name": "Tilt Shock XS Sensor Wake-up interval",
        "min": 0.0,
        "max": 86400.0,
        "mode": "box",
        "step": 60.0,
        "unit_of_measurement": "s",
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "value",
    [
        pytest.param(0, id="disabled"),
        pytest.param(3600, id="range_start"),
        pytest.param(3660, id="range_step"),
        pytest.param(86400, id="range_end"),
    ],
)
async def test_set_wake_up_interval(
    hass: HomeAssistant,
    client: MagicMock,
    zooz_zse43: Node,
    integration: MockConfigEntry,
    value: int,
) -> None:
    """Test setting a wake-up interval the device allows."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {"entity_id": ZSE43_WAKE_UP_INTERVAL_ENTITY, "value": value},
        blocking=True,
    )

    # The node is asleep, so the command is queued without waiting for a result
    assert len(client.async_send_command_no_wait.call_args_list) == 1
    assert client.async_send_command_no_wait.call_args[0][0] == {
        "command": "node.set_value",
        "nodeId": zooz_zse43.node_id,
        "valueId": {
            "commandClass": CommandClass.WAKE_UP,
            "endpoint": 0,
            "property": "wakeUpInterval",
        },
        "value": value,
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_wake_up_interval_in_hours(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    zooz_zse43: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a wake-up interval set in hours is sent as whole seconds."""
    entity_registry.async_update_entity_options(
        ZSE43_WAKE_UP_INTERVAL_ENTITY,
        NUMBER_DOMAIN,
        {"unit_of_measurement": UnitOfTime.HOURS},
    )
    await hass.async_block_till_done()

    # 1.1 h converts to 3960.0000000000005 s
    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {"entity_id": ZSE43_WAKE_UP_INTERVAL_ENTITY, "value": 1.1},
        blocking=True,
    )

    # The node is asleep, so the command is queued without waiting for a result
    assert len(client.async_send_command_no_wait.call_args_list) == 1
    assert client.async_send_command_no_wait.call_args[0][0] == {
        "command": "node.set_value",
        "nodeId": zooz_zse43.node_id,
        "valueId": {
            "commandClass": CommandClass.WAKE_UP,
            "endpoint": 0,
            "property": "wakeUpInterval",
        },
        "value": 3960,
    }


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "zooz_zse43", "integration"
)
@pytest.mark.parametrize(
    "value",
    [
        # Below the allowed range, and not the single allowed value 0
        pytest.param(60, id="below_range"),
        # Inside the range, but between two 60 second steps
        pytest.param(3601, id="between_steps"),
        pytest.param(3600.5, id="not_integer"),
        # Too far from a whole second to be unit conversion noise
        pytest.param(21600.00001, id="near_integer"),
    ],
)
async def test_set_wake_up_interval_not_allowed(
    hass: HomeAssistant, client: MagicMock, value: float
) -> None:
    """Test a wake-up interval the device doesn't allow is rejected."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            "set_value",
            {"entity_id": ZSE43_WAKE_UP_INTERVAL_ENTITY, "value": value},
            blocking=True,
        )

    assert err.value.translation_key == "invalid_wake_up_interval"
    assert client.async_send_command.call_count == 0
    assert client.async_send_command_no_wait.call_count == 0


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_wake_up_interval_number_without_allowed_values(
    hass: HomeAssistant,
    client: MagicMock,
    multisensor_6: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the wake-up interval number when the metadata has no allowed values."""
    # This older metadata has no allowed values, only min and max (and a legacy
    # `steps` that the library doesn't expose), so any whole number between min
    # and max is accepted
    assert multisensor_6.values["52-132-0-wakeUpInterval"].metadata.allowed is None
    state = hass.states.get(MULTISENSOR_6_WAKE_UP_INTERVAL_ENTITY)
    assert state
    assert state.attributes["min"] == 240.0
    assert state.attributes["max"] == 3600.0
    assert state.attributes["step"] == 1.0

    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {"entity_id": MULTISENSOR_6_WAKE_UP_INTERVAL_ENTITY, "value": 241},
        blocking=True,
    )

    # The node is asleep, so the command is queued without waiting for a result
    assert len(client.async_send_command_no_wait.call_args_list) == 1
    assert client.async_send_command_no_wait.call_args[0][0] == {
        "command": "node.set_value",
        "nodeId": multisensor_6.node_id,
        "valueId": {
            "commandClass": CommandClass.WAKE_UP,
            "endpoint": 0,
            "property": "wakeUpInterval",
        },
        "value": 241,
    }
