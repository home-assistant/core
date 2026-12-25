"""The tests for the utility_meter component."""

from datetime import timedelta
from unittest.mock import patch

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    assert_platform_setup_creates_issue,
    mock_restore_cache,
)

from homeassistant.components import utility_meter
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.utility_meter import (
    select as um_select,
    sensor as um_sensor,
)
from homeassistant.components.utility_meter.config_flow import ConfigFlowHandler
from homeassistant.components.utility_meter.const import DOMAIN
from homeassistant.components.utility_meter.services import UtilityMeterService
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PLATFORM,
    EVENT_HOMEASSISTANT_START,
    EntityStateAttribute,
    TargetKey,
    UnitOfEnergy,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import async_track_entity_registry_updated_event
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture
def sensor_config_entry(hass: HomeAssistant) -> er.RegistryEntry:
    """Fixture to create a sensor config entry."""
    sensor_config_entry = MockConfigEntry()
    sensor_config_entry.add_to_hass(hass)
    return sensor_config_entry


@pytest.fixture
def sensor_device(
    device_registry: dr.DeviceRegistry, sensor_config_entry: ConfigEntry
) -> dr.DeviceEntry:
    """Fixture to create a sensor device."""
    return device_registry.async_get_or_create(
        config_entry_id=sensor_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )


@pytest.fixture
def sensor_entity_entry(
    entity_registry: er.EntityRegistry,
    sensor_config_entry: ConfigEntry,
    sensor_device: dr.DeviceEntry,
) -> er.RegistryEntry:
    """Fixture to create a sensor entity entry."""
    return entity_registry.async_get_or_create(
        "sensor",
        "test",
        "unique",
        config_entry=sensor_config_entry,
        device_id=sensor_device.id,
        original_name="ABC",
    )


@pytest.fixture
def utility_meter_config_entry(
    hass: HomeAssistant,
    sensor_entity_entry: er.RegistryEntry,
    tariffs: list[str],
) -> MockConfigEntry:
    """Fixture to create a utility_meter config entry."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "My utility meter",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": sensor_entity_entry.entity_id,
            "tariffs": tariffs,
        },
        title="My utility meter",
        version=ConfigFlowHandler.VERSION,
        minor_version=ConfigFlowHandler.MINOR_VERSION,
    )

    config_entry.add_to_hass(hass)

    return config_entry


def track_entity_registry_actions(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Track entity registry actions for an entity."""
    events = []

    @callback
    def add_event(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Add entity registry updated event to the list."""
        events.append(event.data["action"])

    async_track_entity_registry_updated_event(hass, entity_id, add_event)

    return events


@pytest.mark.parametrize(
    "platform_domain",
    ["select", "sensor"],
)
async def test_platform_config_creates_issue(
    hass: HomeAssistant,
    platform_domain: str,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid platform config creates issue and logs a warning."""
    await assert_platform_setup_creates_issue(
        hass,
        platform_domain,
        DOMAIN,
        issue_registry,
        caplog,
    )


async def test_restore_state(hass: HomeAssistant) -> None:
    """Test utility sensor restore state."""
    config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
                "tariffs": ["onpeak", "midpeak", "offpeak"],
            }
        }
    }
    mock_restore_cache(
        hass,
        [
            State(
                "select.energy_bill",
                "midpeak",
            ),
        ],
    )

    assert await async_setup_component(hass, DOMAIN, config)
    assert await async_setup_component(hass, SENSOR_DOMAIN, config)
    await hass.async_block_till_done()

    # restore from cache
    state = hass.states.get("select.energy_bill")
    assert state.state == "midpeak"


@pytest.mark.parametrize(
    "meter",
    [
        ["select.energy_bill"],
        "select.energy_bill",
    ],
)
async def test_services(hass: HomeAssistant, meter) -> None:
    """Test energy sensor reset service."""
    config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
                "cycle": "hourly",
                "tariffs": ["peak", "offpeak"],
            },
            "energy_bill2": {
                "source": "sensor.energy",
                "cycle": "hourly",
                "tariffs": ["peak", "offpeak"],
            },
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)
    assert await async_setup_component(hass, SENSOR_DOMAIN, config)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    entity_id = config[DOMAIN]["energy_bill"]["source"]
    hass.states.async_set(
        entity_id,
        1,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "2"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "0"

    # Change tariff
    data = {
        TargetKey.ENTITY_ID: "select.energy_bill",
        SelectServiceArgument.OPTION: "offpeak",
    }
    await hass.services.async_call(SELECT_DOMAIN, SelectService.SELECT_OPTION, data)
    await hass.async_block_till_done()

    now += timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            4,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "2"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "1"

    # Change tariff
    data = {TargetKey.ENTITY_ID: "select.energy_bill", "option": "wrong_tariff"}
    await hass.services.async_call(SELECT_DOMAIN, SelectService.SELECT_OPTION, data)
    await hass.async_block_till_done()

    # Inexisting tariff, ignoring
    assert hass.states.get("select.energy_bill").state != "wrong_tariff"

    data = {TargetKey.ENTITY_ID: "select.energy_bill", "option": "peak"}
    await hass.services.async_call(SELECT_DOMAIN, SelectService.SELECT_OPTION, data)
    await hass.async_block_till_done()

    now += timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            5,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "3"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "1"

    # Reset meters
    data = {ATTR_ENTITY_ID: meter}
    await hass.services.async_call(DOMAIN, UtilityMeterService.RESET, data)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "0"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "0"

    # meanwhile energy_bill2_peak accumulated all kWh
    state = hass.states.get("sensor.energy_bill2_peak")
    assert state.state == "4"


async def test_services_config_entry(hass: HomeAssistant) -> None:
    """Test energy sensor reset service."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "Energy bill",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": "sensor.energy",
            "tariffs": ["peak", "offpeak"],
        },
        title="Energy bill",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "Energy bill2",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": "sensor.energy",
            "tariffs": ["peak", "offpeak"],
        },
        title="Energy bill2",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    entity_id = "sensor.energy"
    hass.states.async_set(
        entity_id,
        1,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "2"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "0"

    # Change tariff
    data = {TargetKey.ENTITY_ID: "select.energy_bill", "option": "offpeak"}
    await hass.services.async_call(SELECT_DOMAIN, SelectService.SELECT_OPTION, data)
    await hass.async_block_till_done()

    now += timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            4,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "2"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "1"

    # Change tariff
    data = {TargetKey.ENTITY_ID: "select.energy_bill", "option": "wrong_tariff"}
    await hass.services.async_call(SELECT_DOMAIN, SelectService.SELECT_OPTION, data)
    await hass.async_block_till_done()

    # Inexisting tariff, ignoring
    assert hass.states.get("select.energy_bill").state != "wrong_tariff"

    data = {TargetKey.ENTITY_ID: "select.energy_bill", "option": "peak"}
    await hass.services.async_call(SELECT_DOMAIN, SelectService.SELECT_OPTION, data)
    await hass.async_block_till_done()

    now += timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            5,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "3"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "1"

    # Reset meters
    data = {ATTR_ENTITY_ID: "select.energy_bill"}
    await hass.services.async_call(DOMAIN, UtilityMeterService.RESET, data)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_peak")
    assert state.state == "0"

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state.state == "0"

    # meanwhile energy_bill2_peak accumulated all kWh
    state = hass.states.get("sensor.energy_bill2_peak")
    assert state.state == "4"


async def test_cron(hass: HomeAssistant) -> None:
    """Test cron pattern."""

    config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
                "cron": "*/5 * * * *",
            }
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)


async def test_cron_and_meter(hass: HomeAssistant) -> None:
    """Test cron pattern and meter type fails."""
    config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
                "cycle": "hourly",
                "cron": "0 0 1 * *",
            }
        }
    }

    assert not await async_setup_component(hass, DOMAIN, config)


async def test_both_cron_and_meter(hass: HomeAssistant) -> None:
    """Test cron pattern and meter type passes in different meter."""
    config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
                "cron": "0 0 1 * *",
            },
            "water_bill": {
                "source": "sensor.water",
                "cycle": "hourly",
            },
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()


async def test_cron_and_offset(hass: HomeAssistant) -> None:
    """Test cron pattern and offset fails."""

    config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
                "offset": {"days": 1},
                "cron": "0 0 1 * *",
            }
        }
    }

    assert not await async_setup_component(hass, DOMAIN, config)


async def test_bad_cron(hass: HomeAssistant) -> None:
    """Test bad cron pattern."""

    config = {
        "utility_meter": {"energy_bill": {"source": "sensor.energy", "cron": "*"}}
    }

    assert not await async_setup_component(hass, DOMAIN, config)


async def test_setup_missing_discovery(hass: HomeAssistant) -> None:
    """Test setup with configuration missing discovery_info."""
    assert not await um_select.async_setup_platform(hass, {CONF_PLATFORM: DOMAIN}, None)
    assert not await um_sensor.async_setup_platform(hass, {CONF_PLATFORM: DOMAIN}, None)


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        (
            [],
            ["sensor.electricity_meter"],
        ),
        (
            ["high", "low"],
            [
                "sensor.electricity_meter_low",
                "sensor.electricity_meter_high",
                "select.electricity_meter",
            ],
        ),
    ],
)
async def test_setup_and_remove_config_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    tariffs: str,
    expected_entities: list[str],
) -> None:
    """Test setting up and removing a config entry."""
    input_sensor_entity_id = "sensor.input"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "Electricity meter",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": input_sensor_entity_id,
            "tariffs": tariffs,
        },
        title="Electricity meter",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == len(expected_entities)
    assert len(entity_registry.entities) == len(expected_entities)
    for entity in expected_entities:
        assert hass.states.get(entity)
        assert entity in entity_registry.entities

    # Remove the config entry
    assert await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    # Check the state and entity registry entry are removed
    assert len(hass.states.async_all()) == 0
    assert len(entity_registry.entities) == 0


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        ([], {"sensor.mock_title_my_utility_meter"}),
        (
            ["peak", "offpeak"],
            {
                "select.my_utility_meter",
                "sensor.mock_title_my_utility_meter_offpeak",
                "sensor.mock_title_my_utility_meter_peak",
            },
        ),
    ],
)
async def test_async_handle_source_entity_changes_source_entity_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    utility_meter_config_entry: MockConfigEntry,
    sensor_config_entry: ConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
    expected_entities: set[str],
) -> None:
    """Test config entry is removed when the source entity is removed."""
    assert await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    events = {}
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id == sensor_entity_entry.device_id
        events[utility_meter_entity.entity_id] = track_entity_registry_actions(
            hass, utility_meter_entity.entity_id
        )
    assert set(events) == expected_entities

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Remove the source device, this removes the source sensor
    with patch(
        "homeassistant.components.utility_meter.async_unload_entry",
        wraps=utility_meter.async_unload_entry,
    ) as mock_unload_entry:
        device_registry.async_remove_device(sensor_device.id)
        await hass.async_block_till_done()
        await hass.async_block_till_done()
    mock_unload_entry.assert_not_called()

    # Check that the entities are no longer linked to the source device
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id is None

    # Check that the device is removed
    assert not device_registry.async_get(sensor_device.id)

    # Check that the utility_meter config entry is not removed
    assert utility_meter_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    for entity_events in events.values():
        assert entity_events == ["update"]


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        ([], {"sensor.mock_title_my_utility_meter"}),
        (
            ["peak", "offpeak"],
            {
                "select.my_utility_meter",
                "sensor.mock_title_my_utility_meter_offpeak",
                "sensor.mock_title_my_utility_meter_peak",
            },
        ),
    ],
)
async def test_async_handle_source_entity_changes_source_entity_removed_shared_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    utility_meter_config_entry: MockConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
    expected_entities: set[str],
) -> None:
    """Test the source entity is removed while the source device survives."""
    assert await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    events = {}
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id == sensor_entity_entry.device_id
        events[utility_meter_entity.entity_id] = track_entity_registry_actions(
            hass, utility_meter_entity.entity_id
        )
    assert set(events) == expected_entities

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Remove the source sensor
    with patch(
        "homeassistant.components.utility_meter.async_unload_entry",
        wraps=utility_meter.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_remove(sensor_entity_entry.entity_id)
        await hass.async_block_till_done()
        await hass.async_block_till_done()
    mock_unload_entry.assert_not_called()

    # Check that the entities are no longer linked to the source device
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id is None

    # Check that the source device survives and does not contain the utility_meter
    # config entry
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device is not None
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Check that the utility_meter config entry is not removed
    assert utility_meter_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    for entity_events in events.values():
        assert entity_events == ["update"]


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        ([], {"sensor.mock_title_my_utility_meter"}),
        (
            ["peak", "offpeak"],
            {
                "select.my_utility_meter",
                "sensor.mock_title_my_utility_meter_offpeak",
                "sensor.mock_title_my_utility_meter_peak",
            },
        ),
    ],
)
async def test_async_handle_source_entity_changes_source_entity_removed_from_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    utility_meter_config_entry: MockConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
    expected_entities: set[str],
) -> None:
    """Test the source entity removed from the source device."""
    assert await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    events = {}
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id == sensor_entity_entry.device_id
        events[utility_meter_entity.entity_id] = track_entity_registry_actions(
            hass, utility_meter_entity.entity_id
        )
    assert set(events) == expected_entities

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Remove the source sensor from the device
    with patch(
        "homeassistant.components.utility_meter.async_unload_entry",
        wraps=utility_meter.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_update_entity(
            sensor_entity_entry.entity_id, device_id=None
        )
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the entities are no longer linked to the source device
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id is None

    # Check that the utility_meter config entry is not in the device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Check that the utility_meter config entry is not removed
    assert utility_meter_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    for entity_events in events.values():
        assert entity_events == ["update"]


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        ([], {"sensor.mock_title_my_utility_meter"}),
        (
            ["peak", "offpeak"],
            {
                "select.my_utility_meter",
                "sensor.mock_title_my_utility_meter_offpeak",
                "sensor.mock_title_my_utility_meter_peak",
            },
        ),
    ],
)
async def test_async_handle_source_entity_changes_source_entity_moved_other_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    utility_meter_config_entry: MockConfigEntry,
    sensor_config_entry: ConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
    expected_entities: set[str],
) -> None:
    """Test the source entity is moved to another device."""
    sensor_device_2 = device_registry.async_get_or_create(
        config_entry_id=sensor_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:FF")},
    )

    assert await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    events = {}
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id == sensor_entity_entry.device_id
        events[utility_meter_entity.entity_id] = track_entity_registry_actions(
            hass, utility_meter_entity.entity_id
        )
    assert set(events) == expected_entities

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id
    sensor_device_2 = device_registry.async_get(sensor_device_2.id)
    assert sensor_device_2.config_entry_id != utility_meter_config_entry.entry_id

    # Move the source sensor to another device
    with patch(
        "homeassistant.components.utility_meter.async_unload_entry",
        wraps=utility_meter.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_update_entity(
            sensor_entity_entry.entity_id, device_id=sensor_device_2.id
        )
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the entities are linked to the other device
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id == sensor_device_2.id

    # Check that the derivative config entry is not in any of the devices
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id
    sensor_device_2 = device_registry.async_get(sensor_device_2.id)
    assert sensor_device_2.config_entry_id != utility_meter_config_entry.entry_id

    # Check that the utility_meter config entry is not removed
    assert utility_meter_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    for entity_events in events.values():
        assert entity_events == ["update"]


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        ([], {"sensor.mock_title_my_utility_meter"}),
        (
            ["peak", "offpeak"],
            {
                "select.my_utility_meter",
                "sensor.mock_title_my_utility_meter_offpeak",
                "sensor.mock_title_my_utility_meter_peak",
            },
        ),
    ],
)
async def test_async_handle_source_entity_new_entity_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    utility_meter_config_entry: MockConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
    expected_entities: set[str],
) -> None:
    """Test the source entity's entity ID is changed."""
    assert await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    events = {}
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        assert utility_meter_entity.device_id == sensor_entity_entry.device_id
        events[utility_meter_entity.entity_id] = track_entity_registry_actions(
            hass, utility_meter_entity.entity_id
        )
    assert set(events) == expected_entities

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Change the source entity's entity ID
    with patch(
        "homeassistant.components.utility_meter.async_unload_entry",
        wraps=utility_meter.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_update_entity(
            sensor_entity_entry.entity_id, new_entity_id="sensor.new_entity_id"
        )
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the utility_meter config entry is updated with the new entity ID
    assert utility_meter_config_entry.options["source"] == "sensor.new_entity_id"

    # Check that the helper config is not in the device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id

    # Check that the utility_meter config entry is not removed
    assert utility_meter_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    for entity_events in events.values():
        assert entity_events == []


@pytest.mark.parametrize(
    ("tariffs", "expected_entities"),
    [
        ([], {"sensor.mock_title_my_utility_meter"}),
        (
            ["peak", "offpeak"],
            {
                "select.my_utility_meter",
                "sensor.mock_title_my_utility_meter_offpeak",
                "sensor.mock_title_my_utility_meter_peak",
            },
        ),
    ],
)
async def test_migration_2_1(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    sensor_entity_entry: er.RegistryEntry,
    sensor_device: dr.DeviceEntry,
    tariffs: list[str],
    expected_entities: set[str],
) -> None:
    """Test migration from v2.1 does not add the utility_meter config entry to the device."""

    utility_meter_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "My utility meter",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": sensor_entity_entry.entity_id,
            "tariffs": tariffs,
        },
        title="My utility meter",
        version=2,
        minor_version=1,
    )
    utility_meter_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    assert utility_meter_config_entry.state is ConfigEntryState.LOADED

    # Check that the helper config entry is not in the device and the helper
    # entities are linked to the source device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != utility_meter_config_entry.entry_id
    entities = set()
    for (
        utility_meter_entity
    ) in entity_registry.entities.get_entries_for_config_entry_id(
        utility_meter_config_entry.entry_id
    ):
        entities.add(utility_meter_entity.entity_id)
        assert utility_meter_entity.device_id == sensor_entity_entry.device_id
    assert entities == expected_entities

    assert utility_meter_config_entry.version == 2
    assert utility_meter_config_entry.minor_version == 3


@pytest.mark.parametrize(
    ("offset", "expected_offset"),
    [
        pytest.param(0, 0, id="zero"),
        pytest.param(27, 27, id="max"),
        pytest.param(28, 27, id="clamped"),
    ],
)
async def test_migration_2_2_clamps_offset(
    hass: HomeAssistant, offset: int, expected_offset: int
) -> None:
    """Test migration from v2.2 clamps an offset above 27 days."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "My utility meter",
            "net_consumption": False,
            "offset": offset,
            "periodically_resetting": True,
            "source": "sensor.test",
            "tariffs": [],
        },
        title="My utility meter",
        version=2,
        minor_version=2,
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.version == 2
    assert config_entry.minor_version == 3
    assert config_entry.options["offset"] == expected_offset


async def test_migration_from_future_version(
    hass: HomeAssistant,
) -> None:
    """Test migration from future version."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "My utility meter",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": "sensor.test",
            "tariffs": [],
        },
        title="My utility meter",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_setup_entry_unregistered_uuid(hass: HomeAssistant) -> None:
    """Test setup fails when the source is an unknown entity registry id."""
    fake_uuid = "a266a680b608c32770e6c45bfe6b8411"
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "My utility meter",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": fake_uuid,
            "tariffs": [],
        },
        title="My utility meter",
        version=ConfigFlowHandler.VERSION,
        minor_version=ConfigFlowHandler.MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.reason == (
        f"Failed to set up utility_meter for unknown entity {fake_uuid}"
    )
