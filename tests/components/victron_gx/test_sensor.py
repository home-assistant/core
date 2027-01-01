"""Tests for Victron GX MQTT sensors."""

from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from victron_mqtt import Hub as VictronVenusHub, ValueType
from victron_mqtt.testing import create_mocked_hub, finalize_injection, inject_message

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.components.victron_gx.const import DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import MOCK_INSTALLATION_ID


async def test_battery_charge_energy_survives_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    tmp_path: Path,
) -> None:
    """The battery charge energy sensor resumes from the checkpoint after reload."""
    mock_config_entry.add_to_hass(hass)
    entity_id = "sensor.victron_venus_dc_battery_charge_energy"
    power_topic = f"N/{MOCK_INSTALLATION_ID}/system/0/Dc/Battery/Power"

    async def setup_with_battery_power() -> VictronVenusHub:
        hub = await create_mocked_hub(checkpoint_path=str(tmp_path / "energy.json"))
        with patch(
            "homeassistant.components.victron_gx.hub.VictronVenusHub", return_value=hub
        ):
            assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await inject_message(hub, power_topic, '{"value": 3600}')
        await finalize_injection(hub, disconnect=False)
        await hass.async_block_till_done()
        return hub

    with patch("victron_mqtt.formula_common.time") as clock:
        clock.monotonic.return_value = 0
        hub = await setup_with_battery_power()
        assert hass.states.is_state(entity_id, "0.0")

        clock.monotonic.return_value = 10
        await inject_message(hub, power_topic, '{"value": 1800}')
        await hass.async_block_till_done()
        assert hass.states.is_state(entity_id, "0.01")

        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        clock.monotonic.return_value += 3600
        hub = await setup_with_battery_power()
        assert hass.states.is_state(entity_id, "0.01")

        clock.monotonic.return_value += 10
        await inject_message(hub, power_topic, '{"value": 0}')
        await hass.async_block_till_done()
        assert hass.states.is_state(entity_id, "0.02")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_json_metric_does_not_create_entity(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test JSON metrics are discovered without creating entities or devices."""
    victron_hub, mock_config_entry = init_integration

    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/platform/0/Network/Services",
        '{"value": {"ethernet": {}, "wifi": {}}}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    metric = victron_hub.devices["system_0"].get_metric("platform_network_services")
    assert metric is not None
    assert metric.value_type is ValueType.JSON
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert not dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert not hass.states.async_all(Platform.SENSOR)


async def test_victron_battery_sensor(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test SENSOR MetricKind - battery current sensor is created and updated."""
    victron_hub, mock_config_entry = init_integration

    # Inject a system metric first so the gateway device (system_0) is registered
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/system/0/SystemState/State",
        '{"value": 1}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    # Verify system device has no via_device (it IS the gateway)
    system_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_INSTALLATION_ID}_system_0"), mock_config_entry.entry_id
    )
    assert system_device is not None
    assert system_device.via_device_id is None

    # Inject a sensor metric (battery current)
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/battery/0/Dc/0/Current",
        '{"value": 10.5}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    # Verify entity was created by checking entity registry
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    # Exactly two entities are expected: system state + battery current
    assert len(entities) == 2
    entity = next(e for e in entities if e.entity_id == "sensor.battery_dc_bus_current")
    assert entity.unique_id == f"{MOCK_INSTALLATION_ID}_battery_0_battery_current"
    assert entity.original_device_class is SensorDeviceClass.CURRENT
    assert entity.unit_of_measurement == "A"
    assert entity.translation_key == "battery_current"

    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state == "10.5"
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT
    assert state.attributes["device_class"] == "current"
    assert state.attributes["unit_of_measurement"] == "A"

    # Verify device info was registered correctly
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_INSTALLATION_ID}_battery_0"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.manufacturer == "Victron Energy"
    assert device.name == "Battery"
    # Verify battery device has via_device pointing to system_0 (gateway)
    assert device.via_device_id == system_device.id

    # Update the same metric to exercise the entity update callback path.
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/battery/0/Dc/0/Current",
        '{"value": 11.2}',
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state == "11.2"


async def test_victron_enum_sensor(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test sensor with VictronEnum value normalizes to enum id."""
    victron_hub, _mock_config_entry = init_integration

    # SystemState/State produces a VictronEnum (State enum)
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/system/0/SystemState/State",
        '{"value": 1}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.victron_venus_system_state")
    assert state is not None
    # Value 1 maps to State.LOW_POWER with id="low_power"
    assert state.state == "low_power"

    # Verify system device has no via_device (it IS the gateway)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_INSTALLATION_ID}_system_0"), _mock_config_entry.entry_id
    )
    assert device is not None
    assert device.manufacturer == "Victron Energy"
    assert device.via_device_id is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_victron_main_topic_sensor(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensor with main_topic=True keeps translation key and device name."""
    victron_hub, mock_config_entry = init_integration

    # Multi RS MPPT MppOperationMode is a main_topic metric
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/multi/0/Pv/1/MppOperationMode",
        '{"value": 2}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert len(entities) == 1
    entity = entities[0]
    assert entity.unique_id == f"{MOCK_INSTALLATION_ID}_multi_0_multi_mppt_1_state"
    assert entity.translation_key == "multi_mppt_mpptnumber_state"

    state = hass.states.get(entity.entity_id)
    assert state is not None
    assert state.state == "mppt_active"
    # Entity uses device name only (no separate entity name)
    assert state.attributes["friendly_name"] == "Multi RS Solar"


async def test_native_unit_of_measurement_cost_metric(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test native_unit_of_measurement returns currency for COST metric type."""
    victron_hub, _mock_config_entry = init_integration

    hass.config.currency = "USD"

    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/evcharger/0/Session/Cost",
        '{"value": 12.34}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.ev_charging_station_last_session_cost")
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "USD"
    assert state.state == "12.34"


async def test_native_unit_of_measurement_with_device_class(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test native_unit_of_measurement returns unit for metrics with device class."""
    victron_hub, _mock_config_entry = init_integration

    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/battery/0/Dc/0/Current",
        '{"value": 10.5}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.battery_dc_bus_current")
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "A"


async def test_timestamp_device_class(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test timestamp metrics use the timestamp device class."""
    victron_hub, _mock_config_entry = init_integration

    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/system/0/DynamicEss/LastScheduledStart",
        '{"value": 1756684800}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.victron_venus_dynamic_ess_last_scheduled_start")
    assert state is not None
    assert state.state == "2025-09-01T00:00:00+00:00"
    assert state.attributes["device_class"] == SensorDeviceClass.TIMESTAMP


async def test_native_unit_of_measurement_special_unit(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test native_unit_of_measurement returns special units like %."""
    victron_hub, _mock_config_entry = init_integration

    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/battery/0/Soc",
        '{"value": 85}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.battery_state_of_charge")
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "%"
