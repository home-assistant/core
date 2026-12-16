"""Test Device Tracker config entry things."""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import patch

import attr
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant.components.device_tracker import (
    CONF_ASSOCIATED_ZONE,
    CONNECTED_DEVICE_REGISTERED,
    DOMAIN,
    BaseScannerEntity,
    BaseTrackerEntity,
    ConnectedDeviceData,
    DeviceTrackerEntityCapabilityAttribute,
    DeviceTrackerEntityStateAttribute,
    ScannerEntity,
    ScannerEntityStateAttribute,
    SourceType,
    TrackerEntity,
    TrackerEntityStateAttribute,
    TrackingType,
)
from homeassistant.components.zone import ZoneEntityStateAttribute
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigSubentryData,
)
from homeassistant.const import (
    ATTR_BATTERY_LEVEL,
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.setup import async_setup_component

from tests.components.zone.common import async_set_improved_presence_detection

TEST_DOMAIN = "test"
TEST_MAC_ADDRESS = "12:34:56:AB:CD:EF"


class MockFlow(ConfigFlow):
    """Test flow."""


@pytest.fixture(autouse=True)
def config_flow_fixture(hass: HomeAssistant) -> Generator[None]:
    """Mock config flow."""
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")

    with mock_config_flow(TEST_DOMAIN, MockFlow):
        yield


@pytest.fixture(autouse=True)
def mock_setup_integration(hass: HomeAssistant) -> None:
    """Fixture to set up a mock integration."""

    async def async_setup_entry_init(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Set up test config entry."""
        await hass.config_entries.async_forward_entry_setups(
            config_entry, [Platform.DEVICE_TRACKER]
        )

    async def async_unload_entry_init(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
    ) -> None:
        await hass.config_entries.async_unload_platforms(
            config_entry, [Platform.DEVICE_TRACKER]
        )

    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")
    mock_integration(
        hass,
        MockModule(
            TEST_DOMAIN,
            async_setup_entry=async_setup_entry_init,
            async_unload_entry=async_unload_entry_init,
        ),
    )


@pytest.fixture(name="config_entry")
def config_entry_fixture(hass: HomeAssistant) -> MockConfigEntry:
    """Return the config entry used for the tests."""
    config_entry = MockConfigEntry(domain=TEST_DOMAIN)
    config_entry.add_to_hass(hass)
    return config_entry


async def create_mock_platform(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entities: list[Entity],
    config_subentry_id: str | None = None,
) -> MockConfigEntry:
    """Create a device tracker platform with the specified entities."""

    async def async_setup_entry_platform(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Set up test event platform via config entry."""
        async_add_entities(entities, config_subentry_id=config_subentry_id)

    mock_platform(
        hass,
        f"{TEST_DOMAIN}.{DOMAIN}",
        MockPlatform(async_setup_entry=async_setup_entry_platform),
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    return config_entry


@pytest.fixture(name="entity_id")
def entity_id_fixture() -> str:
    """Return the entity_id of the entity for the test."""
    return "device_tracker.entity1"


class MockTrackerEntity(TrackerEntity):
    """Test tracker entity."""

    def __init__(
        self,
        battery_level: int | None = None,
        in_zones: list[str] | None = None,
        location_name: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        location_accuracy: float = 0,
    ) -> None:
        """Initialize entity."""
        self._battery_level = battery_level
        self._in_zones = in_zones
        self._location_name = location_name
        self._latitude = latitude
        self._longitude = longitude
        self._location_accuracy = location_accuracy

    @property
    def battery_level(self) -> int | None:
        """Return the battery level of the device.

        Percentage from 0-100.
        """
        return self._battery_level

    @property
    def source_type(self) -> SourceType:
        """Return the source type, eg gps or router, of the device."""
        return SourceType.GPS

    @property
    def in_zones(self) -> list[str] | None:
        """Return the entity_id of zones the device is currently in."""
        return self._in_zones

    @property
    def location_name(self) -> str | None:
        """Return a location name for the current location of the device."""
        return self._location_name

    @property
    def latitude(self) -> float | None:
        """Return latitude value of the device."""
        return self._latitude

    @property
    def longitude(self) -> float | None:
        """Return longitude value of the device."""
        return self._longitude

    @property
    def location_accuracy(self) -> float:
        """Return the accuracy of the location in meters."""
        return self._location_accuracy

    @callback
    def set_location(
        self,
        location: tuple[float, float, float],
        in_zones: list[str] | None = None,
    ) -> None:
        """Report a new location and the zones reported by the device, if any."""
        self._latitude, self._longitude, self._location_accuracy = location
        self._in_zones = in_zones
        self.async_write_ha_state()

    @callback
    def set_available(self, available: bool) -> None:
        """Set the availability of the entity."""
        self._attr_available = available
        self.async_write_ha_state()


@pytest.fixture(name="battery_level")
def battery_level_fixture() -> int | None:
    """Return the battery level of the entity for the test."""
    return None


@pytest.fixture(name="in_zones")
def in_zones_fixture() -> list[str] | None:
    """Return the in_zones value of the entity for the test."""
    return None


@pytest.fixture(name="location_name")
def location_name_fixture() -> str | None:
    """Return the location_name of the entity for the test."""
    return None


@pytest.fixture(name="latitude")
def latitude_fixture() -> float | None:
    """Return the latitude of the entity for the test."""
    return None


@pytest.fixture(name="longitude")
def longitude_fixture() -> float | None:
    """Return the longitude of the entity for the test."""
    return None


@pytest.fixture(name="location_accuracy")
def accuracy_fixture() -> float:
    """Return the location accuracy of the entity for the test."""
    return 0


@pytest.fixture(name="tracker_entity")
def tracker_entity_fixture(
    entity_id: str,
    battery_level: int | None,
    in_zones: list[str] | None,
    location_name: str | None,
    latitude: float | None,
    longitude: float | None,
    location_accuracy: float = 0,
) -> MockTrackerEntity:
    """Create a test tracker entity."""
    entity = MockTrackerEntity(
        battery_level=battery_level,
        in_zones=in_zones,
        location_name=location_name,
        latitude=latitude,
        longitude=longitude,
        location_accuracy=location_accuracy,
    )
    entity.entity_id = entity_id
    return entity


class MockBaseScannerEntity(BaseScannerEntity):
    """Test base scanner entity."""

    def __init__(
        self,
        connected: bool | None = False,
        unique_id: str | None = None,
    ) -> None:
        """Initialize entity."""
        self._connected = connected
        self._unique_id = unique_id

    @property
    def should_poll(self) -> bool:
        """Return False for the test entity."""
        return False

    @property
    def source_type(self) -> SourceType:
        """Return the source type, eg gps or router, of the device."""
        return SourceType.BLUETOOTH_LE

    @property
    def is_connected(self) -> bool | None:
        """Return true if the device is connected to the network."""
        return self._connected

    @property
    def unique_id(self) -> str | None:
        """Return hostname of the device."""
        return self._unique_id

    @callback
    def set_connected(self, connected: bool | None) -> None:
        """Set connected state."""
        self._connected = connected
        self.async_write_ha_state()


@pytest.fixture(name="unique_id")
def unique_id_fixture() -> str | None:
    """Return the unique_id of the entity for the test."""
    return None


@pytest.fixture(name="base_scanner_entity")
def base_scanner_entity_fixture(
    entity_id: str,
    unique_id: str | None,
) -> MockBaseScannerEntity:
    """Create a test base scanner entity."""
    entity = MockBaseScannerEntity(
        unique_id=unique_id,
    )
    entity.entity_id = entity_id
    return entity


class MockScannerEntity(ScannerEntity):
    """Test scanner entity."""

    def __init__(
        self,
        ip_address: str | None = None,
        mac_address: str | None = None,
        hostname: str | None = None,
        connected: bool | None = False,
        unique_id: str | None = None,
        legacy: bool = False,
    ) -> None:
        """Initialize entity.

        Unless legacy, the entity describes its tracked device like a migrated
        integration.
        """
        self._ip_address = ip_address
        self._mac_address = mac_address
        self._hostname = hostname
        self._connected = connected
        self._unique_id = unique_id
        if mac_address is not None and not legacy:
            self._attr_device_info = dr.DeviceInfo(
                connections={(dr.CONNECTION_NETWORK_MAC, mac_address)},
                name=hostname or mac_address,
            )

    @property
    def should_poll(self) -> bool:
        """Return False for the test entity."""
        return False

    @property
    def source_type(self) -> SourceType:
        """Return the source type, eg gps or router, of the device."""
        return SourceType.ROUTER

    @property
    def ip_address(self) -> str | None:
        """Return the primary ip address of the device."""
        return self._ip_address

    @property
    def mac_address(self) -> str | None:
        """Return the mac address of the device."""
        return self._mac_address

    @property
    def hostname(self) -> str | None:
        """Return hostname of the device."""
        return self._hostname

    @property
    def is_connected(self) -> bool | None:
        """Return true if the device is connected to the network."""
        return self._connected

    @property
    def unique_id(self) -> str | None:
        """Return hostname of the device."""
        return self._unique_id or self._mac_address

    @callback
    def set_connected(self, connected: bool | None) -> None:
        """Set connected state."""
        self._connected = connected
        self.async_write_ha_state()


@pytest.fixture(name="ip_address")
def ip_address_fixture() -> str | None:
    """Return the ip_address of the entity for the test."""
    return None


@pytest.fixture(name="mac_address")
def mac_address_fixture() -> str | None:
    """Return the mac_address of the entity for the test."""
    return None


@pytest.fixture(name="hostname")
def hostname_fixture() -> str | None:
    """Return the hostname of the entity for the test."""
    return None


@pytest.fixture(name="scanner_entity")
def scanner_entity_fixture(
    entity_id: str,
    ip_address: str | None,
    mac_address: str | None,
    hostname: str | None,
    unique_id: str | None,
) -> MockScannerEntity:
    """Create a test scanner entity."""
    entity = MockScannerEntity(
        ip_address=ip_address,
        mac_address=mac_address,
        hostname=hostname,
        unique_id=unique_id,
    )
    entity.entity_id = entity_id
    return entity


async def test_load_unload_entry_base_scanner(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test loading and unloading a config entry with a device tracker entity."""
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    state = hass.states.get(entity_id)
    assert not state


async def test_load_unload_entry_scanner(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    scanner_entity: MockScannerEntity,
) -> None:
    """Test loading and unloading a config entry with a device tracker entity."""
    config_entry = await create_mock_platform(hass, config_entry, [scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    state = hass.states.get(entity_id)
    assert not state


async def test_load_unload_entry_tracker(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
) -> None:
    """Test loading and unloading a config entry with a device tracker entity."""
    config_entry = await create_mock_platform(hass, config_entry, [tracker_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    state = hass.states.get(entity_id)
    assert not state


def test_tracking_type_capability_attribute() -> None:
    """Test the tracking_type capability attribute set by each base class."""
    assert MockTrackerEntity().capability_attributes == {
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.POSITION
    }
    assert MockBaseScannerEntity().capability_attributes == {
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION
    }
    assert MockScannerEntity().capability_attributes == {
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION
    }


@pytest.mark.usefixtures("improved_presence_detection")
@pytest.mark.parametrize(
    (
        "battery_level",
        "in_zones",
        "location_name",
        "latitude",
        "longitude",
        "expected_state",
        "expected_attributes",
    ),
    [
        pytest.param(
            None,
            None,
            None,
            1.0,
            2.0,
            STATE_NOT_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                TrackerEntityStateAttribute.GPS_ACCURACY: 0,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
                EntityStateAttribute.LATITUDE: 1.0,
                EntityStateAttribute.LONGITUDE: 2.0,
            },
            id="lat_long_no_zone",
        ),
        pytest.param(
            None,
            None,
            None,
            50.0,
            60.0,
            STATE_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                TrackerEntityStateAttribute.GPS_ACCURACY: 0,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home"],
                EntityStateAttribute.LATITUDE: 50.0,
                EntityStateAttribute.LONGITUDE: 60.0,
            },
            id="lat_long_home",
        ),
        pytest.param(
            None,
            None,
            None,
            -50.0,
            -60.0,
            "other zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                TrackerEntityStateAttribute.GPS_ACCURACY: 0,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [
                    "zone.other_zone",
                    "zone.other_zone_larger",
                ],
                EntityStateAttribute.LATITUDE: -50.0,
                EntityStateAttribute.LONGITUDE: -60.0,
            },
            id="lat_long_other_zone",
        ),
        pytest.param(
            None,
            None,
            "zen_zone",
            None,
            None,
            "zen_zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
            },
            id="location_name",
        ),
        pytest.param(
            None,
            None,
            None,
            None,
            None,
            STATE_UNKNOWN,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
            },
            id="no_location",
        ),
        pytest.param(
            100,
            None,
            None,
            None,
            None,
            STATE_UNKNOWN,
            {
                ATTR_BATTERY_LEVEL: 100,
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
            },
            id="battery_only",
        ),
        pytest.param(
            None,
            ["zone.home"],
            None,
            None,
            None,
            STATE_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home"],
            },
            id="in_zones_home",
        ),
        pytest.param(
            None,
            ["zone.other_zone"],
            None,
            None,
            None,
            "other zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.other_zone"],
            },
            id="in_zones_other_zone",
        ),
        pytest.param(
            None,
            ["zone.other_zone_larger", "zone.other_zone"],
            None,
            None,
            None,
            "other zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [
                    "zone.other_zone",
                    "zone.other_zone_larger",
                ],
            },
            id="in_zones_multiple_sorted_by_radius",
        ),
        pytest.param(
            None,
            ["zone.does_not_exist", "zone.other_zone"],
            None,
            None,
            None,
            "other zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.other_zone"],
            },
            id="in_zones_filters_missing_zones",
        ),
        pytest.param(
            None,
            ["zone.does_not_exist"],
            None,
            None,
            None,
            STATE_NOT_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
            },
            id="in_zones_all_missing",
        ),
        pytest.param(
            None,
            ["zone.passive_small", "zone.other_zone"],
            None,
            None,
            None,
            "other zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [
                    "zone.passive_small",
                    "zone.other_zone",
                ],
            },
            id="in_zones_skips_passive_for_state",
        ),
        pytest.param(
            None,
            ["zone.passive_small"],
            None,
            None,
            None,
            STATE_NOT_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.passive_small"],
            },
            id="in_zones_only_passive",
        ),
        pytest.param(
            None,
            [],
            None,
            None,
            None,
            STATE_NOT_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
            },
            id="in_zones_empty",
        ),
        pytest.param(
            None,
            ["zone.home"],
            None,
            1.0,
            2.0,
            STATE_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                TrackerEntityStateAttribute.GPS_ACCURACY: 0,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home"],
                EntityStateAttribute.LATITUDE: 1.0,
                EntityStateAttribute.LONGITUDE: 2.0,
            },
            id="in_zones_wins_over_lat_long",
        ),
        pytest.param(
            None,
            [],
            None,
            50.0,
            60.0,
            STATE_NOT_HOME,
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                TrackerEntityStateAttribute.GPS_ACCURACY: 0,
                DeviceTrackerEntityStateAttribute.IN_ZONES: [],
                EntityStateAttribute.LATITUDE: 50.0,
                EntityStateAttribute.LONGITUDE: 60.0,
            },
            id="empty_in_zones_wins_over_lat_long",
        ),
        pytest.param(
            None,
            ["zone.home"],
            "zen_zone",
            None,
            None,
            "zen_zone",
            {
                DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.GPS,
                DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home"],
            },
            id="location_name_wins_over_in_zones",
        ),
    ],
)
async def test_tracker_entity_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
    expected_state: str,
    expected_attributes: dict[str, Any],
) -> None:
    """Test tracker entity state and state attributes."""
    config_entry = await create_mock_platform(hass, config_entry, [tracker_entity])
    assert config_entry.state is ConfigEntryState.LOADED
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 200,
        },
    )
    hass.states.async_set(
        "zone.other_zone",
        "0",
        {
            EntityStateAttribute.LATITUDE: -50.0,
            EntityStateAttribute.LONGITUDE: -60.0,
            ZoneEntityStateAttribute.RADIUS: 300,
        },
    )
    hass.states.async_set(
        "zone.other_zone_larger",
        "0",
        {
            EntityStateAttribute.LATITUDE: -50.0,
            EntityStateAttribute.LONGITUDE: -60.0,
            ZoneEntityStateAttribute.RADIUS: 500,
        },
    )
    hass.states.async_set(
        "zone.passive_small",
        "0",
        {
            EntityStateAttribute.LATITUDE: 10.0,
            EntityStateAttribute.LONGITUDE: 10.0,
            ZoneEntityStateAttribute.RADIUS: 50,
            ZoneEntityStateAttribute.PASSIVE: True,
        },
    )
    await hass.async_block_till_done()
    # Write state again to ensure the zone state is taken into account.
    tracker_entity.async_write_ha_state()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes == expected_attributes | {
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.POSITION
    }


# (latitude, longitude, accuracy) relative to a home zone at 50, 60 with radius 200
LOCATION_CONTAINED = (50.0, 60.0, 50)
# ~222 m from the zone center
LOCATION_OVERLAPPING = (50.002, 60.0, 100)
# ~1100 m from the zone center
LOCATION_SEPARATED = (50.01, 60.0, 0)
# (state, in_zones) of the tracker entity
AT_HOME = (STATE_HOME, ["zone.home"])
AWAY = (STATE_NOT_HOME, [])


async def _async_setup_tracker_at_home_zone(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tracker_entity: MockTrackerEntity,
) -> None:
    """Set up the tracker entity and the home zone."""
    await create_mock_platform(hass, config_entry, [tracker_entity])
    await hass.config.async_update(latitude=50.0, longitude=60.0, radius=200)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("improved_presence_detection", "expected_states"),
    [
        pytest.param(
            False,
            [AT_HOME, AT_HOME, AT_HOME, AWAY, AT_HOME],
            id="overlap",
        ),
        pytest.param(
            True,
            [AWAY, AT_HOME, AT_HOME, AWAY, AWAY],
            id="containment",
        ),
    ],
    indirect=["improved_presence_detection"],
)
@pytest.mark.usefixtures("improved_presence_detection")
async def test_tracker_entity_location_accuracy(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
    expected_states: list[tuple[str, list[str]]],
) -> None:
    """Test tracker entity zones with location accuracy.

    With improved presence detection, an overlapping accuracy circle keeps the
    previous zones.
    """
    await _async_setup_tracker_at_home_zone(hass, config_entry, tracker_entity)
    tracker_entity.set_location(LOCATION_SEPARATED)

    states = []
    for location in (
        LOCATION_OVERLAPPING,
        LOCATION_CONTAINED,
        LOCATION_OVERLAPPING,
        LOCATION_SEPARATED,
        LOCATION_OVERLAPPING,
    ):
        tracker_entity.set_location(location)
        state = hass.states.get(entity_id)
        states.append(
            (state.state, state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES])
        )

    assert states == expected_states


async def test_tracker_entity_improved_presence_detection_toggled(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
) -> None:
    """Test tracker entity zones are re-resolved when the labs feature is toggled."""
    await async_set_improved_presence_detection(hass, False)
    await _async_setup_tracker_at_home_zone(hass, config_entry, tracker_entity)
    tracker_entity.set_location(LOCATION_OVERLAPPING)
    assert hass.states.get(entity_id).state == STATE_HOME

    # The overlapping location no longer counts as inside, even though the
    # tracker was inside the zone before the feature was enabled
    await async_set_improved_presence_detection(hass, True)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    await async_set_improved_presence_detection(hass, False)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_HOME

    # A contained location is inside the zone with both methods
    tracker_entity.set_location(LOCATION_CONTAINED)
    await async_set_improved_presence_detection(hass, True)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_HOME


@pytest.mark.usefixtures("improved_presence_detection")
async def test_tracker_entity_unavailable_keeps_previous_zones(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
) -> None:
    """Test the previous zones survive the tracker entity being unavailable."""
    await _async_setup_tracker_at_home_zone(hass, config_entry, tracker_entity)
    tracker_entity.set_location(LOCATION_CONTAINED)
    tracker_entity.set_location(LOCATION_OVERLAPPING)

    tracker_entity.set_available(False)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    tracker_entity.set_available(True)
    state = hass.states.get(entity_id)
    assert (
        state.state,
        state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES],
    ) == AT_HOME


@pytest.mark.parametrize(
    ("in_zones", "location", "expected_state"),
    [
        pytest.param(
            ["zone.home"], LOCATION_SEPARATED, AT_HOME, id="in_zone_location_outside"
        ),
        pytest.param(
            ["zone.home"],
            LOCATION_OVERLAPPING,
            AT_HOME,
            id="in_zone_location_overlapping",
        ),
        pytest.param([], LOCATION_CONTAINED, AWAY, id="no_zone_location_inside"),
        pytest.param([], LOCATION_OVERLAPPING, AWAY, id="no_zone_location_overlapping"),
    ],
)
@pytest.mark.usefixtures("improved_presence_detection")
async def test_tracker_entity_in_zones_is_final(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
    in_zones: list[str],
    location: tuple[float, float, float],
    expected_state: tuple[str, list[str]],
) -> None:
    """Test zones reported by the device win over its location with both methods."""
    await _async_setup_tracker_at_home_zone(hass, config_entry, tracker_entity)

    tracker_entity.set_location(location, in_zones)

    state = hass.states.get(entity_id)
    assert (
        state.state,
        state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES],
    ) == expected_state


@pytest.mark.parametrize(
    ("improved_presence_detection", "in_zones", "expected_state"),
    [
        pytest.param(False, ["zone.home"], AT_HOME, id="overlap-in_zone"),
        pytest.param(True, ["zone.home"], AT_HOME, id="containment-in_zone"),
        pytest.param(False, [], AT_HOME, id="overlap-no_zone"),
        pytest.param(True, [], AWAY, id="containment-no_zone"),
    ],
    indirect=["improved_presence_detection"],
)
@pytest.mark.usefixtures("improved_presence_detection")
async def test_tracker_entity_reported_zones_are_previous_zones(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
    in_zones: list[str],
    expected_state: tuple[str, list[str]],
) -> None:
    """Test zones reported by the device resolve a later ambiguous location."""
    await _async_setup_tracker_at_home_zone(hass, config_entry, tracker_entity)
    tracker_entity.set_location(LOCATION_SEPARATED, in_zones)

    tracker_entity.set_location(LOCATION_OVERLAPPING)

    state = hass.states.get(entity_id)
    assert (
        state.state,
        state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES],
    ) == expected_state


async def _async_setup_person(hass: HomeAssistant, device_trackers: list[str]) -> None:
    """Set up a person tracked by the given device trackers."""
    assert await async_setup_component(
        hass,
        "person",
        {"person": [{"id": "1", "name": "Bob", "device_trackers": device_trackers}]},
    )
    await hass.async_block_till_done()


async def test_tracker_entity_improved_presence_detection_toggled_unchanged(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test toggling the labs feature doesn't write unchanged tracker states.

    Writing would bump last_updated, making the person pick another tracker.
    """
    phone = MockTrackerEntity()
    phone.entity_id = "device_tracker.phone"
    tablet = MockTrackerEntity()
    tablet.entity_id = "device_tracker.tablet"
    await async_set_improved_presence_detection(hass, False)
    await create_mock_platform(hass, config_entry, [phone, tablet])
    await hass.config.async_update(latitude=50.0, longitude=60.0, radius=200)
    await _async_setup_person(hass, ["device_tracker.tablet", "device_tracker.phone"])
    tablet.set_location(LOCATION_CONTAINED)
    phone.set_location(LOCATION_SEPARATED)
    await hass.async_block_till_done()
    tablet_state = hass.states.get("device_tracker.tablet")
    assert hass.states.get("person.bob").state == STATE_NOT_HOME

    await async_set_improved_presence_detection(hass, True)
    await hass.async_block_till_done()

    assert hass.states.get("device_tracker.tablet") == tablet_state
    person_state = hass.states.get("person.bob")
    assert person_state.state == STATE_NOT_HOME
    assert person_state.attributes["source"] == "device_tracker.phone"


@pytest.mark.parametrize(
    ("improved_presence_detection", "expected_states"),
    [
        pytest.param(
            False,
            [(STATE_HOME, "1"), (STATE_NOT_HOME, "0")],
            id="overlap",
        ),
        pytest.param(
            True,
            [(STATE_NOT_HOME, "0"), (STATE_HOME, "1")],
            id="containment",
        ),
    ],
    indirect=["improved_presence_detection"],
)
async def test_tracker_entity_zone_presence_detection_person(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    tracker_entity: MockTrackerEntity,
    improved_presence_detection: bool,
    expected_states: list[tuple[str, str]],
) -> None:
    """Test persons and zone person counts follow the zone presence detection."""
    await _async_setup_tracker_at_home_zone(hass, config_entry, tracker_entity)
    await _async_setup_person(hass, [entity_id])
    tracker_entity.set_location(LOCATION_OVERLAPPING)
    await hass.async_block_till_done()

    states = [(hass.states.get("person.bob").state, hass.states.get("zone.home").state)]

    await async_set_improved_presence_detection(hass, not improved_presence_detection)
    await hass.async_block_till_done()
    states.append(
        (hass.states.get("person.bob").state, hass.states.get("zone.home").state)
    )

    assert states == expected_states


async def test_base_scanner_entity_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test BaseScannerEntity based device tracker."""
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.attributes == {
        DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.BLUETOOTH_LE,
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION,
        DeviceTrackerEntityStateAttribute.IN_ZONES: [],
    }
    assert entity_state.state == STATE_NOT_HOME

    base_scanner_entity.set_connected(True)
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_HOME
    # No zone.home in the test state machine, so only the canonical home
    # entity_id is reported.
    assert entity_state.attributes == {
        DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.BLUETOOTH_LE,
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION,
        DeviceTrackerEntityStateAttribute.IN_ZONES: ["zone.home"],
    }

    base_scanner_entity.set_connected(None)
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_UNKNOWN
    # is_connected is None -> empty in_zones (always reported).
    assert entity_state.attributes == {
        DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.BLUETOOTH_LE,
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION,
        DeviceTrackerEntityStateAttribute.IN_ZONES: [],
    }


@pytest.mark.parametrize(
    ("zones", "expected_in_zones"),
    [
        pytest.param(
            [("zone.home", 50.0, 60.0, 100)],
            ["zone.home"],
            id="home_only",
        ),
        pytest.param(
            [
                ("zone.home", 50.0, 60.0, 100),
                ("zone.neighborhood", 50.0, 60.0, 500),
            ],
            ["zone.home", "zone.neighborhood"],
            id="strictly_containing_zone",
        ),
        pytest.param(
            [
                ("zone.home", 50.0, 60.0, 100),
                ("zone.huge", 50.0, 60.0, 10000),
                ("zone.medium", 50.0, 60.0, 500),
            ],
            ["zone.home", "zone.medium", "zone.huge"],
            id="multiple_containing_zones_sorted_by_radius",
        ),
        pytest.param(
            [
                ("zone.home", 50.0, 60.0, 100),
                ("zone.tiny", 50.0, 60.0, 50),
            ],
            ["zone.home"],
            id="zone_smaller_than_home_excluded",
        ),
        pytest.param(
            [
                ("zone.home", 50.0, 60.0, 100),
                ("zone.equal", 50.0, 60.0, 100),
            ],
            # Same center and radius as home: included under the <= predicate.
            # zone.home stays first because the strict-result zone.home entry
            # is filtered out, and zone.equal is the next entry.
            ["zone.home", "zone.equal"],
            id="zone_equal_to_home_included",
        ),
        pytest.param(
            [
                ("zone.home", 50.0, 60.0, 100),
                # Small offset, the home zone is fully inside
                # the other zone (~330m + 100 < 500).
                ("zone.nearby", 50.0030, 60.0, 500),
                # Offset by enough that the home zone is not fully inside
                # the other zone (~440m + 100 > 500).
                ("zone.further_away", 50.0040, 60.0, 500),
                # Offset by a very large amount, no overlap
                # the other zone (~130km + 100 > 500).
                ("zone.faraway", 51.0, 61.0, 500),
            ],
            ["zone.home", "zone.nearby"],
            id="offset_zone_excluded",
        ),
    ],
)
async def test_base_scanner_entity_in_zones_when_connected(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
    zones: list[tuple[str, float, float, int]],
    expected_in_zones: list[str],
) -> None:
    """Test in_zones content for a connected BaseScannerEntity across zone setups."""
    base_scanner_entity._connected = True

    for entity, latitude, longitude, radius in zones:
        hass.states.async_set(
            entity,
            "0",
            {
                EntityStateAttribute.LATITUDE: latitude,
                EntityStateAttribute.LONGITUDE: longitude,
                ZoneEntityStateAttribute.RADIUS: radius,
            },
        )
    await hass.async_block_till_done()

    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_HOME
    assert entity_state.attributes == {
        DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.BLUETOOTH_LE,
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION,
        DeviceTrackerEntityStateAttribute.IN_ZONES: expected_in_zones,
    }


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_option(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test the associated_zone entity option overrides which zone in_zones reports.

    The scanner reports being connected to a non-default zone; state and in_zones
    must follow the configured zone, and a zone enclosing the configured one is
    included in in_zones too.
    """
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    hass.states.async_set(
        "zone.kitchen",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 50,
        },
    )
    await hass.async_block_till_done()

    base_scanner_entity._connected = True

    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    # Default: no option set -> associated with zone.home.
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_HOME
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == [
        "zone.home"
    ]

    # Set the option -> associated_zone replaces zone.home; zone.home now shows
    # up via the enclosing-zones lookup.
    entity_registry.async_update_entity_options(
        entity_id,
        DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.kitchen"},
    )
    await hass.async_block_till_done()

    assert base_scanner_entity._scanner_option_associated_zone == "zone.kitchen"

    entity_state = hass.states.get(entity_id)
    assert entity_state
    # zone.kitchen is the configured zone -> state is the zone's name.
    assert entity_state.state == "kitchen"
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == [
        "zone.kitchen",
        "zone.home",
    ]

    # Clearing the option falls back to zone.home.
    entity_registry.async_update_entity_options(entity_id, DOMAIN, None)
    await hass.async_block_till_done()

    assert base_scanner_entity._scanner_option_associated_zone == "zone.home"

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_HOME
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == [
        "zone.home"
    ]


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_removed_after_set(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test scanner state and repair issue when associated zone is removed.

    When the user picks a zone via the associated_zone option and then deletes
    that zone, the scanner falls back to ``state == "unknown"`` and a repair
    issue is opened prompting the user to reconfigure.
    """
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    hass.states.async_set(
        "zone.kitchen",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 50,
        },
    )
    await hass.async_block_till_done()

    base_scanner_entity._connected = True

    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_registry.async_update_entity_options(
        entity_id,
        DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.kitchen"},
    )
    await hass.async_block_till_done()

    # Sanity check before removal.
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == "kitchen"
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == [
        "zone.kitchen",
        "zone.home",
    ]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    issue_id = f"associated_zone_missing_{entity_entry.id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # Remove the associated zone.
    hass.states.async_remove("zone.kitchen")
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_UNKNOWN
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == []
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "associated_zone_missing"
    assert issue.translation_placeholders == {
        "entity_id": entity_id,
        "zone": "zone.kitchen",
    }

    # Restore the zone -> issue is cleared, state recovers.
    hass.states.async_set(
        "zone.kitchen",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 50,
        },
    )
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == "kitchen"
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == [
        "zone.kitchen",
        "zone.home",
    ]
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_entity_id_changed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test the associated zone repair issue and listener survive an entity_id change."""
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    kitchen_attributes = {
        EntityStateAttribute.LATITUDE: 50.0,
        EntityStateAttribute.LONGITUDE: 60.0,
        ZoneEntityStateAttribute.RADIUS: 50,
    }
    hass.states.async_set("zone.kitchen", "0", kitchen_attributes)
    base_scanner_entity._connected = True
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    entity_registry.async_update_entity_options(
        entity_id, DOMAIN, {CONF_ASSOCIATED_ZONE: "zone.kitchen"}
    )
    hass.states.async_remove("zone.kitchen")
    await hass.async_block_till_done()
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    issue_id = f"associated_zone_missing_{entity_entry.id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.translation_placeholders == {
        "entity_id": entity_id,
        "zone": "zone.kitchen",
    }

    entity_registry.async_update_entity(
        entity_id, new_entity_id="device_tracker.renamed"
    )
    await hass.async_block_till_done()

    assert base_scanner_entity.entity_id == "device_tracker.renamed"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.translation_placeholders == {
        "entity_id": "device_tracker.renamed",
        "zone": "zone.kitchen",
    }

    # The zone listener survived the entity_id change
    hass.states.async_set("zone.kitchen", "0", kitchen_attributes)
    await hass.async_block_till_done()
    entity_state = hass.states.get("device_tracker.renamed")
    assert entity_state
    assert entity_state.state == "kitchen"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    hass.states.async_remove("zone.kitchen")
    await hass.async_block_till_done()
    entity_state = hass.states.get("device_tracker.renamed")
    assert entity_state
    assert entity_state.state == STATE_UNKNOWN
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.translation_placeholders == {
        "entity_id": "device_tracker.renamed",
        "zone": "zone.kitchen",
    }


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_missing_at_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test repair issue is created when the configured zone is missing at setup."""
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    await hass.async_block_till_done()

    # Pre-register the entity option pointing at a zone that does not exist.
    entity_entry = entity_registry.async_get_or_create(
        DOMAIN,
        TEST_DOMAIN,
        base_scanner_entity.unique_id,
        suggested_object_id="entity1",
    )
    entity_registry.async_update_entity_options(
        entity_id,
        DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.never_existed"},
    )

    base_scanner_entity._connected = True
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_UNKNOWN
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == []
    issue_id = f"associated_zone_missing_{entity_entry.id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {
        "entity_id": entity_id,
        "zone": "zone.never_existed",
    }


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_issue_cleared_on_option_change(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test the repair issue is cleared when the user clears the option."""
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    await hass.async_block_till_done()

    base_scanner_entity._connected = True
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_registry.async_update_entity_options(
        entity_id,
        DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.never_existed"},
    )
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    issue_id = f"associated_zone_missing_{entity_entry.id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Clearing the option restores the default and clears the repair issue.
    entity_registry.async_update_entity_options(entity_id, DOMAIN, None)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_HOME


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_issue_cleared_on_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test the repair issue is cleared when the entity is removed from hass."""
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    await hass.async_block_till_done()

    base_scanner_entity._connected = True
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_registry.async_update_entity_options(
        entity_id,
        DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.never_existed"},
    )
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    issue_id = f"associated_zone_missing_{entity_entry.id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("unique_id", ["unique_scanner"])
async def test_base_scanner_entity_associated_zone_option_set_before_add(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    base_scanner_entity: MockBaseScannerEntity,
) -> None:
    """Test associated_zone option set before the entity is added is honored."""
    hass.states.async_set(
        "zone.home",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 1000,
        },
    )
    hass.states.async_set(
        "zone.kitchen",
        "0",
        {
            EntityStateAttribute.LATITUDE: 50.0,
            EntityStateAttribute.LONGITUDE: 60.0,
            ZoneEntityStateAttribute.RADIUS: 50,
        },
    )
    await hass.async_block_till_done()

    # Pre-register the entity with the option set before the platform is set up.
    entity_registry.async_get_or_create(
        DOMAIN,
        TEST_DOMAIN,
        base_scanner_entity.unique_id,
        suggested_object_id="entity1",
    )
    entity_registry.async_update_entity_options(
        entity_id,
        DOMAIN,
        {CONF_ASSOCIATED_ZONE: "zone.kitchen"},
    )

    base_scanner_entity._connected = True
    config_entry = await create_mock_platform(hass, config_entry, [base_scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    assert base_scanner_entity._scanner_option_associated_zone == "zone.kitchen"

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == "kitchen"
    assert entity_state.attributes[DeviceTrackerEntityStateAttribute.IN_ZONES] == [
        "zone.kitchen",
        "zone.home",
    ]


@pytest.mark.parametrize(
    ("ip_address", "mac_address", "hostname"),
    [("0.0.0.0", "ad:de:ef:be:ed:fe", "test.hostname.org")],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_scanner_entity_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
    ip_address: str,
    mac_address: str,
    hostname: str,
    scanner_entity: MockScannerEntity,
) -> None:
    """Test ScannerEntity based device tracker."""
    config_entry = await create_mock_platform(hass, config_entry, [scanner_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.attributes == {
        DeviceTrackerEntityStateAttribute.SOURCE_TYPE: SourceType.ROUTER,
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.CONNECTION,
        DeviceTrackerEntityStateAttribute.IN_ZONES: [],
        ScannerEntityStateAttribute.IP: ip_address,
        ScannerEntityStateAttribute.MAC: mac_address,
        ScannerEntityStateAttribute.HOST_NAME: hostname,
        EntityStateAttribute.FRIENDLY_NAME: hostname,
    }
    assert entity_state.state == STATE_NOT_HOME

    scanner_entity.set_connected(True)
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_HOME

    scanner_entity.set_connected(None)
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert entity_state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("ip_address", "mac_address", "hostname"),
    [("0.0.0.0", "ad:de:ef:be:ed:fe", "test.hostname.org")],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_scanner_entity_entity_id_changed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    scanner_entity: MockScannerEntity,
) -> None:
    """Test a scanner entity's entity_id is changed in place."""
    config_entry = await create_mock_platform(hass, config_entry, [scanner_entity])
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry

    with (
        patch.object(
            ScannerEntity, "async_prepare_to_add_to_hass", autospec=True
        ) as mock_prepare,
        patch.object(
            ScannerEntity, "async_internal_added_to_hass", autospec=True
        ) as mock_internal_added,
    ):
        entity_registry.async_update_entity(
            entity_id, new_entity_id="device_tracker.renamed"
        )
        await hass.async_block_till_done()

    mock_prepare.assert_not_called()
    mock_internal_added.assert_not_called()
    assert hass.states.get(entity_id) is None
    entity_state = hass.states.get("device_tracker.renamed")
    assert entity_state
    assert entity_state.state == STATE_NOT_HOME
    new_entry = entity_registry.async_get("device_tracker.renamed")
    assert new_entry
    assert new_entry.device_id == entity_entry.device_id


def test_tracker_entity() -> None:
    """Test coverage for base TrackerEntity class."""
    entity = TrackerEntity()
    assert entity.source_type is SourceType.GPS
    assert entity.in_zones is None
    assert entity.latitude is None
    assert entity.longitude is None
    assert entity.location_name is None
    assert entity.state is None
    assert entity.battery_level is None
    assert entity.should_poll is False
    assert entity.force_update is True
    assert entity.location_accuracy == 0

    class MockEntity(TrackerEntity):
        """Mock tracker class."""

        def __init__(self) -> None:
            """Initialize."""
            self.is_polling = False

        @property
        def should_poll(self) -> bool:
            """Return False for the test entity."""
            return self.is_polling

    test_entity = MockEntity()

    assert test_entity.force_update

    test_entity.is_polling = True

    assert not test_entity.force_update


def test_base_scanner_entity() -> None:
    """Test coverage for base BaseScannerEntity entity class."""
    entity = BaseScannerEntity()
    with pytest.raises(NotImplementedError):
        entity.source_type  # noqa: B018
    with pytest.raises(NotImplementedError):
        entity.is_connected  # noqa: B018
    with pytest.raises(NotImplementedError):
        entity.state  # noqa: B018
    assert entity.battery_level is None


def test_scanner_entity() -> None:
    """Test coverage for base ScannerEntity entity class."""
    entity = ScannerEntity()
    assert entity.source_type is SourceType.ROUTER
    with pytest.raises(NotImplementedError):
        entity.is_connected  # noqa: B018
    with pytest.raises(NotImplementedError):
        entity.state  # noqa: B018
    assert entity.battery_level is None
    assert entity.ip_address is None
    assert entity.mac_address is None
    assert entity.hostname is None

    class MockEntity(ScannerEntity):
        """Mock scanner class."""

        def __init__(self) -> None:
            """Initialize."""
            self.mock_mac_address: str | None = None

        @property
        def mac_address(self) -> str | None:
            """Return the mac address of the device."""
            return self.mock_mac_address

    test_entity = MockEntity()

    assert test_entity.unique_id is None

    test_entity.mock_mac_address = TEST_MAC_ADDRESS

    assert test_entity.unique_id == TEST_MAC_ADDRESS


def test_base_tracker_entity() -> None:
    """Test coverage for base BaseTrackerEntity entity class."""
    entity = BaseTrackerEntity()
    with pytest.raises(NotImplementedError):
        entity.source_type  # noqa: B018
    assert entity.battery_level is None
    with pytest.raises(NotImplementedError):
        entity.state_attributes  # noqa: B018


def test_battery_level_override_deprecation_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that overriding battery_level in a subclass logs a warning."""
    error_message = "is overriding the deprecated battery_level property"

    caplog.clear()

    class _SubclassWithOverride(TrackerEntity):
        @property
        def battery_level(self) -> int | None:
            return 50

    assert error_message in caplog.text
    assert _SubclassWithOverride.__name__ in caplog.text

    # No warning for a subclass that does not override battery_level
    caplog.clear()

    class _SubclassWithoutOverride(TrackerEntity):
        pass

    assert error_message not in caplog.text


async def test_attr_location_name_deprecation_warning(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that setting _attr_location_name logs a deprecation warning."""
    error_message = "is setting the deprecated _attr_location_name attribute"

    class _Subclass(TrackerEntity):
        pass

    # No warning when _attr_location_name is unset (default None)
    entity_no_attr = _Subclass()
    entity_no_attr.hass = hass
    assert entity_no_attr.location_name is None
    assert error_message not in caplog.text

    # Warning fires when _attr_location_name has a non-None value
    entity = _Subclass()
    entity.hass = hass
    entity._attr_location_name = "the_zone"
    caplog.clear()
    assert entity.location_name == "the_zone"
    assert error_message in caplog.text

    # Warning does not fire again on subsequent access for the same instance
    caplog.clear()
    assert entity.location_name == "the_zone"
    assert error_message not in caplog.text

    # Warning is suppressed for this instance even after the cached value is
    # invalidated by a subsequent _attr_location_name assignment.
    entity._attr_location_name = "another_zone"
    caplog.clear()
    assert entity.location_name == "another_zone"
    assert error_message not in caplog.text

    # A fresh instance warns once again
    entity_new = _Subclass()
    entity_new.hass = hass
    entity_new._attr_location_name = "the_zone"
    caplog.clear()
    assert entity_new.location_name == "the_zone"
    assert error_message in caplog.text


def test_location_name_override_deprecation_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that overriding location_name in a subclass logs a warning."""
    error_message = "is overriding the deprecated location_name property"

    caplog.clear()

    class _SubclassWithOverride(TrackerEntity):
        @property
        def location_name(self) -> str | None:
            return "custom"

    assert error_message in caplog.text
    assert _SubclassWithOverride.__name__ in caplog.text

    # No warning for a subclass that does not override location_name
    caplog.clear()

    class _SubclassWithoutOverride(TrackerEntity):
        pass

    assert error_message not in caplog.text


@pytest.mark.parametrize(
    ("mac_address", "unique_id"), [(TEST_MAC_ADDRESS, f"{TEST_MAC_ADDRESS}_yo1")]
)
async def test_scanner_entity_not_enabled_when_mac_becomes_known(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    scanner_entity: MockScannerEntity,
    entity_id: str,
    mac_address: str,
    unique_id: str,
) -> None:
    """Test a tracker stays disabled when another integration adds its device."""
    await create_mock_platform(hass, config_entry, [scanner_entity])

    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac_address)},
        identifiers={("other", "x")},
    )
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION


@pytest.fixture
def allow_deprecated_device_registry_apis() -> Generator[None]:
    """Allow tests to call the deprecated device registry APIs without raising.

    A restored composite device can only be retrieved with async_get_device, so tests
    exercising composite devices keep calling it; downgrade the deprecation report to a
    log instead of raising.
    """
    real_report_usage = dr.report_usage

    def _log_only(what: str, **kwargs: Any) -> None:
        kwargs["core_behavior"] = dr.ReportBehavior.LOG
        kwargs["core_integration_behavior"] = dr.ReportBehavior.LOG
        kwargs["custom_integration_behavior"] = dr.ReportBehavior.LOG
        real_report_usage(what, **kwargs)

    with patch.object(dr, "report_usage", _log_only):
        yield


@pytest.mark.usefixtures("allow_deprecated_device_registry_apis")
async def test_scanner_entity_attaches_to_split_of_composite_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a scanner entity attaches to its config entry's split device."""
    mac = TEST_MAC_ADDRESS
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    old_id = "composite00000000000000000000000"
    own_split = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        identifiers={(TEST_DOMAIN, "own")},
    )
    other_split = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        identifiers={("other", "x")},
    )
    # Simulate a migration split: both devices share the pre-migration composite id
    device_registry._devices[own_split.id] = attr.evolve(
        own_split, composite_device_id=old_id
    )
    device_registry._devices[other_split.id] = attr.evolve(
        other_split, composite_device_id=old_id
    )
    # async_get_device now resolves the shared MAC to the synthesized composite
    composite = device_registry.async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, mac)}
    )
    assert composite is not None
    assert composite.id == old_id
    assert old_id not in device_registry._devices

    scanner_entity = MockScannerEntity(mac_address=mac, unique_id=f"{mac}_scanner")
    scanner_entity.entity_id = "device_tracker.composite_scanner"
    await create_mock_platform(hass, config_entry, [scanner_entity])

    # Attached to its own split, not the un-assignable composite id
    entity_entry = entity_registry.async_get("device_tracker.composite_scanner")
    assert entity_entry is not None
    assert entity_entry.device_id == own_split.id


@pytest.mark.usefixtures("allow_deprecated_device_registry_apis")
async def test_scanner_entity_composite_device_without_own_split(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A composite with no split owned by the scanner's config entry.

    The tracked device is known to other integrations, so the scanner registers
    its own device instead of attaching to another config entry's split.
    """
    mac = TEST_MAC_ADDRESS
    other_entry_1 = MockConfigEntry(domain="other_1")
    other_entry_1.add_to_hass(hass)
    other_entry_2 = MockConfigEntry(domain="other_2")
    other_entry_2.add_to_hass(hass)
    old_id = "composite00000000000000000000000"
    # Both splits belong to other config entries, none to the scanner's
    for entry, identifier in ((other_entry_1, "one"), (other_entry_2, "two")):
        split = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
            identifiers={("other", identifier)},
        )
        device_registry._devices[split.id] = attr.evolve(
            split, composite_device_id=old_id
        )
    composite = device_registry.async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, mac)}
    )
    assert composite is not None
    assert composite.id == old_id
    assert old_id not in device_registry._devices

    scanner_entity = MockScannerEntity(mac_address=mac, unique_id=f"{mac}_scanner")
    scanner_entity.entity_id = "device_tracker.composite_scanner"
    await create_mock_platform(hass, config_entry, [scanner_entity])

    # The scanner registers its own device instead of using a foreign split
    entity_entry = entity_registry.async_get("device_tracker.composite_scanner")
    assert entity_entry is not None
    assert entity_entry.device_id is not None
    own_device = device_registry.async_get(entity_entry.device_id)
    assert own_device is not None
    assert own_device.config_entry_id == config_entry.entry_id


async def test_scanner_entity_attaches_to_own_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the scanner reuses its config entry's device when several share the MAC."""
    mac = TEST_MAC_ADDRESS
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        identifiers={("other", "x")},
    )
    own_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
    )

    scanner_entity = MockScannerEntity(mac_address=mac, unique_id=f"{mac}_scanner")
    scanner_entity.entity_id = "device_tracker.shared_mac_scanner"
    await create_mock_platform(hass, config_entry, [scanner_entity])

    entity_entry = entity_registry.async_get("device_tracker.shared_mac_scanner")
    assert entity_entry is not None
    assert entity_entry.device_id == own_device.id


@pytest.mark.parametrize(
    ("hostname", "expected_device_name"),
    [
        pytest.param("tracked-host", "tracked-host", id="hostname"),
        pytest.param(None, TEST_MAC_ADDRESS, id="no-hostname-falls-back-to-mac"),
    ],
)
async def test_scanner_entity_registers_own_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    hostname: str | None,
    expected_device_name: str,
) -> None:
    """Test the scanner registers its own device when the MAC is known elsewhere."""
    mac = TEST_MAC_ADDRESS
    foreign_ids = set()
    for domain in ("other_1", "other_2"):
        entry = MockConfigEntry(domain=domain)
        entry.add_to_hass(hass)
        foreign_ids.add(
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                connections={(dr.CONNECTION_NETWORK_MAC, mac)},
                identifiers={(domain, "x")},
            ).id
        )

    scanner_entity = MockScannerEntity(
        mac_address=mac, hostname=hostname, unique_id=f"{mac}_scanner"
    )
    scanner_entity.entity_id = "device_tracker.shared_mac_scanner"
    await create_mock_platform(hass, config_entry, [scanner_entity])

    entity_entry = entity_registry.async_get("device_tracker.shared_mac_scanner")
    assert entity_entry is not None
    assert entity_entry.device_id is not None
    assert entity_entry.device_id not in foreign_ids
    own_device = device_registry.async_get(entity_entry.device_id)
    assert own_device is not None
    assert own_device.config_entry_id == config_entry.entry_id
    assert own_device.connections == {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))}
    assert own_device.name == expected_device_name


async def test_scanner_entity_own_device_in_subentry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the scanner's own device is created in the entity's config subentry."""
    mac = TEST_MAC_ADDRESS
    subentry_id = "mock-subentry-id"
    config_entry = MockConfigEntry(
        domain=TEST_DOMAIN,
        subentries_data=(
            ConfigSubentryData(
                data={},
                subentry_id=subentry_id,
                subentry_type="test",
                title="Mock subentry",
                unique_id=None,
            ),
        ),
    )
    config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        identifiers={("other", "x")},
    )

    scanner_entity = MockScannerEntity(mac_address=mac, unique_id=f"{mac}_scanner")
    scanner_entity.entity_id = "device_tracker.subentry_scanner"
    await create_mock_platform(
        hass, config_entry, [scanner_entity], config_subentry_id=subentry_id
    )

    entity_entry = entity_registry.async_get("device_tracker.subentry_scanner")
    assert entity_entry is not None
    assert entity_entry.config_subentry_id == subentry_id
    assert entity_entry.device_id is not None
    own_device = device_registry.async_get(entity_entry.device_id)
    assert own_device is not None
    assert own_device.config_entry_id == config_entry.entry_id
    assert own_device.config_subentry_id == subentry_id


async def test_scanner_entity_prunes_composite_identifiers(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test re-registration prunes composite relics from the scanner's split device.

    Splits of a pre-migration composite keep the identifiers and connections copied
    from the composite until the owning config entry re-registers the device; the
    scanner's registration provides only the MAC connection, dropping the rest.
    """
    mac = TEST_MAC_ADDRESS
    own_split = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, mac)},
        identifiers={("other", "copied-identifier")},
    )
    device_registry._devices[own_split.id] = attr.evolve(
        own_split,
        composite_device_id="composite00000000000000000000000",
        has_composite_identifiers=True,
    )

    scanner_entity = MockScannerEntity(mac_address=mac, unique_id=f"{mac}_scanner")
    scanner_entity.entity_id = "device_tracker.composite_scanner"
    await create_mock_platform(hass, config_entry, [scanner_entity])

    entity_entry = entity_registry.async_get("device_tracker.composite_scanner")
    assert entity_entry is not None
    assert entity_entry.device_id == own_split.id
    device = device_registry.async_get(own_split.id)
    assert device is not None
    assert device.identifiers == set()
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))}


async def test_scanner_entity_device_info(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the integration's device info describes the tracked device as is."""
    router = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(TEST_DOMAIN, "router")},
    )
    scanner_entity = MockScannerEntity(
        mac_address=TEST_MAC_ADDRESS, hostname="printer-01"
    )
    scanner_entity._attr_has_entity_name = True
    scanner_entity._attr_name = None
    scanner_entity._attr_device_info = dr.DeviceInfo(
        connections={(dr.CONNECTION_NETWORK_MAC, TEST_MAC_ADDRESS)},
        model="LaserJet",
        name="Office printer",
        via_device_id=router.id,
    )
    with patch(
        "homeassistant.components.device_tracker.entity.report_usage"
    ) as mock_report_usage:
        await create_mock_platform(hass, config_entry, [scanner_entity])

    mock_report_usage.assert_not_called()
    entity_entry = entity_registry.async_get("device_tracker.office_printer")
    assert entity_entry is not None
    assert entity_entry.original_name is None
    assert entity_entry.device_id is not None
    device = device_registry.async_get(entity_entry.device_id)
    assert device is not None
    assert device.connections == {
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(TEST_MAC_ADDRESS))
    }
    assert device.model == "LaserJet"
    assert device.name == "Office printer"
    assert device.via_device_id == router.id


@pytest.mark.parametrize(
    ("hostname", "expected_device_name"),
    [
        pytest.param("printer-01", "printer-01", id="hostname"),
        pytest.param(None, TEST_MAC_ADDRESS, id="mac-address"),
    ],
)
async def test_scanner_entity_default_device_info_new_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    hostname: str | None,
    expected_device_name: str,
) -> None:
    """Test a tracker without device info gets a default device, with a warning."""
    scanner_entity = MockScannerEntity(
        mac_address=TEST_MAC_ADDRESS,
        hostname=hostname,
        unique_id="scanner",
        legacy=True,
    )
    with patch(
        "homeassistant.components.device_tracker.entity.report_usage"
    ) as mock_report_usage:
        await create_mock_platform(hass, config_entry, [scanner_entity])

    mock_report_usage.assert_called_once()
    assert mock_report_usage.call_args.kwargs["integration_domain"] == TEST_DOMAIN
    assert mock_report_usage.call_args.kwargs["breaks_in_ha_version"] == "2027.11.0"
    entity_id = entity_registry.async_get_entity_id(DOMAIN, TEST_DOMAIN, "scanner")
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id is not None
    device = device_registry.async_get(entity_entry.device_id)
    assert device is not None
    assert device.connections == {
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(TEST_MAC_ADDRESS))
    }
    assert device.name == expected_device_name


@pytest.mark.parametrize(
    ("hostname", "expected_device_name"),
    [
        pytest.param("printer-01", "printer-01", id="hostname"),
        pytest.param(None, "Printer", id="keeps-name"),
    ],
)
async def test_scanner_entity_default_device_info_existing_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hostname: str | None,
    expected_device_name: str,
) -> None:
    """Test the MAC address does not replace the name of an existing device."""
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, TEST_MAC_ADDRESS)},
        name="Printer",
    )
    scanner_entity = MockScannerEntity(
        mac_address=TEST_MAC_ADDRESS,
        hostname=hostname,
        unique_id="scanner",
        legacy=True,
    )
    with patch("homeassistant.components.device_tracker.entity.report_usage"):
        await create_mock_platform(hass, config_entry, [scanner_entity])

    device = device_registry.async_get(device.id)
    assert device is not None
    assert device.name == expected_device_name


class NoDeviceScannerEntity(MockScannerEntity):
    """Test scanner entity overriding device info without a device."""

    @property
    def device_info(self) -> None:
        """Return no device info."""
        return None


def _empty_device_info_scanner_entity() -> MockScannerEntity:
    """Return a scanner entity with an empty device info."""
    scanner_entity = MockScannerEntity(
        mac_address=TEST_MAC_ADDRESS, unique_id="scanner", legacy=True
    )
    scanner_entity._attr_device_info = dr.DeviceInfo()
    return scanner_entity


@pytest.mark.parametrize(
    "scanner_entity_factory",
    [
        pytest.param(
            lambda: NoDeviceScannerEntity(
                mac_address=TEST_MAC_ADDRESS, unique_id="scanner"
            ),
            id="device_info_property",
        ),
        pytest.param(_empty_device_info_scanner_entity, id="empty_device_info"),
    ],
)
async def test_scanner_entity_without_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    scanner_entity_factory: Callable[[], MockScannerEntity],
) -> None:
    """Test a tracker can opt out of a device without a deprecation warning."""
    with patch(
        "homeassistant.components.device_tracker.entity.report_usage"
    ) as mock_report_usage:
        await create_mock_platform(hass, config_entry, [scanner_entity_factory()])

    mock_report_usage.assert_not_called()
    entity_id = entity_registry.async_get_entity_id(DOMAIN, TEST_DOMAIN, "scanner")
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id is None


@pytest.mark.parametrize(
    "mac_known",
    [pytest.param(False, id="mac_unknown"), pytest.param(True, id="mac_known")],
)
async def test_scanner_entity_device_created_before_registry_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mac_known: bool,
) -> None:
    """Test a new tracker is disabled and gets its own device.

    The device is created before the registry entry, so the entity ID is derived
    with the device even though the tracker is created disabled.
    """
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    known_connections = {(dr.CONNECTION_NETWORK_MAC, TEST_MAC_ADDRESS)}
    device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        connections=known_connections if mac_known else set(),
        identifiers={("other", "x")},
    )

    scanner_entity = MockScannerEntity(mac_address=TEST_MAC_ADDRESS, hostname="printer")
    await create_mock_platform(hass, config_entry, [scanner_entity])

    entity_entry = entity_registry.async_get("device_tracker.printer")
    assert entity_entry is not None
    assert entity_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.device_id is not None
    device_entry = device_registry.async_get(entity_entry.device_id)
    assert device_entry is not None
    assert device_entry.config_entry_id == config_entry.entry_id
    assert device_entry.connections == {
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(TEST_MAC_ADDRESS))
    }
    assert device_entry.name == "printer"


async def test_scanner_entity_existing_entry_linked_to_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an existing disabled tracker without a device is linked to its device."""
    entity_registry.async_get_or_create(
        DOMAIN,
        TEST_DOMAIN,
        TEST_MAC_ADDRESS,
        config_entry=config_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
        suggested_object_id="test_12_34_56_ab_cd_ef",
    )

    scanner_entity = MockScannerEntity(mac_address=TEST_MAC_ADDRESS, hostname="printer")
    await create_mock_platform(hass, config_entry, [scanner_entity])

    entity_entry = entity_registry.async_get("device_tracker.test_12_34_56_ab_cd_ef")
    assert entity_entry is not None
    # Neither enabled by its own device, nor renamed
    assert entity_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.device_id is not None
    device_entry = device_registry.async_get(entity_entry.device_id)
    assert device_entry is not None
    assert device_entry.config_entry_id == config_entry.entry_id
    assert device_entry.name == "printer"


async def test_connected_device_registered(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test dispatch on connected device being registered."""
    dispatches: list[ConnectedDeviceData] = []

    @callback
    def _save_dispatch(msg: ConnectedDeviceData) -> None:
        """Save dispatched message."""
        dispatches.append(msg)

    unsub = async_dispatcher_connect(hass, CONNECTED_DEVICE_REGISTERED, _save_dispatch)

    connected_scanner_entity = MockScannerEntity(
        ip_address="5.4.3.2",
        mac_address="aa:bb:cc:dd:ee:ff",
        hostname="connected",
        connected=True,
    )
    disconnected_scanner_entity = MockScannerEntity(
        ip_address="5.4.3.2",
        mac_address="aa:bb:cc:dd:ee:00",
        hostname="disconnected",
        connected=False,
    )
    connected_scanner_entity_bad_ip = MockScannerEntity(
        ip_address="",
        mac_address="aa:bb:cc:dd:ee:01",
        hostname="connected_bad_ip",
        connected=True,
    )

    config_entry = await create_mock_platform(
        hass,
        config_entry,
        [
            connected_scanner_entity,
            disconnected_scanner_entity,
            connected_scanner_entity_bad_ip,
        ],
    )

    full_name = f"{config_entry.domain}.{DOMAIN}"
    assert full_name in hass.config.components
    assert (
        len(hass.states.async_entity_ids(domain_filter=DOMAIN)) == 0
    )  # should be disabled
    assert len(entity_registry.entities) == 3
    assert (
        entity_registry.entities["device_tracker.connected"].config_entry_id
        == config_entry.entry_id
    )
    unsub()
    assert dispatches == [
        ConnectedDeviceData(
            ip="5.4.3.2", mac="aa:bb:cc:dd:ee:ff", host_name="connected"
        )
    ]


async def test_entity_has_device_info(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a scanner entity with device info."""

    class DeviceInfoScannerEntity(MockScannerEntity):
        """Test scanner entity with device info."""

        @property
        def device_info(self) -> dr.DeviceInfo:
            """Return device info."""
            return dr.DeviceInfo(
                connections={(dr.CONNECTION_NETWORK_MAC, TEST_MAC_ADDRESS)},
                identifiers={(TEST_DOMAIN, "device1")},
                name="Test Device",
                manufacturer="manufacturer",
                model="model",
            )

    scanner_entity = DeviceInfoScannerEntity(
        ip_address="5.4.3.2",
        mac_address=TEST_MAC_ADDRESS,
    )

    config_entry = await create_mock_platform(hass, config_entry, [scanner_entity])

    assert len(entity_registry.entities) == 1
    entity_entry = entity_registry.entities[f"{DOMAIN}.test_device"]
    assert entity_entry.config_entry_id == config_entry.entry_id
    assert entity_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION


async def test_tracker_entity_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_id: str,
) -> None:
    """Test unavailable tracker entity does not fail on bad latitude/longitude."""

    class _MockTrackerEntity(MockTrackerEntity):
        """Test tracker entity that starts with unavailable state."""

        _attr_available = False

        @property
        def latitude(self) -> float | None:
            """Return latitude value of the device."""
            raise ValueError("Upstream error")

        @property
        def longitude(self) -> float | None:
            """Return longitude value of the device."""
            raise ValueError("Upstream error")

    tracker_entity = _MockTrackerEntity()
    tracker_entity.entity_id = entity_id

    config_entry = await create_mock_platform(hass, config_entry, [tracker_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unavailable"
    # Capability attributes are reported even when the entity is unavailable.
    assert state.attributes == {
        DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE: TrackingType.POSITION
    }
