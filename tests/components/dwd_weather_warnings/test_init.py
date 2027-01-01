"""Tests for Deutscher Wetterdienst (DWD) Weather Warnings integration."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.dwd_weather_warnings.const import (
    ADVANCE_WARNING_SENSOR,
    API_ATTR_WARNING_COLOR,
    API_ATTR_WARNING_DESCRIPTION,
    API_ATTR_WARNING_END,
    API_ATTR_WARNING_HEADLINE,
    API_ATTR_WARNING_INSTRUCTION,
    API_ATTR_WARNING_LEVEL,
    API_ATTR_WARNING_NAME,
    API_ATTR_WARNING_PARAMETERS,
    API_ATTR_WARNING_START,
    API_ATTR_WARNING_TYPE,
    ATTR_WARNING_COUNT,
    CONF_REGION_DEVICE_TRACKER,
    CONF_REGION_IDENTIFIER,
    CURRENT_WARNING_SENSOR,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from homeassistant.components.dwd_weather_warnings.coordinator import (
    DwdWeatherWarningsCoordinator,
)
from homeassistant.components.dwd_weather_warnings.exceptions import EntityNotFoundError
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_HOME, STATE_UNAVAILABLE, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util

from . import init_integration


def _warning(level: int, end_time: datetime | None) -> dict[str, object]:
    """Return a warning payload for tests."""
    warning_start = (
        end_time - timedelta(hours=1)
        if end_time is not None
        else dt_util.utcnow() - timedelta(hours=1)
    )
    return {
        API_ATTR_WARNING_NAME: f"Warning {level}",
        API_ATTR_WARNING_TYPE: level,
        API_ATTR_WARNING_LEVEL: level,
        API_ATTR_WARNING_HEADLINE: f"Headline {level}",
        API_ATTR_WARNING_DESCRIPTION: "Description",
        API_ATTR_WARNING_INSTRUCTION: "Instruction",
        API_ATTR_WARNING_START: warning_start,
        API_ATTR_WARNING_END: end_time,
        API_ATTR_WARNING_PARAMETERS: {},
        API_ATTR_WARNING_COLOR: "#ffffff",
    }


@pytest.mark.parametrize(
    ("old_unique_id", "entry_title", "expected_title"),
    [
        pytest.param(
            "Stadt Koblenz",
            "807111000",
            "Test region",
            id="region_name",
        ),
        pytest.param(
            "807111000",
            "807111000",
            "Test region",
            id="numeric_id",
        ),
        pytest.param(
            "Stadt Koblenz",
            "Custom region",
            "Custom region",
            id="custom_title",
        ),
    ],
)
async def test_migrate_region_identifier_entry(
    hass: HomeAssistant,
    mock_identifier_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    old_unique_id: str,
    entry_title: str,
    expected_title: str,
) -> None:
    """Test migrating a region identifier entry to the warncell ID."""
    mock_identifier_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_identifier_entry,
        unique_id=old_unique_id,
        title=entry_title,
        version=1,
    )

    device = device_registry.async_get_or_create(
        config_entry_id=mock_identifier_entry.entry_id,
        identifiers={(DOMAIN, old_unique_id)},
        entry_type=DeviceEntryType.SERVICE,
        name=old_unique_id,
    )
    entities = [
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{old_unique_id}-{sensor}",
            config_entry=mock_identifier_entry,
            device_id=device.id,
        )
        for sensor in (CURRENT_WARNING_SENSOR, ADVANCE_WARNING_SENSOR)
    ]

    api = MagicMock(warncell_id=807111000, warncell_name="Test region")
    with (
        patch(
            "homeassistant.components.dwd_weather_warnings.DwdWeatherWarningsAPI",
            return_value=api,
        ) as mock_api,
        patch(
            "homeassistant.components.dwd_weather_warnings.async_setup_entry",
            return_value=None,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_identifier_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_identifier_entry.version == 2
    mock_api.assert_called_once_with(identifier="807111000", timeout=30.0)
    assert mock_identifier_entry.unique_id == "807111000"
    assert mock_identifier_entry.title == expected_title
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, "807111000")}
    migrated_entities = [
        entity_registry.async_get(entity.entity_id) for entity in entities
    ]
    assert all(entity is not None for entity in migrated_entities)
    assert {entity.unique_id for entity in migrated_entities if entity is not None} == {
        "807111000-current_warning_level",
        "807111000-advance_warning_level",
    }


async def test_migrate_region_identifier_entry_api_unavailable(
    hass: HomeAssistant,
    mock_identifier_entry: MockConfigEntry,
) -> None:
    """Test region identifier migration waits for the API."""
    mock_identifier_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_identifier_entry,
        unique_id="Stadt Koblenz",
        title="Stadt Koblenz",
        version=1,
    )

    api = MagicMock(warncell_id=None, warncell_name=None)
    with (
        patch(
            "homeassistant.components.dwd_weather_warnings.DwdWeatherWarningsAPI",
            return_value=api,
        ),
        patch(
            "homeassistant.components.dwd_weather_warnings.async_setup_entry",
            return_value=None,
        ),
    ):
        await hass.config_entries.async_setup(mock_identifier_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_identifier_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_identifier_entry.version == 1
    assert mock_identifier_entry.unique_id == "Stadt Koblenz"
    assert mock_identifier_entry.title == "Stadt Koblenz"


async def test_migrate_region_identifier_entry_existing_unique_id(
    hass: HomeAssistant,
    mock_identifier_entry: MockConfigEntry,
) -> None:
    """Test migration does not create a duplicate unique ID."""
    mock_identifier_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_identifier_entry,
        unique_id="Stadt Koblenz",
        title="Stadt Koblenz",
        version=1,
    )
    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="807111000",
        title="Existing region",
        version=2,
    )
    existing_entry.add_to_hass(hass)

    api = MagicMock(warncell_id=807111000, warncell_name="Test region")
    with (
        patch(
            "homeassistant.components.dwd_weather_warnings.DwdWeatherWarningsAPI",
            return_value=api,
        ),
        patch(
            "homeassistant.components.dwd_weather_warnings.async_setup_entry",
            return_value=None,
        ),
    ):
        await hass.config_entries.async_setup(mock_identifier_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_identifier_entry.state is ConfigEntryState.MIGRATION_ERROR
    assert mock_identifier_entry.version == 1
    assert mock_identifier_entry.unique_id == "Stadt Koblenz"
    assert mock_identifier_entry.title == "Stadt Koblenz"


async def test_migrate_tracker_entry(
    hass: HomeAssistant,
    mock_tracker_entry: MockConfigEntry,
) -> None:
    """Test migration leaves device tracker unique IDs unchanged."""
    mock_tracker_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_tracker_entry, version=1)

    with patch(
        "homeassistant.components.dwd_weather_warnings.async_setup_entry",
        return_value=None,
    ):
        assert await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_tracker_entry.version == 2
    assert mock_tracker_entry.unique_id == "mock_unique_id"


async def test_load_unload_entry(
    hass: HomeAssistant,
    mock_identifier_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    mock_dwdwfsapi_class: MagicMock,
) -> None:
    """Test loading and unloading the integration with a region identifier entry."""
    mock_dwdwfsapi.data_valid = True
    entry = await init_integration(hass, mock_identifier_entry)

    assert entry.state is ConfigEntryState.LOADED
    mock_dwdwfsapi_class.assert_called_once_with(identifier="807111000", timeout=30.0)
    assert isinstance(entry.runtime_data, DwdWeatherWarningsCoordinator)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "sensor",
    [
        CURRENT_WARNING_SENSOR,
        ADVANCE_WARNING_SENSOR,
    ],
)
async def test_warning_level_sensor_enum(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_identifier_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    sensor: str,
) -> None:
    """Test warning level sensors use the enum device class."""
    mock_dwdwfsapi.data_valid = True

    await init_integration(hass, mock_identifier_entry)

    entity_id = entity_registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{mock_identifier_entry.unique_id}-{sensor}",
    )
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "0",
        "1",
        "2",
        "3",
        "4",
    ]


async def test_removing_old_device(
    hass: HomeAssistant,
    mock_identifier_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing old device when reloading the integration."""

    mock_identifier_entry.add_to_hass(hass)

    device_registry.async_get_or_create(
        identifiers={(DOMAIN, mock_identifier_entry.entry_id)},
        config_entry_id=mock_identifier_entry.entry_id,
        entry_type=DeviceEntryType.SERVICE,
        name="test",
    )

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, mock_identifier_entry.entry_id), mock_identifier_entry.entry_id
        )
        is not None
    )

    await hass.config_entries.async_setup(mock_identifier_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, mock_identifier_entry.entry_id), mock_identifier_entry.entry_id
        )
        is None
    )


async def test_load_entry_without_region_or_tracker(hass: HomeAssistant) -> None:
    """Test setup failure when neither a region nor a tracker is configured."""
    entry = await init_integration(hass, MockConfigEntry(domain=DOMAIN, data={}))

    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_load_entry_with_invalid_api_data(
    hass: HomeAssistant,
    mock_identifier_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
) -> None:
    """Test setup retry when the API returns invalid data."""
    mock_dwdwfsapi.data_valid = False
    entry = await init_integration(hass, mock_identifier_entry)

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def _assert_setup_retry_recovers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Assert a failed setup recovers when the API becomes valid."""
    mock_dwdwfsapi.data_valid = False
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY

    mock_dwdwfsapi.data_valid = True
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    for sensor in (CURRENT_WARNING_SENSOR, ADVANCE_WARNING_SENSOR):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.unique_id}-{sensor}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state != STATE_UNAVAILABLE


async def test_load_entry_recovers_from_invalid_api_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_identifier_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test setup recovery with a warncell identifier."""
    mock_identifier_entry.add_to_hass(hass)
    await _assert_setup_retry_recovers(
        hass, entity_registry, mock_identifier_entry, mock_dwdwfsapi, freezer
    )


async def test_load_device_tracker_recovers_from_invalid_api_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_tracker_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test setup recovery with a device tracker."""
    mock_tracker_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker",
        mock_tracker_entry.domain,
        "uuid",
        suggested_object_id="test_gps",
        config_entry=mock_tracker_entry,
    )
    hass.states.async_set(
        mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    await _assert_setup_retry_recovers(
        hass, entity_registry, mock_tracker_entry, mock_dwdwfsapi, freezer
    )


async def test_load_device_tracker_with_invalid_api_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_tracker_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    mock_dwdwfsapi_class: MagicMock,
) -> None:
    """Test setup retry when position-based API data is invalid."""
    mock_dwdwfsapi.data_valid = False
    mock_tracker_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker",
        mock_tracker_entry.domain,
        "uuid",
        suggested_object_id="test_gps",
        config_entry=mock_tracker_entry,
    )
    hass.states.async_set(
        mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_tracker_entry.state is ConfigEntryState.SETUP_RETRY
    mock_dwdwfsapi_class.assert_called_once_with(
        identifier=(50.180454, 7.610263), timeout=30.0
    )


async def test_load_invalid_registry_entry(
    hass: HomeAssistant, mock_tracker_entry: MockConfigEntry
) -> None:
    """Test loading the integration with an invalid registry entry ID."""
    INVALID_DATA = mock_tracker_entry.data.copy()
    INVALID_DATA[CONF_REGION_DEVICE_TRACKER] = "invalid_registry_id"

    entry = await init_integration(
        hass, MockConfigEntry(domain=DOMAIN, data=INVALID_DATA)
    )
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_load_missing_device_tracker(
    hass: HomeAssistant, mock_tracker_entry: MockConfigEntry
) -> None:
    """Test loading the integration with a missing device tracker."""
    entry = await init_integration(hass, mock_tracker_entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_load_missing_required_attribute(
    hass: HomeAssistant, mock_tracker_entry: MockConfigEntry
) -> None:
    """Test loading the integration with a device tracker missing a required attr."""
    mock_tracker_entry.add_to_hass(hass)
    hass.states.async_set(
        mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {EntityStateAttribute.LONGITUDE: 7.610263},
    )

    await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_tracker_entry.state is ConfigEntryState.SETUP_RETRY


async def test_load_valid_device_tracker(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_tracker_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
) -> None:
    """Test loading the integration with a valid device tracker based entry."""
    mock_dwdwfsapi.data_valid = True
    mock_tracker_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker",
        mock_tracker_entry.domain,
        "uuid",
        suggested_object_id="test_gps",
        config_entry=mock_tracker_entry,
    )

    hass.states.async_set(
        mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_tracker_entry.state is ConfigEntryState.LOADED
    assert isinstance(mock_tracker_entry.runtime_data, DwdWeatherWarningsCoordinator)


async def test_failed_device_tracker_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_tracker_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an API update failure for a device tracker entry."""
    mock_dwdwfsapi.data_valid = True
    mock_tracker_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker",
        mock_tracker_entry.domain,
        "uuid",
        suggested_object_id="test_gps",
        config_entry=mock_tracker_entry,
    )
    hass.states.async_set(
        mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
    await hass.async_block_till_done()

    def invalidate_api_data() -> None:
        mock_dwdwfsapi.data_valid = False

    mock_dwdwfsapi.update.reset_mock()
    mock_dwdwfsapi.update.side_effect = invalidate_api_data
    coordinator = mock_tracker_entry.runtime_data
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_dwdwfsapi.update.assert_called_once()
    assert isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    assert coordinator.last_exception.translation_key == "cannot_connect"
    for sensor in (CURRENT_WARNING_SENSOR, ADVANCE_WARNING_SENSOR):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{mock_tracker_entry.unique_id}-{sensor}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


async def test_device_tracker_missing_during_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_tracker_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an update failure when the tracker state disappears."""
    mock_dwdwfsapi.data_valid = True
    mock_tracker_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker",
        mock_tracker_entry.domain,
        "uuid",
        suggested_object_id="test_gps",
        config_entry=mock_tracker_entry,
    )
    hass.states.async_set(
        mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
    await hass.async_block_till_done()
    hass.states.async_remove(mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER])

    coordinator = mock_tracker_entry.runtime_data
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "position_error"
    cause = coordinator.last_exception.__cause__
    assert isinstance(cause, EntityNotFoundError)
    assert cause.translation_domain == DOMAIN
    assert cause.translation_key == "entity_not_found"
    assert cause.translation_placeholders == {"entity_id": "device_tracker.test_gps"}
    for sensor in (CURRENT_WARNING_SENSOR, ADVANCE_WARNING_SENSOR):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{mock_tracker_entry.unique_id}-{sensor}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


async def test_device_tracker_moved(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_tracker_entry: MockConfigEntry,
    mock_dwdwfsapi: MagicMock,
    mock_dwdwfsapi_class: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recreating the API when the device tracker moves."""
    mock_dwdwfsapi.data_valid = True
    mock_tracker_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker",
        mock_tracker_entry.domain,
        "uuid",
        suggested_object_id="test_gps",
        config_entry=mock_tracker_entry,
    )
    tracker_id = mock_tracker_entry.data[CONF_REGION_DEVICE_TRACKER]
    hass.states.async_set(
        tracker_id,
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    await hass.config_entries.async_setup(mock_tracker_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(
        tracker_id,
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.19,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )
    new_api = MagicMock()
    new_api.data_valid = True
    mock_dwdwfsapi_class.reset_mock()
    mock_dwdwfsapi_class.return_value = new_api
    coordinator = mock_tracker_entry.runtime_data
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_dwdwfsapi_class.assert_called_once_with(
        identifier=(50.19, 7.610263), timeout=30.0
    )
    assert coordinator.api is new_api


async def test_filter_expired_warnings(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_dwdwfsapi: MagicMock,
    mock_identifier_entry: MockConfigEntry,
) -> None:
    """Test expired-warning filtering."""
    now = dt_util.utcnow()
    mock_dwdwfsapi.data_valid = True
    mock_dwdwfsapi.warncell_id = mock_identifier_entry.data[CONF_REGION_IDENTIFIER]
    mock_dwdwfsapi.warncell_name = "Test region"
    mock_dwdwfsapi.current_warnings = [
        _warning(4, now - timedelta(minutes=30)),
        _warning(2, now + timedelta(minutes=30)),
        _warning(3, None),
    ]
    mock_dwdwfsapi.expected_warnings = []

    await init_integration(hass, mock_identifier_entry)

    entity_id = entity_registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{mock_identifier_entry.unique_id}-{CURRENT_WARNING_SENSOR}",
    )
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "3"
    assert state.attributes[ATTR_WARNING_COUNT] == 2
    assert state.attributes["warning_1_name"] == "Warning 2"
    assert state.attributes["warning_2_name"] == "Warning 3"


async def test_no_warnings(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_dwdwfsapi: MagicMock,
    mock_identifier_entry: MockConfigEntry,
) -> None:
    """Test sensors when the API returns no warning data."""
    mock_dwdwfsapi.data_valid = True
    mock_dwdwfsapi.current_warnings = None
    mock_dwdwfsapi.expected_warnings = None

    await init_integration(hass, mock_identifier_entry)

    entity_id = entity_registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{mock_identifier_entry.unique_id}-{CURRENT_WARNING_SENSOR}",
    )
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"
    assert state.attributes[ATTR_WARNING_COUNT] == 0
