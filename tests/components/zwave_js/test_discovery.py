"""Test entity discovery for device-specific schemas for the Z-Wave JS integration."""

from collections import defaultdict
import copy
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zwave_js_server.const import CommandClass
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node
from zwave_js_server.model.value import MetaDataType

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN, CoverDeviceClass
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.light import ColorMode, LightEntityCapabilityAttribute
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.zwave_js.binary_sensor import (
    ZWaveNotificationBinarySensor,
)
from homeassistant.components.zwave_js.button import ZWaveNotificationIdleButton
from homeassistant.components.zwave_js.const import DOMAIN
from homeassistant.components.zwave_js.discovery import (
    FirmwareVersionRange,
    ZWaveDiscoverySchema,
    ZWaveValueDiscoverySchema,
    async_discover_single_value,
    check_value,
)
from homeassistant.components.zwave_js.discovery_data_template import (
    DynamicCurrentTempClimateDataTemplate,
)
from homeassistant.components.zwave_js.helpers import get_device_id
from homeassistant.components.zwave_js.sensor import NewZWaveNotificationSensor
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY, ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util


async def test_aeon_smart_switch_6_state(
    hass: HomeAssistant, client, aeon_smart_switch_6, integration
) -> None:
    """Test that Smart Switch 6 has a meter reset button."""
    state = hass.states.get("button.smart_switch_6_reset_accumulated_values")
    assert state


async def test_iblinds_v2(hass: HomeAssistant, client, iblinds_v2, integration) -> None:
    """Test that an iBlinds v2.0 multilevel switch value is discovered as a cover."""
    node = iblinds_v2
    assert node.device_class.specific.label == "Unused"

    state = hass.states.get("light.window_blind_controller")
    assert not state

    state = hass.states.get("cover.window_blind_controller")
    assert state


async def test_touchwand_glass9(
    hass: HomeAssistant,
    client: MagicMock,
    touchwand_glass9: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a touchwand_glass9 is discovered as a cover."""
    node = touchwand_glass9
    node_device_class = node.device_class
    assert node_device_class
    assert node_device_class.specific.label == "Unused"

    assert not hass.states.async_entity_ids_count("light")
    assert hass.states.async_entity_ids_count("cover") == 3
    state = hass.states.get("cover.gp9")
    assert state


async def test_zvidar_state(hass: HomeAssistant, client, zvidar, integration) -> None:
    """Test that an ZVIDAR Z-CM-V01 multilevel switch value is discovered as a cover."""
    node = zvidar
    assert node.device_class.specific.label == "Unused"

    state = hass.states.get("light.window_blind_controller")
    assert not state

    state = hass.states.get("cover.window_blind_controller")
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.SHADE


async def test_simon_io_700_roller_blind(
    hass: HomeAssistant,
    client: MagicMock,
    simon_io_700_roller_blind: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that Simon IO 700 roller blind multilevel switch value is discovered as a cover."""
    node = simon_io_700_roller_blind
    assert node.device_class.specific.label == "Unused"

    state = hass.states.get("light.simon_io_700_roller_blind")
    assert not state

    state = hass.states.get("cover.simon_io_700_roller_blind")
    assert state
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == CoverDeviceClass.SHUTTER
    )


async def test_ge_12730(hass: HomeAssistant, client, ge_12730, integration) -> None:
    """Test GE 12730 Fan Controller v2.0 multilevel switch is discovered as a fan."""
    node = ge_12730
    assert node.device_class.specific.label == "Multilevel Power Switch"

    state = hass.states.get("light.in_wall_smart_fan_control")
    assert not state

    state = hass.states.get("fan.in_wall_smart_fan_control")
    assert state


async def test_enbrighten_58446_zwa4013(
    hass: HomeAssistant, client, enbrighten_58446_zwa4013, integration
) -> None:
    """Test GE 12730 Fan Controller v2.0 multilevel switch is discovered as a fan."""
    node = enbrighten_58446_zwa4013
    assert node.device_class.specific.label == "Multilevel Power Switch"

    state = hass.states.get("light.zwa4013_fan")
    assert not state

    state = hass.states.get("fan.zwa4013_fan")
    assert state


async def test_inovelli_lzw36(
    hass: HomeAssistant, client, inovelli_lzw36, integration
) -> None:
    """Test LZW36 Fan Controller multilevel switch endpoint 2 is discovered as a fan."""
    node = inovelli_lzw36
    assert node.device_class.specific.label == "Unused"

    state = hass.states.get("light.family_room_combo")
    assert state.state == "off"

    state = hass.states.get("fan.family_room_combo_2")
    assert state


async def test_leviton_vrf01(
    hass: HomeAssistant, client, leviton_vrf01, integration
) -> None:
    """Test Leviton VRF01 multilevel switch is discovered as a fan, not a light."""
    node = leviton_vrf01
    assert node.device_class.specific.label == "Multilevel Scene Switch"

    assert hass.states.get("fan.fan")
    assert not hass.states.get("light.fan")


@pytest.mark.parametrize(
    ("endpoint", "entity_id"),
    [
        (1, "switch.in_wall_dual_relay_switch"),
        (2, "switch.in_wall_dual_relay_switch_2"),
    ],
)
async def test_vision_security_zl7432(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    vision_security_zl7432: Node,
    integration: MockConfigEntry,
    endpoint: int,
    entity_id: str,
) -> None:
    """Test Vision Security ZL7432 is caught by the device specific discovery."""
    unique_id = (
        f"{client.driver.controller.home_id}.{vision_security_zl7432.node_id}"
        f"-{CommandClass.SWITCH_BINARY}-{endpoint}-currentValue"
    )
    assert (
        entity_registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, unique_id)
        == entity_id
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True


async def test_lock_popp_electric_strike_lock_control(
    hass: HomeAssistant, client, lock_popp_electric_strike_lock_control, integration
) -> None:
    """Test that the Popp Electric Strike Lock Control gets discovered correctly."""
    assert hass.states.get("lock.node_62") is not None
    assert (
        hass.states.get("binary_sensor.node_62_the_current_status_of_the_door")
        is not None
    )
    assert hass.states.get("select.node_62_current_lock_mode") is not None


async def test_fortrez_ssa2_siren(
    hass: HomeAssistant,
    client: MagicMock,
    fortrezz_ssa2_siren: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Fortrezz SSA2 siren gets discovered correctly."""
    assert hass.states.get("select.siren_and_strobe_alarm") is not None


async def test_fortrez_ssa3_siren(
    hass: HomeAssistant, client, fortrezz_ssa3_siren, integration
) -> None:
    """Test Fortrezz SSA3 siren gets discovered correctly."""
    assert hass.states.get("select.siren_and_strobe_alarm") is not None


@pytest.mark.parametrize(
    ("node_state_fixture", "platform_domain"),
    [
        pytest.param("jasco_14314_state", FAN_DOMAIN, id="fan_value_mapping"),
        pytest.param("fortrezz_ssa3_siren_state", SELECT_DOMAIN, id="siren_select"),
    ],
)
async def test_device_specific_schema_wins_over_generic_cover(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    node_state_fixture: str,
    platform_domain: str,
) -> None:
    """Test device specific fans and selects with a motor control device class."""
    node_state: dict[str, Any] = request.getfixturevalue(node_state_fixture)
    node_state["deviceClass"]["specific"] = {"key": 7, "label": "Motor Control Class C"}
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    unique_id = (
        f"{client.driver.controller.home_id}.{node.node_id}-"
        f"{CommandClass.SWITCH_MULTILEVEL}-0-currentValue"
    )
    assert entity_registry.async_get_entity_id(platform_domain, DOMAIN, unique_id)
    assert not entity_registry.async_get_entity_id(COVER_DOMAIN, DOMAIN, unique_id)


@pytest.mark.parametrize(
    (
        "node_state_fixture",
        "endpoint_device_class",
        "platform_domain",
        "losing_domain",
    ),
    [
        pytest.param(
            "chain_actuator_zws12_state",
            {"specific": {"key": 8, "label": "Fan Switch"}},
            COVER_DOMAIN,
            FAN_DOMAIN,
            id="generic_cover_over_generic_fan",
        ),
        pytest.param(
            "fortrezz_ssa3_siren_state",
            {"specific": {"key": 8, "label": "Fan Switch"}},
            SELECT_DOMAIN,
            FAN_DOMAIN,
            id="siren_select_over_generic_fan",
        ),
        pytest.param(
            "chain_actuator_zws12_state",
            {"generic": {"key": 8, "label": "Thermostat"}},
            COVER_DOMAIN,
            NUMBER_DOMAIN,
            id="generic_cover_over_valve_control",
        ),
        pytest.param(
            "fan_generic_state",
            {"generic": {"key": 8, "label": "Thermostat"}},
            FAN_DOMAIN,
            NUMBER_DOMAIN,
            id="generic_fan_over_valve_control",
        ),
    ],
)
async def test_schema_wins_over_generic_schema(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    node_state_fixture: str,
    endpoint_device_class: dict[str, Any],
    platform_domain: str,
    losing_domain: str,
) -> None:
    """Test values that also match a generic schema by the endpoint device class."""
    node_state: dict[str, Any] = request.getfixturevalue(node_state_fixture)
    node_state["endpoints"][0]["deviceClass"] = {
        **node_state["deviceClass"],
        **endpoint_device_class,
    }
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    unique_id = (
        f"{client.driver.controller.home_id}.{node.node_id}-"
        f"{CommandClass.SWITCH_MULTILEVEL}-0-currentValue"
    )
    assert entity_registry.async_get_entity_id(platform_domain, DOMAIN, unique_id)
    assert not entity_registry.async_get_entity_id(losing_domain, DOMAIN, unique_id)


async def test_firmware_version_range_exception(hass: HomeAssistant) -> None:
    """Test FirmwareVersionRange exception."""
    with pytest.raises(ValueError):
        ZWaveDiscoverySchema(
            "test",
            ZWaveValueDiscoverySchema(command_class=1),
            firmware_version_range=FirmwareVersionRange(),
        )


async def test_dynamic_climate_data_discovery_template_failure(
    hass: HomeAssistant, multisensor_6
) -> None:
    """Test that initing a DynamicCurrentTempClimateDataTemplate with no data raises."""
    node = multisensor_6
    with pytest.raises(ValueError):
        DynamicCurrentTempClimateDataTemplate().resolve_data(
            node.values[f"{node.node_id}-49-0-Ultraviolet"]
        )


async def test_merten_507801(
    hass: HomeAssistant, client, merten_507801, integration
) -> None:
    """Test that Merten 507801 multilevel switch value is discovered as a cover."""
    node = merten_507801
    assert node.device_class.specific.label == "Unused"

    state = hass.states.get("light.connect_roller_shutter")
    assert not state

    state = hass.states.get("cover.connect_roller_shutter")
    assert state
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == CoverDeviceClass.SHUTTER
    )


async def test_shelly_001p10_suppressed_endpoint(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    client,
    shelly_qnsh_001P10_shutter: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that Shelly 001P10 endpoint 2 is suppressed (no entity created at all).

    Endpoint 2 covers the same shutter as endpoint 1 and has no practical function.
    The discovery schema suppresses it completely so it doesn't produce even a
    disabled entity, and endpoint 1 therefore has no collision partner, so the
    shutter cover stays on the main node device rather than on a child device.
    """
    node = shelly_qnsh_001P10_shutter

    # Endpoint 2 is suppressed, so the node exposes exactly one cover entity (endpoint 1)
    # and no second, disabled or hidden, endpoint-2 cover.
    cover_entries = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
        if entry.domain == Platform.COVER
    ]
    assert [entry.entity_id for entry in cover_entries] == ["cover.wave_shutter"]
    assert hass.states.get("cover.wave_shutter")

    # With no collision partner, the shutter cover stays on the main node device rather
    # than on an endpoint child device.
    node_device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert node_device is not None
    assert not dr.async_entries_for_parent_device(device_registry, node_device.id)
    assert cover_entries[0].device_id == node_device.id


async def test_merten_507801_disabled_enitites(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    merten_507801,
    integration,
) -> None:
    """Test that Merten 507801 entities created by endpoint 2 are disabled."""
    entity_ids = [
        "cover.connect_roller_shutter_2",
        "select.connect_roller_shutter_local_protection_state_2",
        "select.connect_roller_shutter_rf_protection_state_2",
    ]
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state is None
        entry = entity_registry.async_get(entity_id)
        assert entry
        assert entry.disabled
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

        # Test enabling entity
        updated_entry = entity_registry.async_update_entity(
            entry.entity_id, disabled_by=None
        )
        assert updated_entry != entry
        assert updated_entry.disabled is False


@pytest.mark.parametrize("platforms", [[Platform.BUTTON, Platform.NUMBER]])
async def test_zooz_zen72(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    switch_zooz_zen72: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that Zooz ZEN72 Indicators are discovered as number entities."""
    entity_id = "number.z_wave_plus_700_series_dimmer_switch_indicator_value"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category == EntityCategory.CONFIG
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None  # disabled by default
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()
    client.async_send_command.reset_mock()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes["min"] == 0
    assert state.attributes["max"] == 255

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity_id,
            NumberServiceArgument.VALUE: 5,
        },
        blocking=True,
    )
    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == switch_zooz_zen72.node_id
    assert args["valueId"] == {
        "commandClass": 135,
        "endpoint": 0,
        "property": "value",
    }
    assert args["value"] == 5

    client.async_send_command.reset_mock()

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": switch_zooz_zen72.node_id,
            "args": {
                "commandClassName": "Indicator",
                "commandClass": 135,
                "endpoint": 0,
                "property": "value",
                "newValue": 5,
                "prevValue": 0,
                "propertyName": "value",
            },
        },
    )
    switch_zooz_zen72.receive_event(event)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "5.0"

    entity_id = "button.z_wave_plus_700_series_dimmer_switch_identify"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category == EntityCategory.CONFIG
    assert entity_entry.disabled_by is None
    assert hass.states.get(entity_id) is not None
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == switch_zooz_zen72.node_id
    assert args["valueId"] == {
        "commandClass": 135,
        "endpoint": 0,
        "property": "identify",
    }
    assert args["value"] is True


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SWITCH]])
async def test_indicator_test(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    indicator_test: Node,
    integration: MockConfigEntry,
) -> None:
    """Test that Indicators are discovered properly.

    This test covers indicators that we don't already have device fixtures for.
    """
    binary_sensor_entity_id = "binary_sensor.this_is_a_fake_device_binary_sensor"
    switch_entity_id = "switch.this_is_a_fake_device_switch"

    entity_id = binary_sensor_entity_id
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category == EntityCategory.DIAGNOSTIC
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None  # disabled by default
    entity_registry.async_update_entity(entity_id, disabled_by=None)

    entity_id = switch_entity_id
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category == EntityCategory.CONFIG
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None  # disabled by default
    entity_registry.async_update_entity(entity_id, disabled_by=None)

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()
    client.async_send_command.reset_mock()

    entity_id = binary_sensor_entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    entity_id = switch_entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == indicator_test.node_id
    assert args["valueId"] == {
        "commandClass": 135,
        "endpoint": 0,
        "property": "Test",
        "propertyKey": "Switch",
    }
    assert args["value"] is True

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert client.async_send_command.call_count == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == indicator_test.node_id
    assert args["valueId"] == {
        "commandClass": 135,
        "endpoint": 0,
        "property": "Test",
        "propertyKey": "Switch",
    }
    assert args["value"] is False


async def test_light_device_class_is_null(
    hass: HomeAssistant, client, light_device_class_is_null, integration
) -> None:
    """Test Multilevel Switch CC with null device class is a light.

    Tied to #117121.
    """
    node = light_device_class_is_null
    assert node.device_class is None
    assert hass.states.get("light.bar_display_cases")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rediscovery(
    hass: HomeAssistant,
    siren_neo_coolcam: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that we don't rediscover known values."""
    node = siren_neo_coolcam
    entity_id = "select.siren_alarm_doorbell_sound_selection"
    state = hass.states.get(entity_id)

    assert state
    assert state.state == "Beep"

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 36,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 6,
                "newValue": 9,
                "prevValue": 10,
                "propertyName": "Doorbell Sound Selection",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "Beep Beep"
    assert "Platform zwave_js does not generate unique IDs" not in caplog.text


async def test_aeotec_smart_switch_7(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Smart Switch 7 discovery."""
    state = hass.states.get("light.smart_switch_7")
    assert state
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.HS,
    ]

    state = hass.states.get("switch.smart_switch_7")
    assert state

    state = hass.states.get("button.smart_switch_7_reset_accumulated_values")
    assert state
    entity_entry = entity_registry.async_get(state.entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.CONFIG


@pytest.mark.parametrize(
    ("value_id", "expected_infos"),
    [
        pytest.param(
            "9-113-0-System-Hardware status",
            [
                (Platform.BINARY_SENSOR, ZWaveNotificationBinarySensor),
                (Platform.BINARY_SENSOR, ZWaveNotificationBinarySensor),
                (Platform.BUTTON, ZWaveNotificationIdleButton),
            ],
            id="binary_sensor_value",
        ),
        pytest.param(
            "9-113-0-Power Management-Mains status",
            [
                (Platform.BINARY_SENSOR, ZWaveNotificationBinarySensor),
                (Platform.BINARY_SENSOR, ZWaveNotificationBinarySensor),
                (Platform.SENSOR, NewZWaveNotificationSensor),
            ],
            id="one_state",
        ),
    ],
)
async def test_notification_value_sensor_discovery(
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
    value_id: str,
    expected_infos: list[tuple[Platform, type]],
) -> None:
    """Test a notification value exposed as binary sensors isn't a sensor."""
    node = aeotec_smart_switch_7_notification_sensors
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert device

    discovery_infos = async_discover_single_value(
        value=node.values[value_id],
        device=device,
        discovered_value_ids=defaultdict(set),
    )

    assert [
        (info.platform, info.entity_class) for info in discovery_infos
    ] == expected_infos


@pytest.fixture(name="config_parameter_node")
def config_parameter_node_fixture(
    client: MagicMock, hank_binary_switch_state: dict[str, Any], metadata: MetaDataType
) -> Node:
    """Mock a node with a configuration parameter with the given metadata."""
    state = copy.deepcopy(hank_binary_switch_state)
    state["values"].append(
        {
            "commandClass": CommandClass.CONFIGURATION,
            "commandClassName": "Configuration",
            "endpoint": 0,
            "property": 200,
            "propertyName": "Test parameter",
            "metadata": {"type": "number", **metadata},
            "value": 1,
        }
    )
    node = Node(client, state)
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("metadata", "entity_id", "expected_category", "expected_state"),
    [
        pytest.param(
            {
                "readable": True,
                "writeable": True,
                "min": 0,
                "max": 2,
                "states": {"0": "Off", "1": "Low", "2": "High"},
                "allowManualEntry": False,
            },
            "select.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.CONFIG,
            "Low",
            id="writeable_enumerated",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": True,
                "min": 0,
                "max": 99,
                "allowManualEntry": False,
            },
            "number.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.CONFIG,
            "1.0",
            id="writeable_range",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": True,
                "min": 0,
                "max": 99,
                "states": {"0": "Disabled"},
                "allowManualEntry": True,
            },
            "number.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.CONFIG,
            "1.0",
            id="writeable_manual_entry",
        ),
        pytest.param(
            {"readable": True, "writeable": True, "min": 0, "max": 1},
            "switch.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.CONFIG,
            STATE_ON,
            id="writeable_boolean",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": False,
                "min": 0,
                "max": 2,
                "states": {"0": "Off", "1": "Low", "2": "High"},
                "allowManualEntry": False,
            },
            "sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            "Low",
            id="read_only_enumerated",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": False,
                "min": 0,
                "max": 99,
                "allowManualEntry": False,
            },
            "sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            "1",
            id="read_only_range",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": False,
                "min": 0,
                "max": 99,
                "allowManualEntry": True,
            },
            "sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            "1",
            id="read_only_manual_entry",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": False,
                "min": 0,
                "max": 0,
            },
            "sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            "1",
            id="read_only_undefined",
        ),
        pytest.param(
            {
                "readable": True,
                "writeable": False,
                "min": 0,
                "max": 1,
            },
            "binary_sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            STATE_ON,
            id="read_only_boolean",
        ),
        pytest.param(
            {
                "readable": True,
                "min": 0,
                "max": 99,
                "allowManualEntry": False,
            },
            "sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            "1",
            id="range_without_writeable",
        ),
        pytest.param(
            {
                "readable": True,
                "min": 0,
                "max": 1,
            },
            "binary_sensor.smart_plug_with_two_usb_ports_test_parameter",
            EntityCategory.DIAGNOSTIC,
            STATE_ON,
            id="boolean_without_writeable",
        ),
    ],
)
async def test_config_parameter_discovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_parameter_node: Node,
    integration: MockConfigEntry,
    entity_id: str,
    expected_category: EntityCategory,
    expected_state: str,
) -> None:
    """Test the entity created for a configuration parameter."""
    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.unique_id == (
        f"{client.driver.controller.home_id}.{config_parameter_node.node_id}-112-0-200"
    )
    assert entry.entity_category is expected_category
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param(
            {"readable": True, "writeable": True, "min": 0, "max": 0},
            id="writeable_undefined",
        ),
        pytest.param(
            {"readable": False, "writeable": True, "min": 0, "max": 1},
            id="write_only_boolean",
        ),
        pytest.param(
            {
                "readable": False,
                "writeable": True,
                "min": 0,
                "max": 99,
                "allowManualEntry": True,
            },
            id="write_only_manual_entry",
        ),
        pytest.param(
            {
                "readable": False,
                "writeable": True,
                "min": 0,
                "max": 2,
                "states": {"0": "Off", "1": "Low", "2": "High"},
                "allowManualEntry": False,
            },
            id="write_only_enumerated",
        ),
        pytest.param(
            {"readable": False, "writeable": False, "min": 0, "max": 1},
            id="inaccessible_boolean",
        ),
        pytest.param(
            {"readable": False, "writeable": False, "min": 0, "max": 99},
            id="inaccessible_range",
        ),
    ],
)
async def test_config_parameter_no_entity(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_parameter_node: Node,
    integration: MockConfigEntry,
) -> None:
    """Test configuration parameters that must not get an entity."""
    unique_id = (
        f"{client.driver.controller.home_id}.{config_parameter_node.node_id}-112-0-200"
    )
    assert not entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, unique_id
    )
    assert not entity_registry.async_get_entity_id(Platform.NUMBER, DOMAIN, unique_id)
    assert not entity_registry.async_get_entity_id(Platform.SELECT, DOMAIN, unique_id)
    assert not entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
    assert not entity_registry.async_get_entity_id(Platform.SWITCH, DOMAIN, unique_id)


@pytest.mark.parametrize(
    "metadata",
    [{"readable": True, "writeable": False, "min": 0, "max": 99, "unit": "mV"}],
)
async def test_config_parameter_sensor_unit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_parameter_node: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the unit of a read-only configuration parameter sensor."""
    entity_id = "sensor.smart_plug_with_two_usb_ports_test_parameter"
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "1"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "mV"


async def test_nabu_casa_zwa2(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    nabu_casa_zwa2: Node,
    integration: MockConfigEntry,
) -> None:
    """Test ZWA-2 discovery."""
    state = hass.states.get("light.home_assistant_connect_zwa_2_led")
    assert state, "The LED indicator should be enabled by default"

    entry = entity_registry.async_get(state.entity_id)
    assert entry, "Entity for the LED indicator not found"

    assert entry.capabilities.get(
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ) == [
        ColorMode.ONOFF,
    ], "The LED indicator should be an ON/OFF light"

    assert not entry.disabled, "The entity should be enabled by default"

    assert entry.entity_category is EntityCategory.CONFIG, (
        "The LED indicator should be configuration"
    )

    # Test that the entity name is properly set to "LED"
    assert entry.original_name == "LED", (
        "The LED entity should have the original name 'LED'"
    )
    assert state.attributes["friendly_name"] == "Home Assistant Connect ZWA-2 LED", (
        "The LED should have the correct friendly name"
    )


def _make_mock_value(cc_specific: dict | None = None) -> MagicMock:
    """Create a base mock ZwaveValue for check_value tests."""
    value = MagicMock()
    value.command_class = 49
    value.endpoint = 0
    value.property_ = "Air temperature"
    value.property_name = "Air temperature"
    value.property_key = None
    value.metadata.type = "number"
    value.metadata.readable = True
    value.metadata.writeable = False
    value.metadata.states = None
    value.metadata.cc_specific = cc_specific
    value.metadata.stateful = None
    value.value = 9
    return value


def test_check_value_all_available_cc_specific_match() -> None:
    """Test check_value matches when all cc_specific key/value pairs are present."""
    schema = ZWaveValueDiscoverySchema(
        command_class={49},
        all_available_cc_specific={("scale", 0), ("sensorType", 1)},
    )
    value = _make_mock_value({"scale": 0, "sensorType": 1})
    assert check_value(value, schema) is True


def test_check_value_all_available_cc_specific_partial_match() -> None:
    """Test check_value fails when not all cc_specific key/value pairs match."""
    schema = ZWaveValueDiscoverySchema(
        command_class={49},
        all_available_cc_specific={("scale", 0), ("sensorType", 1)},
    )
    value = _make_mock_value({"scale": 0, "sensorType": 5})
    assert check_value(value, schema) is False


def test_check_value_all_available_cc_specific_none() -> None:
    """Test check_value fails when cc_specific is None and all_available is set."""
    schema = ZWaveValueDiscoverySchema(
        command_class={49},
        all_available_cc_specific={("scale", 0)},
    )
    value = _make_mock_value()
    assert check_value(value, schema) is False


def test_check_value_any_available_cc_specific_match() -> None:
    """Test check_value matches when any cc_specific key/value pair is present."""
    schema = ZWaveValueDiscoverySchema(
        command_class={49},
        any_available_cc_specific={("sensorType", 1), ("sensorType", 3)},
    )
    value = _make_mock_value({"sensorType": 1, "scale": 0})
    assert check_value(value, schema) is True


def test_check_value_any_available_cc_specific_no_match() -> None:
    """Test check_value fails when no cc_specific key/value pair matches."""
    schema = ZWaveValueDiscoverySchema(
        command_class={49},
        any_available_cc_specific={("sensorType", 1), ("sensorType", 3)},
    )
    value = _make_mock_value({"sensorType": 5, "scale": 0})
    assert check_value(value, schema) is False


def test_check_value_any_available_cc_specific_none() -> None:
    """Test check_value fails when cc_specific is None and any_available is set."""
    schema = ZWaveValueDiscoverySchema(
        command_class={49},
        any_available_cc_specific={("sensorType", 1)},
    )
    value = _make_mock_value()
    assert check_value(value, schema) is False


async def test_nabu_casa_zwa2_legacy(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    nabu_casa_zwa2_legacy: Node,
    integration: MockConfigEntry,
) -> None:
    """Test ZWA-2 discovery with legacy firmware."""
    state = hass.states.get("light.home_assistant_connect_zwa_2_led")
    assert state, "The LED indicator should be enabled by default"

    entry = entity_registry.async_get(state.entity_id)
    assert entry, "Entity for the LED indicator not found"

    assert entry.capabilities.get(
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
    ) == [
        ColorMode.HS,
    ], "The LED indicator should be a color light"

    assert not entry.disabled, "The entity should be enabled by default"

    assert entry.entity_category is EntityCategory.CONFIG, (
        "The LED indicator should be configuration"
    )

    # Test that the entity name is properly set to "LED"
    assert entry.original_name == "LED", (
        "The LED entity should have the original name 'LED'"
    )
    assert state.attributes["friendly_name"] == "Home Assistant Connect ZWA-2 LED", (
        "The LED should have the correct friendly name"
    )


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.LIGHT]])
async def test_fibaro_fgms001_unknown_firmware_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    fibaro_fgms001_unknown_firmware: Node,
    integration: MockConfigEntry,
) -> None:
    """Test setup completes when an FGMS001 node has no firmware version.

    Regression test for a crash where comparing AwesomeVersion(None) to a
    schema's firmware_version_range raised AwesomeVersionCompareException
    and aborted setup of the whole config entry.
    """
    assert integration.state is ConfigEntryState.LOADED

    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, fibaro_fgms001_unknown_firmware),
        integration.entry_id,
    )
    assert device is not None

    entries = er.async_entries_for_device(
        entity_registry, device.id, include_disabled_entities=True
    )
    motion_entries = [
        entry
        for entry in entries
        if entry.domain == BINARY_SENSOR_DOMAIN
        and entry.original_device_class == BinarySensorDeviceClass.MOTION
    ]
    assert motion_entries == []


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.LIGHT]])
async def test_fibaro_fgms001_v2_8_motion_discovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    fibaro_fgms001_v2_8: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the Fibaro FGMS001 on firmware 2.8 is discovered as a motion sensor.

    The device exposes its motion state via the Sensor Binary CC under the
    "Any" sensor type. Without the device-specific discovery override the
    value would either fall through to the disabled legacy boolean schema
    or be misclassified, so we assert that exactly one binary_sensor entity
    with device_class=motion is created and no light entity exists.
    """
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, fibaro_fgms001_v2_8), integration.entry_id
    )
    assert device is not None

    entries = er.async_entries_for_device(
        entity_registry, device.id, include_disabled_entities=True
    )

    motion_entries = [
        entry
        for entry in entries
        if entry.domain == BINARY_SENSOR_DOMAIN
        and entry.original_device_class == BinarySensorDeviceClass.MOTION
    ]
    assert len(motion_entries) == 1
    motion_entry = motion_entries[0]
    assert motion_entry.disabled_by is None
    assert motion_entry.entity_id == "binary_sensor.motion_sensor"

    state = hass.states.get(motion_entry.entity_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.MOTION
    )

    assert not [entry for entry in entries if entry.domain == Platform.LIGHT]
