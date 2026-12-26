"""Tests for the SolarEdge sensor platform."""

from unittest.mock import AsyncMock, Mock, patch

from aiosolaredge.v2 import (
    BatteryEnergy,
    BatteryTelemetry,
    Inventory,
    Overview,
    SolarEdgeV2ConnectionError,
    SolarEdgeV2Error,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.recorder import Recorder
from homeassistant.components.solaredge.const import DOMAIN, INVENTORY_UPDATE_DELAY
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import DEVICES, SITE_ID, battery, counters, meter, readings


@pytest.mark.freeze_time("2025-06-15T12:00:00+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test all sensors are created with correct state and registry."""
    with patch("homeassistant.components.solaredge.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_v2_preserves_legacy_unique_ids(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test the V2 migration preserves existing entity registry identities."""
    await setup_integration(hass, mock_config_entry)

    assert (
        entity_registry.async_get("sensor.solaredge_lifetime_energy").unique_id
        == f"{SITE_ID}_lifetime_energy"
    )
    assert (
        entity_registry.async_get("sensor.solaredge_site_details").unique_id == SITE_ID
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_overview_sensors_unavailable_on_api_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test overview-based sensors are unavailable when the overview fails."""
    solaredge_client.overview.side_effect = SolarEdgeV2ConnectionError()

    await setup_integration(hass, mock_config_entry)

    for sensor_id in (
        "sensor.solaredge_lifetime_energy",
        "sensor.solaredge_energy_this_year",
        "sensor.solaredge_energy_this_month",
        "sensor.solaredge_energy_today",
        "sensor.solaredge_current_power",
        "sensor.solaredge_produced_energy",
    ):
        state = hass.states.get(sensor_id)
        assert state is not None, sensor_id
        assert state.state == STATE_UNAVAILABLE, sensor_id


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_level_unknown_when_storage_missing(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test storage_level stays unknown when the site has no storage."""
    solaredge_client.inventory.return_value = Inventory.from_api(
        [device for device in DEVICES if device["type"] != "BATTERY"]
    )

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.solaredge_storage_level")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    solaredge_client.storage_telemetry.assert_not_awaited()


async def test_no_sensors_without_api_key(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry_web_login: MockConfigEntry,
    solaredge_web_api: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test no sensors are created when only web login auth is configured."""
    await setup_integration(hass, mock_config_entry_web_login)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry_web_login.entry_id
    )
    assert entries == []


@pytest.mark.parametrize(
    ("client_method", "sensor_id"),
    [
        ("lifetime_energy", "sensor.solaredge_lifetime_energy"),
        ("inventory", "sensor.solaredge_inverters"),
        ("meter_telemetry", "sensor.solaredge_grid_power"),
        ("overview", "sensor.solaredge_produced_energy"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_unavailable_on_api_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    client_method: str,
    sensor_id: str,
) -> None:
    """Test sensors become unavailable when their request fails."""
    getattr(solaredge_client, client_method).side_effect = SolarEdgeV2ConnectionError()

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(sensor_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_details_sensor_unavailable_on_api_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test the details sensor becomes unavailable when its refresh fails."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("sensor.solaredge_site_details").state == "Active"
    # Setup fetched the site once; the details sensor reuses that response.
    solaredge_client.site.assert_awaited_once()

    solaredge_client.site.side_effect = SolarEdgeV2ConnectionError()
    freezer.tick(INVENTORY_UPDATE_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("sensor.solaredge_site_details")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_energy_details_unknown_when_not_reported(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test energy detail sensors stay unknown when the site reports nothing."""
    solaredge_client.overview.return_value = Overview(None, None, {})

    await setup_integration(hass, mock_config_entry)

    produced = hass.states.get("sensor.solaredge_produced_energy")
    assert produced is not None
    assert produced.state == STATE_UNKNOWN
    assert produced.attributes["unit_of_measurement"] == "Wh"
    assert hass.states.get("sensor.solaredge_energy_today").state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_flow_without_meters(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test power flow falls back to site power when the site has no meters."""
    solaredge_client.meter_telemetry.return_value = {}

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.solaredge_grid_power").state == STATE_UNKNOWN
    assert (
        hass.states.get("sensor.solaredge_grid_flow_direction").state == STATE_UNKNOWN
    )
    assert hass.states.get("sensor.solaredge_solar_power").state == "1234.5"
    assert hass.states.get("sensor.solaredge_current_power").state == "1234.5"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_flow_grid_export_storage_discharge(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test power flow signs for grid export and storage discharge."""
    solaredge_client.meter_telemetry.return_value = {
        "M-001": meter(
            production=600.0, consumption=500.0, imported=0.0, exported=100.0
        )
    }
    solaredge_client.storage_telemetry.return_value = {
        "BAT001": battery(charge=0.0, discharge=400.0, level=60.0)
    }

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.solaredge_grid_power").state == "-100.0"
    assert hass.states.get("sensor.solaredge_storage_power").state == "400.0"
    assert hass.states.get("sensor.solaredge_grid_flow_direction").state == "export"
    assert (
        hass.states.get("sensor.solaredge_storage_flow_direction").state == "discharge"
    )
    assert hass.states.get("sensor.solaredge_storage_level").state == "60.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_flow_zero_current_power_keeps_zero(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test power flow leaves zero values untouched (no -0 in the state)."""
    solaredge_client.meter_telemetry.return_value = {
        "M-001": meter(production=0.0, imported=0.0, exported=0.0)
    }
    solaredge_client.storage_telemetry.return_value = {
        "BAT001": battery(charge=0.0, discharge=0.0, level=50.0)
    }

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.solaredge_grid_power").state == "0.0"
    assert hass.states.get("sensor.solaredge_storage_power").state == "0.0"
    assert (
        hass.states.get("sensor.solaredge_storage_flow_direction").state
        == STATE_UNKNOWN
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_data_service(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test storage data service reports battery charge/discharge energy."""
    await setup_integration(hass, mock_config_entry)

    def state(unique_id: str) -> float:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SITE_ID}_{unique_id}"
        )
        assert entity_id is not None, unique_id
        return float(hass.states.get(entity_id).state)

    assert state("storage_charge_energy") == 500.0  # 1500 - 1000
    assert state("storage_discharge_energy") == 300.0  # 800 - 500
    assert state("BAT001_battery_charge_energy") == 500.0
    assert state("BAT001_battery_discharge_energy") == 300.0
    assert state("BAT001_battery_state_of_charge") == 75.0
    assert state("BAT001_battery_power") == -250.0  # charging


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_data_service_multi_battery(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test storage data service aggregates data across multiple batteries."""
    solaredge_client.inventory.return_value = Inventory.from_api(
        [*DEVICES, {"type": "BATTERY", "serialNumber": "BAT002"}]
    )
    solaredge_client.storage_telemetry.return_value = {
        "BAT001": battery(discharge=200.0, level=75.0),
        "BAT002": battery(discharge=250.0, level=80.0),
    }
    solaredge_client.storage_lifetime_energy.return_value = {
        "BAT001": counters([1000.0, 1500.0], [500.0, 800.0]),
        "BAT002": counters([2000.0, 2700.0], [1000.0, 1400.0]),
    }

    await setup_integration(hass, mock_config_entry)

    def state(unique_id: str) -> float:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SITE_ID}_{unique_id}"
        )
        assert entity_id is not None, unique_id
        return float(hass.states.get(entity_id).state)

    # BAT001: charge=500, discharge=300; BAT002: charge=700, discharge=400
    assert state("storage_charge_energy") == 1200.0
    assert state("storage_discharge_energy") == 700.0
    assert state("BAT001_battery_state_of_charge") == 75.0
    assert state("BAT002_battery_charge_energy") == 700.0
    assert state("BAT002_battery_state_of_charge") == 80.0
    # One charge level for several batteries would be misleading.
    assert hass.states.get("sensor.solaredge_storage_level").state == STATE_UNKNOWN
    assert hass.states.get("sensor.solaredge_storage_power").state == "450.0"


@pytest.mark.parametrize(
    ("second_counters", "expected_charge", "expected_discharge"),
    [
        pytest.param({}, STATE_UNKNOWN, STATE_UNKNOWN, id="missing"),
        pytest.param(
            {"BAT002": counters([1000.0], [500.0])},
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="insufficient_samples",
        ),
        pytest.param(
            {"BAT002": counters([1000.0, 900.0], [500.0, 400.0])},
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="counter_reset",
        ),
        pytest.param(
            {"BAT002": counters([2000.0], [1000.0, 1400.0])},
            STATE_UNKNOWN,
            "700.0",
            id="missing_charge",
        ),
        pytest.param(
            {"BAT002": counters([2000.0, 2700.0], [1000.0])},
            "1200.0",
            STATE_UNKNOWN,
            id="missing_discharge",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "recorder_mock")
async def test_storage_data_service_multi_battery_incomplete_delta(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
    second_counters: dict[str, BatteryEnergy],
    expected_charge: str,
    expected_discharge: str,
) -> None:
    """Test aggregate energy requires a valid delta from each battery."""
    solaredge_client.inventory.return_value = Inventory.from_api(
        [*DEVICES, {"type": "BATTERY", "serialNumber": "BAT002"}]
    )
    solaredge_client.storage_telemetry.return_value = {
        "BAT001": battery(discharge=200.0, level=75.0),
        "BAT002": battery(discharge=250.0, level=80.0),
    }
    solaredge_client.storage_lifetime_energy.return_value = {
        "BAT001": counters([1000.0, 1500.0], [500.0, 800.0]),
        **second_counters,
    }

    await setup_integration(hass, mock_config_entry)

    for key, expected in (
        ("storage_charge_energy", expected_charge),
        ("storage_discharge_energy", expected_discharge),
    ):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SITE_ID}_{key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "recorder_mock")
async def test_storage_data_service_staggered_samples(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test independently sampled telemetry and counters retain their values."""
    solaredge_client.storage_telemetry.return_value = {
        "BAT001": BatteryTelemetry(
            charge_power=readings(100.0, 250.0, None),
            discharge_power=readings(0.0, None),
            state_of_energy=readings(None, 75.0),
            raw={},
        )
    }
    solaredge_client.storage_lifetime_energy.return_value = {
        "BAT001": BatteryEnergy(
            charged=readings(None, 1000.0, 1500.0, None),
            discharged=readings(500.0, None, 800.0, None),
            raw={},
        )
    }

    await setup_integration(hass, mock_config_entry)

    for unique_id, expected in {
        "storage_charge_energy": "500.0",
        "storage_discharge_energy": "300.0",
        "BAT001_battery_charge_energy": "500.0",
        "BAT001_battery_discharge_energy": "300.0",
        "BAT001_battery_state_of_charge": "75.0",
        "BAT001_battery_power": "-250.0",
    }.items():
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SITE_ID}_{unique_id}"
        )
        assert entity_id is not None
        assert hass.states.get(entity_id).state == expected


@pytest.mark.usefixtures("recorder_mock", "solaredge_client")
async def test_battery_device_via_device_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the battery device is linked to the site device via via_device_id."""
    await setup_integration(hass, mock_config_entry)

    site_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SITE_ID), mock_config_entry.entry_id
    )
    assert site_device is not None

    battery_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{SITE_ID}_BAT001"), mock_config_entry.entry_id
    )
    assert battery_device is not None
    assert battery_device.via_device_id == site_device.id


async def test_storage_service_not_created_when_inventory_has_no_batteries(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test storage service is not created when no batteries in inventory."""
    solaredge_client.inventory.return_value = Inventory([], [], [], [])

    await setup_integration(hass, mock_config_entry)

    for key in ("storage_charge_energy", "storage_discharge_energy"):
        assert (
            entity_registry.async_get_entity_id("sensor", DOMAIN, f"{SITE_ID}_{key}")
            is None
        )
    solaredge_client.storage_lifetime_energy.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_data_service_api_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test storage sensors are unavailable when the storage request fails."""
    solaredge_client.storage_lifetime_energy.side_effect = SolarEdgeV2ConnectionError()

    await setup_integration(hass, mock_config_entry)

    for key in ("storage_charge_energy", "storage_discharge_energy"):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SITE_ID}_{key}"
        )
        assert entity_id is not None
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_service_deferred_after_inventory_failure(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test storage service is created after inventory recovers from a failure."""
    solaredge_client.inventory.side_effect = SolarEdgeV2ConnectionError()

    await setup_integration(hass, mock_config_entry)

    # Storage sensors are not created yet — the inventory fetch failed.
    assert (
        entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SITE_ID}_storage_charge_energy"
        )
        is None
    )

    # Inventory recovers and reports a battery → storage sensors get created.
    solaredge_client.inventory.side_effect = None

    freezer.tick(INVENTORY_UPDATE_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for key in ("storage_charge_energy", "storage_discharge_energy"):
        assert (
            entity_registry.async_get_entity_id("sensor", DOMAIN, f"{SITE_ID}_{key}")
            is not None
        )


@pytest.mark.parametrize(
    ("telemetry", "energy"),
    [
        # The battery reports no samples yet.
        ({}, {}),
        ({"BAT001": battery()}, {}),
        # A single counter sample cannot give a daily delta.
        (
            {"BAT001": battery(charge=100.0, level=50.0)},
            {"BAT001": counters([1000.0], [500.0])},
        ),
        (
            {"BAT001": battery(charge=100.0, level=50.0)},
            {
                "BAT001": BatteryEnergy(
                    charged=readings(None, 1000.0, None),
                    discharged=readings(None, 500.0, None),
                    raw={},
                )
            },
        ),
        (
            {"BAT001": battery(charge=100.0, level=50.0)},
            {
                "BAT001": BatteryEnergy(
                    charged=readings(1000.0, None, 100.0, 1500.0),
                    discharged=readings(500.0, 800.0),
                    raw={},
                )
            },
        ),
    ],
    ids=[
        "no_batteries_reported",
        "battery_without_samples",
        "single_counter_sample",
        "single_non_null_counter_sample",
        "counter_reset",
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_data_service_without_daily_delta(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
    telemetry: dict,
    energy: dict,
) -> None:
    """Test storage stays unknown until there is a daily counter delta."""
    solaredge_client.storage_telemetry.return_value = telemetry
    solaredge_client.storage_lifetime_energy.return_value = energy

    await setup_integration(hass, mock_config_entry)

    charge_entry = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{SITE_ID}_storage_charge_energy"
    )
    assert charge_entry is not None
    assert hass.states.get(charge_entry).state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_service_not_retried_after_recovery_with_no_batteries(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test storage stays idle when inventory has no batteries."""
    solaredge_client.inventory.side_effect = SolarEdgeV2ConnectionError()

    await setup_integration(hass, mock_config_entry)

    # Inventory recovers but reports zero batteries.
    solaredge_client.inventory.side_effect = None
    solaredge_client.inventory.return_value = Inventory([], [], [], [])

    freezer.tick(INVENTORY_UPDATE_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    charge_entry = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{SITE_ID}_storage_charge_energy"
    )
    assert charge_entry is None


@pytest.mark.parametrize(
    ("grid_export", "storage_charging", "expected_grid", "expected_storage"),
    [
        (True, False, "export", "discharge"),
        (False, True, "import", "charge"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_flow_direction_sensors(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    solaredge_client: Mock,
    mock_config_entry: MockConfigEntry,
    grid_export: bool,
    storage_charging: bool,
    expected_grid: str,
    expected_storage: str,
) -> None:
    """Test that grid and storage flow direction ENUM sensors are populated."""
    solaredge_client.meter_telemetry.return_value = {
        "M-001": meter(
            production=2000.0,
            consumption=800.0,
            imported=0.0 if grid_export else 1200.0,
            exported=1200.0 if grid_export else 0.0,
        )
    }
    solaredge_client.storage_telemetry.return_value = {
        "BAT001": battery(
            charge=300.0 if storage_charging else 0.0,
            discharge=0.0 if storage_charging else 300.0,
            level=60.0,
        )
    }
    await setup_integration(hass, mock_config_entry)

    grid_dir = hass.states.get("sensor.solaredge_grid_flow_direction")
    assert grid_dir is not None
    assert grid_dir.state == expected_grid
    assert grid_dir.attributes["options"] == ["export", "import"]
    assert grid_dir.attributes["device_class"] == "enum"

    storage_dir = hass.states.get("sensor.solaredge_storage_flow_direction")
    assert storage_dir is not None
    assert storage_dir.state == expected_storage
    assert storage_dir.attributes["options"] == ["charge", "discharge"]
    assert storage_dir.attributes["device_class"] == "enum"

    # Power sensors must not expose flow/soc attributes
    grid_power = hass.states.get("sensor.solaredge_grid_power")
    assert grid_power is not None
    assert "flow" not in grid_power.attributes

    storage_power = hass.states.get("sensor.solaredge_storage_power")
    assert storage_power is not None
    assert "flow" not in storage_power.attributes
    assert "soc" not in storage_power.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_storage_level_from_power_flow(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    solaredge_client: Mock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the storage level sensor reads the battery charge level."""
    solaredge_client.storage_telemetry.return_value = {"BAT001": battery(level=42.0)}
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.solaredge_storage_level").state == "42.0"
    assert hass.states.get("sensor.solaredge_storage_power").state == STATE_UNKNOWN


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_site_without_storage_telemetry(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test a site whose storage telemetry is not available."""
    solaredge_client.storage_telemetry.side_effect = SolarEdgeV2Error(http_status=404)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.solaredge_storage_level").state == STATE_UNKNOWN
    assert hass.states.get("sensor.solaredge_grid_power").state == "250.0"
    solaredge_client.storage_lifetime_energy.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_inventory_counts_each_device_once(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    solaredge_client: Mock,
) -> None:
    """Test meters listed once per role, or without a serial, are counted once."""
    solaredge_client.inventory.return_value = Inventory.from_api(
        [
            {"type": "METER", "serialNumber": "M-001", "meterType": "FeedIn"},
            {"type": "METER", "serialNumber": "M-001", "meterType": "Purchased"},
            {"type": "METER", "serialNumber": None, "form": "virtual"},
        ]
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.solaredge_meters").state == "1"
