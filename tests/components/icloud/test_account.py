"""Tests for the iCloud account."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from datetime import timedelta
import threading
import time
from typing import Any
from unittest.mock import MagicMock, Mock, PropertyMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from pyicloud.const import AppleAuthError
from pyicloud.exceptions import (
    PyiCloud2FARequiredException,
    PyiCloudAcceptTermsException,
    PyiCloudAccountLockedException,
    PyiCloudAPIResponseException,
    PyiCloudAuthRequiredException,
    PyiCloudConnectionException,
    PyiCloudFailedLoginException,
    PyiCloudNoDevicesException,
    PyiCloudServiceUnavailable,
)
from pyicloud.services.find_my import AppleDevice
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from requests import HTTPError, Response, exceptions as requests_exceptions

from homeassistant.components.icloud.account import IcloudAccount, is_server_error
from homeassistant.components.icloud.config_flow import (
    CONF_REQUEST_NEW_CODE,
    CONF_TRUSTED_DEVICE,
    CONF_VERIFICATION_CODE,
)
from homeassistant.components.icloud.const import (
    ATTR_BATTERY,
    ATTR_LOW_POWER_MODE,
    ATTR_OWNER_NAME,
    CONF_GPS_ACCURACY_THRESHOLD,
    CONF_MAX_INTERVAL,
    CONF_WITH_FAMILY,
    DEFAULT_MAX_INTERVAL,
    DEVICE_STATUS,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store

from . import MockAppleDevice, MockDevicesContainer
from .conftest import (
    MockAppleDevice as MockAppleDeviceWithFeatures,
    MockDevicesContainer as MockDevicesContainerWithFeatures,
)
from .const import (
    DEVICE,
    DEVICE_2,
    DEVICE_WITH_HALF_A_LOCATION,
    DEVICE_WITHOUT_BATTERY,
    DEVICE_WITHOUT_LOCATION,
    DEVICE_WITHOUT_LOCATION_OR_BATTERY,
    LOCATION,
    MEMBER_1_FULL_NAME,
    MEMBER_1_PERSON_ID,
    MOCK_CONFIG,
    PASSWORD,
    TRUSTED_DEVICES,
    USER_INFO,
    USERNAME,
)


@pytest.fixture(name="mock_store")
def mock_store_fixture():
    """Mock the storage."""
    with patch("homeassistant.components.icloud.account.Store") as store_mock:
        store_instance = Mock(spec=Store)
        store_instance.path = "/mock/path"
        store_mock.return_value = store_instance
        yield store_instance


@pytest.fixture(name="mock_icloud_service_no_userinfo")
def mock_icloud_service_no_userinfo_fixture():
    """Mock PyiCloudService with devices as dict but no userInfo."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService"
    ) as service_mock:
        service_instance = MagicMock()
        service_instance.requires_2fa = False
        service_instance.requires_2sa = False
        mock_device = MagicMock()
        mock_device.status = iter(DEVICE)
        mock_device.user_info = None
        service_instance.devices = mock_device
        service_mock.return_value = service_instance
        yield service_instance


async def test_setup_fails_when_userinfo_missing(
    hass: HomeAssistant,
    mock_store: Mock,
    mock_icloud_service_no_userinfo: MagicMock,
) -> None:
    """Test setup fails when userInfo is missing from devices dict."""

    assert mock_icloud_service_no_userinfo is not None

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    account = IcloudAccount(
        hass,
        MOCK_CONFIG[CONF_USERNAME],
        MOCK_CONFIG[CONF_PASSWORD],
        mock_store,
        MOCK_CONFIG[CONF_WITH_FAMILY],
        MOCK_CONFIG[CONF_MAX_INTERVAL],
        MOCK_CONFIG[CONF_GPS_ACCURACY_THRESHOLD],
        config_entry,
    )

    with pytest.raises(ConfigEntryNotReady, match="No user info found"):
        account.setup()


async def test_setup_connection_error(
    hass: HomeAssistant,
    mock_store: Mock,
) -> None:
    """Test a transport failure during setup asks for a retry."""

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    account = IcloudAccount(
        hass,
        MOCK_CONFIG[CONF_USERNAME],
        MOCK_CONFIG[CONF_PASSWORD],
        mock_store,
        MOCK_CONFIG[CONF_WITH_FAMILY],
        MOCK_CONFIG[CONF_MAX_INTERVAL],
        MOCK_CONFIG[CONF_GPS_ACCURACY_THRESHOLD],
        config_entry,
    )

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            side_effect=PyiCloudConnectionException(reason="Connection error"),
        ),
        pytest.raises(ConfigEntryNotReady) as err,
    ):
        account.setup()

    assert err.value.translation_key == "cannot_connect"


async def test_setup_success_with_devices(
    hass: HomeAssistant,
    mock_store: Mock,
    mock_icloud_service: MagicMock,
) -> None:
    """Test successful setup with devices."""

    assert mock_icloud_service is not None

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    account = IcloudAccount(
        hass,
        MOCK_CONFIG[CONF_USERNAME],
        MOCK_CONFIG[CONF_PASSWORD],
        mock_store,
        MOCK_CONFIG[CONF_WITH_FAMILY],
        MOCK_CONFIG[CONF_MAX_INTERVAL],
        MOCK_CONFIG[CONF_GPS_ACCURACY_THRESHOLD],
        config_entry,
    )

    with patch.object(account, "_schedule_next_fetch"):
        # As the integration does. _determine_interval reaches the state
        # machine through run_callback_threadsafe, which refuses to run on
        # the event loop.
        await hass.async_add_executor_job(account.setup)

    assert account.api is not None
    assert account.owner_fullname == "user name"
    assert "johntravolta" in account.family_members_fullname
    assert account.family_members_fullname["johntravolta"] == "John TRAVOLTA"
    # The account polls devices itself, so pyicloud's own Find My monitor is disabled.
    assert mock_icloud_service.call_args.kwargs["refresh_interval"] is None
    # The FindMyiPhoneServiceManager constructor just located every device, so
    # the first update must read that fresh data without a second active locate.
    assert mock_icloud_service.return_value.devices.refresh_calls == []
    assert "device1" in account.devices

    # Later updates request a fresh GPS fix on every poll.
    with patch.object(account, "_schedule_next_fetch"):
        await hass.async_add_executor_job(account.update_devices)
    assert mock_icloud_service.return_value.devices.refresh_calls == [True]


@pytest.fixture(name="mock_icloud_service")
def mock_icloud_service_fixture():
    """Mock PyiCloudService with iterable and indexable devices."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
    ) as service_mock:
        service_instance = MagicMock()
        device_obj = MockAppleDevice(DEVICE)
        devices_container = MockDevicesContainer(USER_INFO, [device_obj])

        service_instance.devices = devices_container
        service_instance.requires_2fa = False
        service_instance.requires_2sa = False

        service_mock.return_value = service_instance
        yield service_mock


class LiveDevicesContainer:
    """Devices container that reports whatever payloads the test holds.

    Payloads can be changed, added and removed between polls, the way the
    devices of an iCloud account change from one poll to the next.
    """

    def __init__(self, user_info: dict[str, Any], payloads: list[dict]) -> None:
        """Keep the payloads the container reports."""
        self.user_info = user_info
        self._payloads = payloads

    def refresh(self, locate: bool = False) -> None:
        """Match the FindMyiPhone service interface."""

    def __iter__(self):
        """Iterate the devices as pyicloud reports them."""
        return iter([FakeAppleDevice(payload) for payload in self._payloads])

    def __len__(self) -> int:
        """Return the number of devices."""
        return len(self._payloads)

    def __getitem__(self, idx):
        """Return a device by position."""
        return FakeAppleDevice(self._payloads[idx])


@pytest.fixture(name="icloud_devices")
def mock_icloud_devices_fixture() -> Generator[list[dict[str, Any]]]:
    """Mock the iCloud service over device payloads a test can change."""
    payloads: list[dict[str, Any]] = []
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService"
    ) as service_mock:
        service = service_mock.return_value
        service.requires_2fa = False
        service.requires_2sa = False
        service.devices = LiveDevicesContainer(USER_INFO, payloads)
        yield payloads


async def _set_up_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up the integration for a config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the account poll iCloud once more."""
    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _entities_of_device(hass: HomeAssistant, config_entry: MockConfigEntry) -> set[str]:
    """Return what the integration offers for the account's devices.

    The tracker platform and the battery sensors each build only what the
    device reports, so this names which of the two exist.
    """
    kinds = set()
    for entry in er.async_entries_for_config_entry(
        er.async_get(hass), config_entry.entry_id
    ):
        if entry.domain == "device_tracker":
            kinds.add("tracker")
        elif entry.unique_id.endswith("_battery"):
            kinds.add("battery")
    return kinds


@pytest.mark.parametrize(
    ("device", "expected"),
    [
        pytest.param(DEVICE, {"tracker", "battery"}, id="battery_and_location"),
        pytest.param(DEVICE_WITHOUT_BATTERY, {"tracker"}, id="location_but_no_battery"),
        pytest.param(
            DEVICE_WITHOUT_LOCATION, {"battery"}, id="battery_but_no_location"
        ),
        pytest.param(DEVICE_WITHOUT_LOCATION_OR_BATTERY, set(), id="neither"),
        pytest.param(DEVICE_WITH_HALF_A_LOCATION, set(), id="half_a_location_only"),
    ],
)
async def test_a_device_gets_what_it_reports(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    device: dict[str, Any],
    expected: set[str],
) -> None:
    """Test that a device is offered for each signal it reports, and only those.

    The account feeds both the tracker platform and the battery sensors, and
    each skips what it cannot use, so a device with only one of the two is
    still worth having. Filtering on the battery alone dropped a located
    device that reports none; filtering on the location alone would take the
    battery sensor away from a device that is not sharing one.
    """
    icloud_devices.append(device)

    config_entry = await _set_up_entry(hass)

    assert _entities_of_device(hass, config_entry) == expected


async def test_a_device_without_battery_still_reports_its_location(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
) -> None:
    """Test that a device iCloud reports no battery for gets its coordinates.

    Reading the location used to sit inside the battery block, so letting such
    a device through on its own would have tracked it with no coordinates.
    """
    icloud_devices.append(DEVICE_WITHOUT_BATTERY)

    await _set_up_entry(hass)

    state = hass.states.get("device_tracker.mac_mini")
    assert state.attributes[EntityStateAttribute.LATITUDE] == LOCATION["latitude"]
    assert state.attributes[EntityStateAttribute.LONGITUDE] == LOCATION["longitude"]
    assert ATTR_BATTERY not in state.attributes
    assert hass.states.get("sensor.mac_mini_battery") is None


@pytest.mark.parametrize(
    "location",
    [
        pytest.param({"latitude": 60.2, "longitude": None}, id="one-coordinate"),
        pytest.param({"latitude": 60.2, "longitude": 24.9}, id="no-accuracy"),
    ],
)
async def test_half_a_location_is_not_tracked(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    location: dict[str, Any],
) -> None:
    """Test that a fix missing anything the tracker reads is never used.

    The tracker and the polling interval read both coordinates and the
    accuracy, so keeping part of a fix would fail there rather than here. The
    device is still kept for its battery.
    """
    icloud_devices.append(DEVICE | {"location": location})

    await _set_up_entry(hass)

    assert hass.states.get("device_tracker.iphone") is None
    assert hass.states.get("sensor.iphone_battery").state == "80"


async def test_a_device_gaining_a_battery_gets_its_battery_sensor(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a battery arriving later still creates the battery sensor.

    A device kept for its location alone is added without one, and the sensor
    platform only builds from the new-device signal, so the battery it starts
    reporting would otherwise go unnoticed until Home Assistant restarts.
    """
    icloud_devices.append(DEVICE_WITHOUT_BATTERY)
    await _set_up_entry(hass)
    assert hass.states.get("sensor.mac_mini_battery") is None

    icloud_devices[0] = DEVICE_WITHOUT_BATTERY | {
        "batteryStatus": "NotCharging",
        "batteryLevel": 0.4,
    }
    await _poll(hass, freezer)

    assert hass.states.get("sensor.mac_mini_battery").state == "40"


async def test_devices_appearing_in_one_poll_all_get_their_entities(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that the entities of every device that turns up in a poll are built.

    One poll can give a known device a battery and bring another device with
    it. The platforms are told once the poll has finished adding devices, as
    they iterate the account's devices while the poll adds them, and what they
    build then has to cover both.
    """
    icloud_devices.append(DEVICE_WITHOUT_BATTERY)
    await _set_up_entry(hass)

    icloud_devices[0] = DEVICE_WITHOUT_BATTERY | {
        "batteryStatus": "NotCharging",
        "batteryLevel": 0.4,
    }
    icloud_devices.append(DEVICE | {"id": "device9", "name": "iPad 9"})
    await _poll(hass, freezer)

    assert hass.states.get("sensor.mac_mini_battery").state == "40"
    assert hass.states.get("sensor.ipad_9_battery").state == "80"
    assert hass.states.get("device_tracker.ipad_9") is not None


async def test_a_battery_level_that_is_absent_is_not_zero(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a battery iCloud gives no level for is not shown as empty."""
    icloud_devices.append(DEVICE)
    await _set_up_entry(hass)
    assert hass.states.get("sensor.iphone_battery").state == "80"

    icloud_devices[0] = {
        key: value for key, value in DEVICE.items() if key != "batteryLevel"
    }
    await _poll(hass, freezer)

    assert hass.states.get("sensor.iphone_battery").state == STATE_UNKNOWN


async def test_a_device_losing_its_battery_stops_reporting_a_level(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a battery iCloud stops reporting is not remembered.

    Keeping a device whose battery disappears - one that has gone to sleep,
    say - would otherwise leave the level and the low-power flag at whatever
    they last were, which is what the sensor reads.
    """
    icloud_devices.append(DEVICE)
    await _set_up_entry(hass)
    assert hass.states.get("sensor.iphone_battery").state == "80"
    assert hass.states.get("device_tracker.iphone").attributes[ATTR_BATTERY] == 80

    icloud_devices[0] = DEVICE | {"batteryStatus": "Unknown", "batteryLevel": None}
    await _poll(hass, freezer)

    assert hass.states.get("sensor.iphone_battery").state == STATE_UNKNOWN
    attributes = hass.states.get("device_tracker.iphone").attributes
    assert ATTR_BATTERY not in attributes
    assert ATTR_LOW_POWER_MODE not in attributes


@pytest.mark.parametrize(
    "location",
    [
        pytest.param(None, id="no-location"),
        pytest.param({"latitude": 60.2, "longitude": None}, id="half-a-location"),
        pytest.param({"latitude": 60.2}, id="missing-longitude"),
        pytest.param({"latitude": 60.2, "longitude": 24.9}, id="missing-accuracy"),
        pytest.param({}, id="empty-location"),
    ],
)
async def test_a_device_that_stops_sharing_its_location_reads_unknown(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
    location: dict[str, Any] | None,
) -> None:
    """Test that a location iCloud stops reporting is not kept.

    The tracker would otherwise keep showing the last fix for as long as the
    device lasts.
    """
    icloud_devices.append(DEVICE_WITHOUT_BATTERY)
    await _set_up_entry(hass)
    state = hass.states.get("device_tracker.mac_mini")
    assert state.state != STATE_UNKNOWN
    assert state.attributes[EntityStateAttribute.LATITUDE] == LOCATION["latitude"]

    icloud_devices[0] = DEVICE_WITHOUT_BATTERY | {"location": location}
    await _poll(hass, freezer)

    state = hass.states.get("device_tracker.mac_mini")
    assert state.state == STATE_UNKNOWN
    assert EntityStateAttribute.LATITUDE not in state.attributes


async def test_a_tracked_device_is_updated_even_when_it_reports_nothing(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a device already tracked is kept current whatever it reports.

    What decides whether to start tracking a device must not decide whether to
    keep it up to date. Skipping the update would leave the battery and
    location it has stopped reporting on show for as long as the device lasts,
    which is the stale state clearing them was meant to prevent.
    """
    icloud_devices.append(DEVICE)
    await _set_up_entry(hass)
    assert hass.states.get("sensor.iphone_battery").state == "80"
    assert hass.states.get("device_tracker.iphone").state != STATE_UNKNOWN

    # The same device now reports neither signal.
    icloud_devices[0] = DEVICE | {
        "batteryStatus": "Unknown",
        "batteryLevel": None,
        "location": None,
    }
    await _poll(hass, freezer)

    assert hass.states.get("sensor.iphone_battery").state == STATE_UNKNOWN
    state = hass.states.get("device_tracker.iphone")
    assert state.state == STATE_UNKNOWN
    assert ATTR_BATTERY not in state.attributes


async def test_a_failed_locate_does_not_cost_the_poll(
    hass: HomeAssistant,
    mock_store: Mock,
    mock_icloud_service: MagicMock,
) -> None:
    """Test that the devices are still read when the locate request fails.

    Locating is best effort. iCloud still holds whichever fixes it had, and
    reading those beats leaving the account with nothing at all until the
    next poll comes round.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    account = IcloudAccount(
        hass,
        MOCK_CONFIG[CONF_USERNAME],
        MOCK_CONFIG[CONF_PASSWORD],
        mock_store,
        MOCK_CONFIG[CONF_WITH_FAMILY],
        MOCK_CONFIG[CONF_MAX_INTERVAL],
        MOCK_CONFIG[CONF_GPS_ACCURACY_THRESHOLD],
        config_entry,
    )
    service = mock_icloud_service.return_value

    with patch.object(account, "_schedule_next_fetch"):
        await hass.async_add_executor_job(account.setup)

        # A later poll asks for a locate, and iCloud refuses it.
        service.devices.refresh = Mock(side_effect=Exception("locate failed"))
        await hass.async_add_executor_job(account.update_devices)

    service.devices.refresh.assert_called_once_with(locate=True)
    # An error ending the poll early would have left the two minute retry
    # interval in place; reading the devices recomputes it.
    assert account.fetch_interval != 2
    assert "device1" in account.devices


async def test_a_rejected_session_on_locate_reaches_the_caller(
    hass: HomeAssistant,
    mock_store: Mock,
    mock_icloud_service: MagicMock,
) -> None:
    """Test that a locate refused for authentication is not treated as best effort.

    Only a failure to locate is swallowed. A rejected session is what the
    caller acts on, by logging in again or asking the user, so it has to be
    raised instead of leaving every later poll to fail the same way.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    account = IcloudAccount(
        hass,
        MOCK_CONFIG[CONF_USERNAME],
        MOCK_CONFIG[CONF_PASSWORD],
        mock_store,
        MOCK_CONFIG[CONF_WITH_FAMILY],
        MOCK_CONFIG[CONF_MAX_INTERVAL],
        MOCK_CONFIG[CONF_GPS_ACCURACY_THRESHOLD],
        config_entry,
    )
    service = mock_icloud_service.return_value

    with patch.object(account, "_schedule_next_fetch"):
        await hass.async_add_executor_job(account.setup)

        service.devices.refresh = Mock(
            side_effect=PyiCloudFailedLoginException("rejected")
        )
        with pytest.raises(PyiCloudFailedLoginException):
            await hass.async_add_executor_job(account.update_devices)


async def test_a_poll_with_no_devices_still_schedules_the_next_one(
    hass: HomeAssistant,
    mock_store: Mock,
    mock_icloud_service: MagicMock,
) -> None:
    """Test that an empty device list is not indexed after a failed locate.

    Carrying on past a failed locate reaches the pending-device check with
    whatever iCloud had, which can be nothing. Indexing that ends the poll
    before it arms the next one, leaving the account stopped.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    account = IcloudAccount(
        hass,
        MOCK_CONFIG[CONF_USERNAME],
        MOCK_CONFIG[CONF_PASSWORD],
        mock_store,
        MOCK_CONFIG[CONF_WITH_FAMILY],
        MOCK_CONFIG[CONF_MAX_INTERVAL],
        MOCK_CONFIG[CONF_GPS_ACCURACY_THRESHOLD],
        config_entry,
    )
    service = mock_icloud_service.return_value

    with patch.object(account, "_schedule_next_fetch") as schedule:
        await hass.async_add_executor_job(account.setup)
        schedule.reset_mock()

        service.devices = MockDevicesContainer(USER_INFO, [])
        service.devices.refresh = Mock(side_effect=Exception("locate failed"))
        await hass.async_add_executor_job(account.update_devices)

    schedule.assert_called_once()


class FakeAppleDevice(AppleDevice):
    """A device that reports status through pyicloud's own implementation.

    Reusing AppleDevice.status keeps these tests honest about how iCloud data
    actually reaches the integration: it reports every requested field, using
    None for the ones the payload omits, so a stand-in that raised KeyError
    would be testing a case that cannot happen.
    """

    # Bound to pyicloud's implementation, which only reads _content.
    status = AppleDevice.status

    def __init__(self, content: dict) -> None:
        """Store the payload iCloud would have returned."""
        super().__init__(
            content,
            params={},
            manager=Mock(is_alive=True),
            sound_url="",
            lost_url="",
            erase_url="",
            erase_token_url="",
            message_url="",
        )

    def __getitem__(self, key):
        """Proxy into the raw payload, as AppleDevice does."""
        return self._content[key]


class MockDevicesWithLocation(MockDevicesContainer):
    """Devices container whose single device reports a location."""

    def refresh(self, locate: bool = True) -> None:
        """Match the FindMyiPhone service interface."""


class StrictAppleDevice(MockAppleDevice):
    """Mock device that reports its payload the way the real one does.

    AppleDevice.status() answers every requested field, using None for the
    ones iCloud left out, while __getitem__ reads self._content[key] directly
    and raises for them.
    """

    def status(self, key):
        """Return the requested fields, filling in the missing ones."""
        return {field: self._status.get(field) for field in key} | {
            field: value for field, value in self._status.items() if field not in key
        }

    def __getitem__(self, key):
        """Index the raw payload without normalising a missing key."""
        return self._status[key]


def _located_device_status(battery_level: float) -> dict:
    """Return a device status carrying a usable location."""
    return {
        **DEVICE,
        "batteryLevel": battery_level,
        "location": {
            "latitude": 1.0,
            "longitude": 2.0,
            "horizontalAccuracy": 10,
        },
    }


@pytest.fixture(name="polling_service")
def mock_polling_service_fixture():
    """Mock a service whose device can change between fetches."""
    status = _located_device_status(0.8)
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService"
    ) as service_mock:
        service_instance = MagicMock()
        service_instance.requires_2fa = False
        service_instance.requires_2sa = False
        service_instance.devices = MockDevicesWithLocation(
            USER_INFO, [FakeAppleDevice(status)]
        )
        service_mock.return_value = service_instance
        yield service_instance, status


async def test_find_my_session_between_polls(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep Find My active without requesting more locations or delaying a poll."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    with patch.object(service.devices, "refresh") as refresh:
        for _ in range(5):
            freezer.tick(timedelta(minutes=5))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            refresh.assert_called_once_with(locate=False)
            refresh.reset_mock()

        service.authenticate.assert_not_called()
        assert entry.runtime_data.fetch_interval == DEFAULT_MAX_INTERVAL
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=True)
        service.authenticate.assert_called_once()


async def test_find_my_session_short_interval(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A frequent location poll is already enough to keep the session active."""
    service, _ = polling_service
    entry = MockConfigEntry(
        domain=DOMAIN, data={**MOCK_CONFIG, CONF_MAX_INTERVAL: 4}, unique_id=USERNAME
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with patch.object(service.devices, "refresh") as refresh:
        freezer.tick(timedelta(minutes=4))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=True)


async def test_find_my_session_disabled_polling(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """An entry with polling disabled makes no background Find My requests."""
    service, _ = polling_service
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG, unique_id=USERNAME)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with patch.object(service.devices, "refresh") as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        await _poll(hass, freezer)
        refresh.assert_not_called()


@pytest.mark.parametrize(
    ("error", "retry"),
    [
        pytest.param(ConnectionError(), True, id="offline"),
        pytest.param(
            requests_exceptions.ConnectionError(), True, id="requests-offline"
        ),
        pytest.param(requests_exceptions.Timeout(), True, id="requests-timeout"),
        pytest.param(TimeoutError(), True, id="timeout"),
        pytest.param(PyiCloudConnectionException("offline"), True, id="icloud-offline"),
        pytest.param(PyiCloudServiceUnavailable("unavailable"), True, id="outage"),
        pytest.param(
            PyiCloudAPIResponseException("unavailable", 503), True, id="server-error"
        ),
        pytest.param(HTTPError(response=Mock(status_code=502)), True, id="bad-gateway"),
        pytest.param(
            HTTPError(response=Mock(status_code=429)), False, id="rate-limited"
        ),
        pytest.param(PyiCloudAPIResponseException("expired", 421), False, id="expired"),
        pytest.param(KeyError("id"), False, id="malformed-device"),
        pytest.param(
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            False,
            id="rejected-session",
        ),
    ],
)
async def test_find_my_session_refresh_failure(
    error: Exception,
    retry: bool,
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Only transport and server failures should retry before the next location poll."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    with patch.object(service.devices, "refresh", side_effect=error) as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=False)
        refresh.reset_mock(side_effect=True)

        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert refresh.call_args_list == [call(locate=False)] * retry
        service.authenticate.assert_not_called()
        assert not _reauth_flows(hass)
        assert not entry.runtime_data.requires_verification_code

        refresh.reset_mock()
        freezer.tick(timedelta(minutes=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=True)
        assert not _reauth_flows(hass)


async def _start_unload(
    hass: HomeAssistant, entry: MockConfigEntry
) -> asyncio.Task[bool]:
    """Unload platforms while a Find My request is still in flight."""
    listeners_removed = asyncio.Event()
    entry.runtime_data.listeners.append(listeners_removed.set)
    unloaded = asyncio.Event()
    entry.async_on_unload(unloaded.set)
    task = hass.async_create_task(hass.config_entries.async_unload(entry.entry_id))
    async with asyncio.timeout(3):
        await listeners_removed.wait()
    assert not unloaded.is_set()
    return task


async def test_find_my_session_unloaded_while_queued(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Queued work must not contact Apple after the entry is unloaded."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()

    def hold_action() -> None:
        started.set()
        assert release.wait(10)

    with (
        patch.object(
            next(iter(service.devices)), "play_sound", side_effect=hold_action
        ),
        patch.object(service.devices, "refresh") as refresh,
    ):
        action = hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                "play_sound",
                {"account": USERNAME, "device_name": "iPhone"},
                blocking=True,
            )
        )
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            freezer.tick(timedelta(minutes=5))
            async_fire_time_changed(hass)
            await asyncio.sleep(0)
            unload = await _start_unload(hass, entry)
        finally:
            release.set()
        await action
        assert await unload
        await hass.async_block_till_done()
        refresh.assert_not_called()


async def _manual_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Request an immediate update without waiting for the refresh to finish."""
    await hass.services.async_call(DOMAIN, "update", {"account": USERNAME})


async def _scheduled_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Advance from the first refresh to the original location deadline."""
    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL - 5))
    async_fire_time_changed(hass)


@pytest.mark.parametrize(
    ("start_poll", "error", "resume", "challenge"),
    [
        pytest.param(_manual_poll, None, True, False, id="success-manual"),
        pytest.param(_scheduled_poll, None, True, False, id="success-scheduled"),
        pytest.param(
            _manual_poll,
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            True,
            False,
            id="challenge-manual",
        ),
        pytest.param(
            _scheduled_poll,
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            False,
            True,
            id="challenge-scheduled",
        ),
        pytest.param(
            _manual_poll,
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            False,
            False,
            id="locked-manual",
        ),
        pytest.param(
            _scheduled_poll,
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            False,
            False,
            id="locked-scheduled",
        ),
        pytest.param(
            _manual_poll,
            PyiCloudAcceptTermsException(),
            False,
            False,
            id="terms-manual",
        ),
        pytest.param(
            _scheduled_poll,
            PyiCloudAcceptTermsException(),
            False,
            False,
            id="terms-scheduled",
        ),
    ],
)
async def test_find_my_session_poll_during_refresh(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    error: Exception | None,
    resume: bool,
    challenge: bool,
    start_poll: Callable[[HomeAssistant, FrozenDateTimeFactory], Awaitable[None]],
) -> None:
    """Queue polls on time but wait for Find My to finish before signing in."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    account = entry.runtime_data
    started = threading.Event()
    release = threading.Event()
    responses = Mock(side_effect=[error, None])

    def slow_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        responses()

    with (
        patch.object(service.devices, "refresh", side_effect=slow_refresh) as refresh,
        patch("homeassistant.components.icloud.account.PyiCloudService") as replacement,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            await start_poll(hass, freezer)
            await asyncio.sleep(0)
            service.authenticate.assert_not_called()
        finally:
            release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

        replacement.assert_not_called()
        assert len(_reauth_flows(hass)) == int(not resume)
        assert account.requires_verification_code is challenge
        assert (account.api is service) is (resume or challenge)
        assert (account.api is None) is not (resume or challenge)
        assert service.authenticate.call_args_list == [call()] * resume
        assert (
            refresh.call_args_list
            == [call(locate=False)] + [call(locate=True)] * resume
        )

        refresh.reset_mock(side_effect=True)
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert refresh.call_args_list == [call(locate=False)] * resume


async def test_find_my_session_cancelled_manual_update(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Cancelling the caller cannot stop a request already running in a thread."""
    service, _ = polling_service
    await _set_up_entry(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    started = threading.Event()
    release = threading.Event()

    def slow_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)

    with patch.object(service.devices, "refresh", side_effect=slow_refresh) as refresh:
        update = hass.async_create_task(
            hass.services.async_call(
                DOMAIN, "update", {"account": USERNAME}, blocking=True
            )
        )
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            update.cancel()
            with pytest.raises(asyncio.CancelledError):
                await update
            with patch.object(
                hass, "async_add_executor_job", wraps=hass.async_add_executor_job
            ) as submit:
                for _ in range(3):
                    await hass.services.async_call(
                        DOMAIN, "update", {"account": USERNAME}
                    )
                submit.assert_not_called()
        finally:
            release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert refresh.call_args_list == [call(locate=True)] * 4


@pytest.mark.parametrize(
    ("error", "retry", "challenge"),
    [
        pytest.param(None, True, False, id="success"),
        pytest.param(
            PyiCloudAPIResponseException("expired", 421), False, False, id="expired"
        ),
        pytest.param(
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            False,
            True,
            id="challenge",
        ),
    ],
)
async def test_find_my_session_cancelled_waiter(
    error: Exception | None,
    retry: bool,
    challenge: bool,
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A cancelled waiter leaves the refresh result and location deadline intact."""
    service, _ = polling_service
    await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()

    responses = Mock(side_effect=[error, None])

    def slow_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        responses()

    with patch.object(service.devices, "refresh", side_effect=slow_refresh) as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            update = hass.async_create_task(
                hass.services.async_call(
                    DOMAIN, "update", {"account": USERNAME}, blocking=True
                ),
                eager_start=True,
            )
            update.cancel()
            with pytest.raises(asyncio.CancelledError):
                await update
        finally:
            release.set()
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=False)
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [
            CONF_VERIFICATION_CODE
        ] * challenge
        refresh.reset_mock(side_effect=True)
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert refresh.call_args_list == [call(locate=False)] * retry
        refresh.reset_mock()
        freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL - 10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert refresh.call_args_list == [call(locate=True)] * (not challenge)
        assert len(_reauth_flows(hass)) == int(challenge)


async def _no_scheduled_poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Leave the manual poll as the only waiting poll."""


@pytest.mark.parametrize("queue_poll", [_no_scheduled_poll, _scheduled_poll])
async def test_find_my_session_cancelled_after_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    queue_poll: Callable[[HomeAssistant, FrozenDateTimeFactory], Awaitable[None]],
) -> None:
    """Cancel a waiting manual poll after a device action sees the challenge."""
    service, _ = polling_service
    await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()

    def slow_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        raise PyiCloud2FARequiredException(USERNAME, Mock(spec=Response))

    async def cancel_on_challenge() -> None:
        # A device action ahead of the manual poll sees the deferred challenge
        # and can cancel the waiter before it starts a new login.
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                "play_sound",
                {"account": USERNAME, "device_name": "iPhone"},
                blocking=True,
            )
        assert err.value.translation_key == "verification_required"
        assert not _reauth_flows(hass)
        update.cancel()

    with (
        patch.object(service.devices, "refresh", side_effect=slow_refresh) as refresh,
        patch.object(next(iter(service.devices)), "play_sound") as sound,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            await queue_poll(hass, freezer)
            await asyncio.sleep(0)
            action = hass.async_create_task(cancel_on_challenge(), eager_start=True)
            update = hass.async_create_task(
                hass.services.async_call(
                    DOMAIN, "update", {"account": USERNAME}, blocking=True
                ),
                eager_start=True,
            )
        finally:
            release.set()
        await action
        with pytest.raises(asyncio.CancelledError):
            await update
        await hass.async_block_till_done()
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [
            CONF_VERIFICATION_CODE
        ]
        await _poll(hass, freezer)
        service.authenticate.assert_not_called()
        sound.assert_not_called()
        refresh.assert_called_once_with(locate=False)


async def _await_manual_poll(
    update: asyncio.Task[None], finish: threading.Event
) -> None:
    """Let the manual poll complete normally."""
    finish.set()
    await update


async def _cancel_manual_poll(
    update: asyncio.Task[None], finish: threading.Event
) -> None:
    """Cancel the caller while authentication is still running."""
    update.cancel()
    with pytest.raises(asyncio.CancelledError):
        await update
    finish.set()


@pytest.mark.parametrize(
    ("auth_error", "refresh_error", "challenge"),
    [
        pytest.param(PyiCloudConnectionException("offline"), None, True, id="offline"),
        pytest.param(None, TimeoutError(), True, id="cached-devices"),
        pytest.param(None, None, False, id="refreshed"),
    ],
)
@pytest.mark.parametrize(
    "finish_update",
    [_await_manual_poll, _cancel_manual_poll],
    ids=["awaited", "cancelled"],
)
async def test_find_my_session_manual_poll_after_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    auth_error: Exception | None,
    refresh_error: Exception | None,
    challenge: bool,
    finish_update: Callable[[asyncio.Task[None], threading.Event], Awaitable[None]],
) -> None:
    """Only fresh device data can supersede an earlier verification request."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()
    polling = threading.Event()
    finish = threading.Event()
    auth = Mock(side_effect=auth_error)
    responses = Mock(
        side_effect=[
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            refresh_error,
        ]
    )

    def refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        responses()

    def authenticate() -> None:
        polling.set()
        assert finish.wait(10)
        auth()

    service.authenticate.side_effect = authenticate
    with patch.object(service.devices, "refresh", side_effect=refresh):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            update = hass.async_create_task(
                hass.services.async_call(
                    DOMAIN, "update", {"account": USERNAME}, blocking=True
                ),
                eager_start=True,
            )
            release.set()
            assert await hass.async_add_executor_job(polling.wait, 3)
            assert not _reauth_flows(hass)
            await finish_update(update, finish)
        finally:
            release.set()
            finish.set()
        await hass.async_block_till_done()
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [
            CONF_VERIFICATION_CODE
        ] * challenge
        assert entry.runtime_data.requires_verification_code is challenge
        service.authenticate.assert_called_once_with()


async def _recover_after_challenge(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    service: MagicMock,
    fresh: MagicMock,
    *,
    updates: int = 1,
) -> list:
    """Queue manual recovery behind a challenged passive refresh."""
    started = threading.Event()
    release = threading.Event()

    def passive_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        raise PyiCloud2FARequiredException(USERNAME, Mock(spec=Response))

    service.authenticate.side_effect = PyiCloudAPIResponseException("expired", 421)
    with (
        patch.object(service.devices, "refresh", side_effect=passive_refresh),
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            return_value=fresh,
        ) as login,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            pending = [
                hass.async_create_task(
                    hass.services.async_call(
                        DOMAIN, "update", {"account": USERNAME}, blocking=True
                    ),
                    eager_start=True,
                )
                for _ in range(updates)
            ]
            await asyncio.sleep(0)
        finally:
            release.set()
        await asyncio.gather(*pending)
        await hass.async_block_till_done()
        login.assert_called_once()
        service.authenticate.assert_called_once_with()
        fresh.authenticate.assert_called_once_with()
        return _reauth_flows(hass)


@pytest.mark.parametrize(
    ("read_error", "refresh_error", "login_error", "use_fresh"),
    [
        pytest.param(
            PyiCloudConnectionException("offline"), None, None, False, id="offline"
        ),
        pytest.param(None, TimeoutError(), None, False, id="cached"),
        pytest.param(
            None,
            PyiCloudAPIResponseException("expired", 421),
            None,
            False,
            id="refresh-rejected",
        ),
        pytest.param(
            None,
            None,
            PyiCloudAPIResponseException("expired", 421),
            False,
            id="login-rejected",
        ),
        pytest.param(
            None,
            None,
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            True,
            id="new-code",
        ),
    ],
)
async def test_find_my_session_recovery_after_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    read_error: Exception | None,
    refresh_error: Exception | None,
    login_error: Exception | None,
    use_fresh: bool,
) -> None:
    """Allow one recovery for queued updates and verify on the correct session."""
    service, _ = polling_service
    await _set_up_entry(hass)
    fresh = _setup_service(MockAppleDeviceWithFeatures(dict(DEVICE)))
    devices = fresh.devices
    devices.refresh = Mock(side_effect=refresh_error)
    fresh.authenticate.side_effect = login_error
    type(fresh).devices = PropertyMock(return_value=devices, side_effect=read_error)
    flows = await _recover_after_challenge(hass, freezer, service, fresh, updates=3)
    assert [flow["step_id"] for flow in flows] == [CONF_VERIFICATION_CODE]
    challenged, other = (fresh, service) if use_fresh else (service, fresh)
    challenged.validate_2fa_code.return_value = False
    await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {CONF_VERIFICATION_CODE: "123456"}
    )
    challenged.validate_2fa_code.assert_called_once_with("123456")
    other.validate_2fa_code.assert_not_called()
    await _poll(hass, freezer)
    service.authenticate.assert_called_once_with()
    fresh.authenticate.assert_called_once_with()


@pytest.mark.parametrize(
    ("two_step", "locked", "error", "steps"),
    [
        pytest.param(False, False, None, [], id="fresh"),
        pytest.param(True, False, None, [CONF_TRUSTED_DEVICE], id="two-step"),
        pytest.param(
            False,
            True,
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            ["reauth_confirm"],
            id="locked",
        ),
    ],
)
async def test_find_my_session_replacement_supersedes_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    two_step: bool,
    locked: bool,
    error: Exception | None,
    steps: list[str],
) -> None:
    """Fresh data, a trusted-device challenge or an explicit lock supersede a code."""
    service, _ = polling_service
    await _set_up_entry(hass)
    fresh = _setup_service(MockAppleDeviceWithFeatures(dict(DEVICE)))
    fresh.trusted_devices = TRUSTED_DEVICES
    response = Mock(side_effect=error)

    def active_refresh(*, locate: bool) -> None:
        fresh.requires_2fa = locked
        fresh.requires_2sa = two_step
        response()

    fresh.devices.refresh = Mock(side_effect=active_refresh)
    flows = await _recover_after_challenge(hass, freezer, service, fresh)
    assert [flow["step_id"] for flow in flows] == steps
    await _poll(hass, freezer)
    service.authenticate.assert_called_once_with()
    assert fresh.authenticate.call_count == 1 + (not steps)


async def test_find_my_session_two_step_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A two-step challenge needs the trusted-device picker before a code."""
    service, _ = polling_service
    service.trusted_devices = TRUSTED_DEVICES
    entry = await _set_up_entry(hass)

    def challenge(*, locate: bool) -> None:
        service.requires_2sa = True

    with patch.object(service.devices, "refresh", side_effect=challenge) as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [
            CONF_TRUSTED_DEVICE
        ]
        assert not entry.runtime_data.requires_verification_code
        await _poll(hass, freezer)
        await hass.services.async_call(
            DOMAIN, "update", {"account": USERNAME}, blocking=True
        )
        refresh.assert_called_once_with(locate=False)
        service.authenticate.assert_not_called()
        assert len(_reauth_flows(hass)) == 1


async def test_find_my_session_action_before_manual_poll(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A queued device action cannot bypass a challenge deferred to a manual poll."""
    service, _ = polling_service
    await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()
    responses = Mock(
        side_effect=[PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)), None]
    )

    def refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        responses()

    with (
        patch.object(service.devices, "refresh", side_effect=refresh),
        patch.object(next(iter(service.devices)), "play_sound") as sound,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            action = hass.async_create_task(
                hass.services.async_call(
                    DOMAIN,
                    "play_sound",
                    {"account": USERNAME, "device_name": "iPhone"},
                    blocking=True,
                ),
                eager_start=True,
            )
            update = hass.async_create_task(
                hass.services.async_call(
                    DOMAIN, "update", {"account": USERNAME}, blocking=True
                ),
                eager_start=True,
            )
        finally:
            release.set()
        await update
        with pytest.raises(HomeAssistantError) as err:
            await action
        assert err.value.translation_key == "verification_required"
        assert not _reauth_flows(hass)
        sound.assert_not_called()
        service.authenticate.assert_called_once_with()


async def test_find_my_session_unloaded_while_refreshing(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A late refresh cannot schedule work after unload."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()

    def slow_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)

    with patch.object(service.devices, "refresh", side_effect=slow_refresh) as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            unload = await _start_unload(hass, entry)
        finally:
            release.set()
        assert await unload
        await hass.async_block_till_done()
        await _poll(hass, freezer)
        refresh.assert_called_once_with(locate=False)
        service.authenticate.assert_not_called()


@pytest.mark.parametrize("requires_2fa", [False, True])
async def test_find_my_session_locked(
    requires_2fa: bool,
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """An explicit lock during keep-alive stops requests until the user acts."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)

    def lock_account(*, locate: bool) -> None:
        service.requires_2fa = requires_2fa
        raise PyiCloudAccountLockedException(-20209, Mock(spec=Response))

    with (
        patch.object(service.devices, "refresh", side_effect=lock_account) as refresh,
        patch("homeassistant.components.icloud.account.PyiCloudService") as login,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        await _poll(hass, freezer)
        [flow] = _reauth_flows(hass)
        # Closing the form after the deadline must leave a way to sign in.
        hass.config_entries.flow.async_abort(flow["flow_id"])
        await _poll(hass, freezer)
        [retry] = _reauth_flows(hass)
        assert retry["flow_id"] != flow["flow_id"]
        assert retry["step_id"] == "reauth_confirm"
        refresh.assert_called_once_with(locate=False)
        service.authenticate.assert_not_called()
        login.assert_not_called()
        assert entry.runtime_data.api is None


@pytest.mark.parametrize(
    ("error", "flag"),
    [
        pytest.param(
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            False,
            id="exception",
        ),
        pytest.param(None, True, id="internal-login"),
        pytest.param(PyiCloudAPIResponseException("expired", 421), True, id="expired"),
        pytest.param(
            PyiCloudAPIResponseException(
                "Challenge", AppleAuthError.TWO_FACTOR_REQUIRED
            ),
            False,
            id="status",
        ),
    ],
)
async def test_find_my_session_confirmed_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    error: Exception | None,
    flag: bool,
) -> None:
    """Preserve a challenge established by Find My across subsequent polls."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)

    response = Mock(side_effect=[error])

    def challenge(*, locate: bool) -> None:
        service.requires_2fa = flag
        response()

    with patch.object(service.devices, "refresh", side_effect=challenge) as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [
            CONF_VERIFICATION_CODE
        ]
        await _poll(hass, freezer)
        await hass.services.async_call(
            DOMAIN, "update", {"account": USERNAME}, blocking=True
        )
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                "play_sound",
                {"account": USERNAME, "device_name": "iPhone"},
                blocking=True,
            )
        assert err.value.translation_key == "verification_required"
        await _poll(hass, freezer)
        refresh.assert_called_once_with(locate=False)
        service.authenticate.assert_not_called()
        assert entry.runtime_data.api is service
        assert entry.runtime_data.requires_verification_code
        assert len(_reauth_flows(hass)) == 1


@pytest.mark.parametrize(
    ("action", "data"),
    [
        pytest.param("play_sound", {}, id="sound"),
        pytest.param("display_message", {"message": "Hello"}, id="message"),
        pytest.param("lost_device", {"message": "Lost", "number": "123"}, id="lost"),
    ],
)
async def test_device_action_during_refresh(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    action: str,
    data: dict[str, str],
) -> None:
    """A device action waits for the session without occupying a worker."""
    service, _ = polling_service
    await _set_up_entry(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    started = threading.Event()
    release = threading.Event()

    def slow_refresh(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)

    with (
        patch.object(service.devices, "refresh", side_effect=slow_refresh),
        patch.object(AppleDevice, action) as send,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            with patch.object(
                hass, "async_add_executor_job", wraps=hass.async_add_executor_job
            ) as submit:
                await hass.services.async_call(
                    DOMAIN,
                    action,
                    {"account": USERNAME, "device_name": "iPhone", **data},
                )
                await asyncio.sleep(0)
                submit.assert_not_called()
            service.authenticate.assert_not_called()
        finally:
            release.set()
        await hass.async_block_till_done()
        service.authenticate.assert_called_once()
        send.assert_called_once()


async def test_device_action_during_recovery(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """An action queued behind a rejected poll should reach the reattached device."""
    service, _ = polling_service
    await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()
    fresh_device = FakeAppleDevice(_located_device_status(0.5))
    fresh = MagicMock(
        requires_2fa=False,
        requires_2sa=False,
        devices=MockDevicesWithLocation(USER_INFO, [fresh_device]),
    )

    def reject() -> None:
        started.set()
        assert release.wait(10)
        raise PyiCloudAPIResponseException("expired", 421)

    service.authenticate.side_effect = reject
    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            return_value=fresh,
        ),
        patch.object(next(iter(service.devices)), "play_sound") as old_sound,
        patch.object(fresh_device, "play_sound") as sound,
    ):
        await hass.services.async_call(DOMAIN, "update", {"account": USERNAME})
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            action = hass.async_create_task(
                hass.services.async_call(
                    DOMAIN,
                    "play_sound",
                    {"account": USERNAME, "device_name": "iPhone"},
                    blocking=True,
                ),
                eager_start=True,
            )
            assert not action.done()
        finally:
            release.set()
        await action
        old_sound.assert_not_called()
        sound.assert_called_once_with()


async def test_device_action_after_incomplete_recovery(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed device read leaves the old list visible but unsafe for commands."""
    service, _ = polling_service
    await _set_up_entry(hass)
    service.authenticate.side_effect = PyiCloudAPIResponseException("expired", 421)
    fresh = MagicMock(requires_2fa=False, requires_2sa=False)
    type(fresh).devices = PropertyMock(
        side_effect=PyiCloudConnectionException("offline")
    )
    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            return_value=fresh,
        ),
        patch.object(next(iter(service.devices)), "play_sound") as old_sound,
    ):
        await _poll(hass, freezer)
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                "play_sound",
                {"account": USERNAME, "device_name": "iPhone"},
                blocking=True,
            )
        assert err.value.translation_key == "device_session_changed"
        old_sound.assert_not_called()


@pytest.mark.parametrize(
    ("requires_2fa", "requires_2sa", "error", "step"),
    [
        pytest.param(True, False, None, CONF_VERIFICATION_CODE, id="two-factor"),
        pytest.param(False, True, None, CONF_TRUSTED_DEVICE, id="two-step"),
        pytest.param(
            False,
            False,
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            CONF_VERIFICATION_CODE,
            id="account-challenge",
        ),
    ],
)
async def test_reauth_during_refresh(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    requires_2fa: bool,
    requires_2sa: bool,
    error: Exception | None,
    step: str,
) -> None:
    """Cached devices cannot complete reauth after a refresh requests a code."""
    service, _ = polling_service
    service.trusted_devices = TRUSTED_DEVICES
    entry = await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()

    response = Mock(side_effect=error)

    def request_code(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        service.requires_2fa = requires_2fa
        service.requires_2sa = requires_2sa
        response()

    with (
        patch.object(service.devices, "refresh", side_effect=request_code),
        patch.object(hass.config_entries, "async_reload") as reload_entry,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            flow = hass.async_create_task(
                entry.start_reauth_flow(hass), eager_start=True
            )
            await asyncio.sleep(0)
            assert not flow.done()
        finally:
            release.set()
        assert (await flow)["step_id"] == step
        reload_entry.assert_not_called()


async def test_cached_reauth_before_manual_poll(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """An intervening cached read cannot complete a deferred challenge."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    started = threading.Event()
    release = threading.Event()

    def request_code(*, locate: bool) -> None:
        started.set()
        assert release.wait(10)
        raise PyiCloud2FARequiredException(USERNAME, Mock(spec=Response))

    with (
        patch.object(service.devices, "refresh", side_effect=request_code),
        patch.object(hass.config_entries, "async_reload") as reload_entry,
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            flow = hass.async_create_task(
                entry.start_reauth_flow(hass), eager_start=True
            )
            await asyncio.sleep(0)
            assert not flow.done()
            await _manual_poll(hass, freezer)
            await asyncio.sleep(0)
        finally:
            release.set()
        assert (await flow)["step_id"] == CONF_VERIFICATION_CODE
        await hass.async_block_till_done()
        reload_entry.assert_not_called()
        service.authenticate.assert_not_called()


async def test_passive_refresh_after_cancelled_reauth(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep the original location deadline and resume five-minute checks."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    with patch.object(
        type(service),
        "devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=PyiCloudConnectionException("offline"),
    ):
        flow = await entry.start_reauth_flow(hass)
    assert flow["errors"] == {"base": "cannot_connect"}
    with patch.object(service.devices, "refresh") as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_not_called()
        hass.config_entries.flow.async_abort(flow["flow_id"])
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=False)
        freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL - 10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert refresh.call_args_list == [call(locate=False), call(locate=True)]


@pytest.mark.parametrize(
    ("login_error", "action_error", "step", "key"),
    [
        pytest.param(
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            None,
            CONF_VERIFICATION_CODE,
            "verification_required",
            id="login-code",
        ),
        pytest.param(
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            None,
            "reauth_confirm",
            "account_not_initialized",
            id="login-lock",
        ),
        pytest.param(
            None,
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            CONF_VERIFICATION_CODE,
            "verification_required",
            id="action-code",
        ),
        pytest.param(
            None,
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            "reauth_confirm",
            "account_not_initialized",
            id="action-lock",
        ),
    ],
)
async def test_device_action_auth_failure(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    login_error: Exception | None,
    action_error: Exception | None,
    step: str,
    key: str,
) -> None:
    """Stop the command and further sign-ins before releasing the session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.authenticate.side_effect = login_error
    with (
        patch.object(service.devices, "refresh") as refresh,
        patch.object(
            next(iter(service.devices)), "play_sound", side_effect=action_error
        ) as sound,
    ):
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                "play_sound",
                {"account": USERNAME, "device_name": "iPhone"},
                blocking=True,
            )
        assert err.value.translation_key == key
        await hass.async_block_till_done()
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [step]
        assert (entry.runtime_data.api is service) is (step == CONF_VERIFICATION_CODE)
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        await _poll(hass, freezer)
        service.authenticate.assert_called_once_with()
        assert sound.call_count == int(login_error is None)
        refresh.assert_not_called()


async def test_device_action_without_session(
    hass: HomeAssistant, polling_service: tuple[MagicMock, dict]
) -> None:
    """A lost session must prevent commands to previously discovered devices."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    entry.runtime_data.api = None
    with (
        patch.object(next(iter(service.devices)), "play_sound") as sound,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            "play_sound",
            {"account": USERNAME, "device_name": "iPhone"},
            blocking=True,
        )
    assert err.value.translation_key == "account_not_initialized"
    sound.assert_not_called()


@pytest.mark.parametrize(
    ("two_factor", "two_step", "step"),
    [
        (True, False, CONF_VERIFICATION_CODE),
        (True, True, CONF_VERIFICATION_CODE),
        (False, True, CONF_TRUSTED_DEVICE),
    ],
)
async def test_active_locate_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    two_factor: bool,
    two_step: bool,
    step: str,
) -> None:
    """Route a silent challenge to the right form and pause further sign-ins."""
    service, _ = polling_service
    service.trusted_devices = TRUSTED_DEVICES
    await _set_up_entry(hass)

    def challenge(*, locate: bool) -> None:
        service.requires_2fa = two_factor
        service.requires_2sa = two_step

    with patch.object(service.devices, "refresh", side_effect=challenge) as refresh:
        await hass.services.async_call(
            DOMAIN, "update", {"account": USERNAME}, blocking=True
        )
        await hass.async_block_till_done()
        assert [flow["step_id"] for flow in _reauth_flows(hass)] == [step]
        await _poll(hass, freezer)
        await hass.services.async_call(
            DOMAIN, "update", {"account": USERNAME}, blocking=True
        )
        refresh.assert_called_once_with(locate=True)
        service.authenticate.assert_called_once_with()
        assert len(_reauth_flows(hass)) == 1


async def test_current_session_without_devices(
    hass: HomeAssistant, polling_service: tuple[MagicMock, dict]
) -> None:
    """An empty device list on the current session ends reauthentication."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    with patch.object(
        type(service),
        "devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=PyiCloudNoDevicesException,
    ):
        result = await entry.start_reauth_flow(hass)
    assert result["reason"] == "no_device"


async def test_rejected_trusted_device_lookup(
    hass: HomeAssistant, polling_service: tuple[MagicMock, dict]
) -> None:
    """A rejected lookup should allow a fresh login without sending a code."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2sa = True
    with patch.object(
        type(service),
        "trusted_devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=PyiCloudAPIResponseException("expired", 421),
    ) as trusted:
        flow = await entry.start_reauth_flow(hass)
        assert flow["step_id"] == "reauth_confirm"
        assert flow["errors"] == {"base": "unknown"}
        with patch(
            "homeassistant.components.icloud.config_flow.PyiCloudService",
            side_effect=PyiCloudConnectionException("offline"),
        ) as login:
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {CONF_PASSWORD: PASSWORD}
            )
        login.assert_called_once()
        trusted.assert_called_once_with()
    assert result["errors"] == {"base": "cannot_connect"}
    service.send_verification_code.assert_not_called()


@pytest.mark.usefixtures("polling_service")
async def test_unknown_action_device(hass: HomeAssistant) -> None:
    """Missing devices are distinct from accounts that need verification."""
    await _set_up_entry(hass)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "play_sound",
            {"account": USERNAME, "device_name": "Missing"},
            blocking=True,
        )
    assert err.value.translation_key == "no_device_found"


async def test_trusted_device_read_retry(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed trusted device lookup can retry on the same session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2sa = True
    with patch.object(
        type(service),
        "trusted_devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=[PyiCloudAPIResponseException("offline", 503), TRUSTED_DEVICES],
    ):
        flow = await entry.start_reauth_flow(hass)
        assert flow["step_id"] == "reauth_confirm"
        assert flow["errors"] == {"base": "cannot_connect"}
        assert flow["data_schema"]({}) == {CONF_PASSWORD: ""}

        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
        assert result["step_id"] == "reauth_confirm"
        assert result["errors"] == {CONF_PASSWORD: "invalid_auth"}

        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_PASSWORD: PASSWORD}
        )
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    await _poll(hass, freezer)
    service.authenticate.assert_not_called()
    assert entry.runtime_data.api is service


async def test_find_my_session_waits_for_reauth(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Leave a session with an outstanding verification challenge alone."""
    service, _ = polling_service
    await _set_up_entry(hass)
    service.requires_2fa = True
    with patch.object(service.devices, "refresh") as refresh:
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_not_called()
        service.authenticate.assert_not_called()


async def test_find_my_session_during_manual_update(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Manual location updates replace the original deadline and idle timer."""
    service, _ = polling_service
    await _set_up_entry(hass)
    with patch.object(service.devices, "refresh") as refresh:
        freezer.tick(timedelta(minutes=4))
        await hass.services.async_call(DOMAIN, "update", blocking=True)
        refresh.assert_called_once_with(locate=True)
        refresh.reset_mock()
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_not_called()
        freezer.tick(timedelta(minutes=4))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        refresh.assert_called_once_with(locate=False)


async def test_polling_survives_authentication_error(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a failing fetch does not stop the account from polling."""
    service, status = polling_service

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.iphone_battery").state == "80"

    # A transient failure used to escape the timer callback, after which no
    # further fetch was ever scheduled.
    service.authenticate.side_effect = ConnectionError("boom")

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The account recovers and the next fetch still happens.
    service.authenticate.side_effect = None
    status["batteryLevel"] = 0.5

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.iphone_battery").state == "50"


@pytest.mark.parametrize(
    ("method", "user_input"),
    [
        pytest.param(
            "validate_2fa_code", {CONF_VERIFICATION_CODE: "123456"}, id="submit"
        ),
        pytest.param("request_2fa_code", {CONF_REQUEST_NEW_CODE: True}, id="resend"),
    ],
)
async def test_lock_on_verification_request(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    method: str,
    user_input: dict[str, str | bool],
) -> None:
    """A cancelled password form must not restart a locked account."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2fa = True
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == CONF_VERIFICATION_CODE
    with patch.object(
        service,
        method,
        side_effect=PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
    ) as request:
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], user_input
        )
    request.assert_called_once()
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {CONF_PASSWORD: "account_locked"}
    assert entry.runtime_data.api is None
    hass.config_entries.flow.async_abort(flow["flow_id"])
    with patch("homeassistant.components.icloud.account.PyiCloudService") as login:
        await _poll(hass, freezer)
        await hass.services.async_call(
            DOMAIN, "update", {"account": USERNAME}, blocking=True
        )
        login.assert_not_called()
    service.authenticate.assert_not_called()


async def test_lock_reading_devices_in_reauth(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """A lock during a borrowed read must invalidate the account session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    with patch.object(
        type(service),
        "devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
    ):
        flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == "reauth_confirm"
    assert flow["errors"] == {CONF_PASSWORD: "account_locked"}
    assert entry.runtime_data.api is None


async def _reload_during_cancelled_reauth(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    flow_id: str,
    user_input: dict[str, str],
    request: Mock,
) -> None:
    """Cancel the caller while the worker still has access to session files."""
    started = threading.Event()
    release = threading.Event()

    def hold(*args: Any, **kwargs: Any) -> bool:
        started.set()
        assert release.wait(10)
        return True

    request.side_effect = hold
    task = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_id, user_input)
    )
    try:
        assert await hass.async_add_executor_job(started.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        previous = entry.runtime_data
        listeners_removed = asyncio.Event()
        previous.listeners.append(listeners_removed.set)
        reload_task = hass.async_create_task(
            hass.config_entries.async_reload(entry.entry_id)
        )
        async with asyncio.timeout(3):
            await listeners_removed.wait()
        assert entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        assert entry.runtime_data is previous
    finally:
        release.set()
    assert await reload_task
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data is not previous
    assert entry.state is ConfigEntryState.LOADED
    request.assert_called_once()


@pytest.mark.usefixtures("mock_icloud_service")
@pytest.mark.parametrize("cancel_duplicate", [False, True])
async def test_overlapping_reauth_submissions(
    hass: HomeAssistant, cancel_duplicate: bool
) -> None:
    """A duplicate password submission must leave the first code usable."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
    ):
        entry = await _set_up_entry(hass)
    [flow] = _reauth_flows(hass)
    started = threading.Event()
    release = threading.Event()
    api = MagicMock(
        requires_2fa=True,
        requires_2sa=False,
        two_factor_delivery_method="trusted_device",
    )

    def sign_in(*args: Any, **kwargs: Any) -> MagicMock:
        started.set()
        assert release.wait(10)
        return api

    configure = hass.config_entries.flow.async_configure
    flow_id = flow["flow_id"]
    with (
        patch(
            "homeassistant.components.icloud.config_flow.PyiCloudService",
            side_effect=sign_in,
        ) as login,
        patch.object(hass.config_entries, "async_reload") as reload_entry,
    ):
        first = hass.async_create_task(configure(flow_id, {CONF_PASSWORD: PASSWORD}))
        try:
            assert await hass.async_add_executor_job(started.wait, 3)
            duplicate = hass.async_create_task(
                configure(flow_id, {CONF_PASSWORD: PASSWORD}), eager_start=True
            )
            assert not duplicate.done()
            if cancel_duplicate:
                duplicate.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await duplicate
        finally:
            release.set()
        assert (await first)["step_id"] == CONF_VERIFICATION_CODE
        if not cancel_duplicate:
            assert (await duplicate)["step_id"] == CONF_VERIFICATION_CODE
        reload_entry.assert_not_called()

        def accept_code(code: str) -> bool:
            api.requires_2fa = False
            return True

        api.validate_2fa_code.side_effect = accept_code
        result = await configure(flow_id, {CONF_VERIFICATION_CODE: "123456"})
        assert result["reason"] == "reauth_successful"
        login.assert_called_once()
        api.validate_2fa_code.assert_called_once_with("123456")
        reload_entry.assert_called_once_with(entry.entry_id)


@pytest.mark.usefixtures("mock_icloud_service")
async def test_reload_waits_for_password_login(hass: HomeAssistant) -> None:
    """The constructor can still write the account's session after cancellation."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
    ):
        entry = await _set_up_entry(hass)
    [flow] = _reauth_flows(hass)
    with patch("homeassistant.components.icloud.config_flow.PyiCloudService") as login:
        await _reload_during_cancelled_reauth(
            hass, entry, flow["flow_id"], {CONF_PASSWORD: PASSWORD}, login
        )


@pytest.mark.usefixtures("mock_icloud_service")
async def test_reload_waits_for_fresh_verification(hass: HomeAssistant) -> None:
    """A session created in reauth shares storage with the next setup."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
    ):
        entry = await _set_up_entry(hass)
    [flow] = _reauth_flows(hass)
    with patch("homeassistant.components.icloud.config_flow.PyiCloudService") as login:
        api = login.return_value
        api.requires_2fa = True
        api.two_factor_delivery_method = "trusted_device"
        challenge = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_PASSWORD: PASSWORD}
        )
        assert challenge["step_id"] == CONF_VERIFICATION_CODE
        await _reload_during_cancelled_reauth(
            hass,
            entry,
            flow["flow_id"],
            {CONF_VERIFICATION_CODE: "123456"},
            api.validate_2fa_code,
        )


async def test_lock_on_password_retry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Do not resume automatic login after a password retry reports a lock."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudFailedLoginException("expired"),
    ) as setup:
        await _set_up_entry(hass)
        [flow] = _reauth_flows(hass)
        setup.reset_mock()
        with patch(
            "homeassistant.components.icloud.config_flow.PyiCloudService",
            side_effect=PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
        ) as login:
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {CONF_PASSWORD: PASSWORD}
            )
        login.assert_called_once()
        assert result["errors"] == {CONF_PASSWORD: "account_locked"}
        hass.config_entries.flow.async_abort(flow["flow_id"])
        await _poll(hass, freezer)
        setup.assert_not_called()


async def test_explicit_lock_at_login(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """An account lock cannot be recovered with a second login."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
    ) as login:
        entry = await _set_up_entry(hass)
        await _poll(hass, freezer)

    login.assert_called_once()
    assert entry.runtime_data.api is None
    assert len(_reauth_flows(hass)) == 1


@pytest.fixture
def locked_on_read() -> MagicMock:
    """Simulate a lock that leaves the service's 2FA flag set."""
    api = MagicMock(requires_2fa=False, requires_2sa=False)

    def reject() -> None:
        api.requires_2fa = True
        raise PyiCloudAccountLockedException(-20209, Mock(spec=Response))

    type(api).devices = PropertyMock(side_effect=reject)
    return api


async def test_explicit_lock_reading_devices(
    hass: HomeAssistant, locked_on_read: MagicMock
) -> None:
    """Do not replace a session when the first devices read reports a lock."""
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=locked_on_read,
    ) as login:
        entry = await _set_up_entry(hass)

    login.assert_called_once()
    locked_on_read.authenticate.assert_not_called()
    assert entry.runtime_data.api is None
    assert not entry.runtime_data.requires_verification_code
    assert [flow["step_id"] for flow in _reauth_flows(hass)] == ["reauth_confirm"]


async def test_explicit_lock_on_replacement(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    locked_on_read: MagicMock,
) -> None:
    """Discard a replacement session if its first refresh reports a lock."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.authenticate.side_effect = PyiCloudFailedLoginException("expired")
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=locked_on_read,
    ) as login:
        await _poll(hass, freezer)
        await _poll(hass, freezer)

    login.assert_called_once()
    locked_on_read.authenticate.assert_called_once()
    assert entry.runtime_data.api is None
    assert not entry.runtime_data.requires_verification_code
    assert [flow["step_id"] for flow in _reauth_flows(hass)] == ["reauth_confirm"]


@pytest.mark.parametrize("requires_2fa", [False, True])
async def test_explicit_lock_during_poll(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    requires_2fa: bool,
) -> None:
    """Stop silent recovery when Apple locks an active account."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2fa = requires_2fa
    service.authenticate.side_effect = PyiCloudAccountLockedException(
        -20209, Mock(spec=Response)
    )
    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
    ) as login:
        await _poll(hass, freezer)
        await _poll(hass, freezer)

    login.assert_not_called()
    service.authenticate.assert_called_once()
    assert entry.runtime_data.api is None
    assert not entry.runtime_data.requires_verification_code
    assert [flow["step_id"] for flow in _reauth_flows(hass)] == ["reauth_confirm"]


@pytest.mark.parametrize(
    ("step", "user_input"),
    [
        pytest.param(
            CONF_VERIFICATION_CODE, {CONF_VERIFICATION_CODE: "123456"}, id="submit"
        ),
        pytest.param(
            CONF_VERIFICATION_CODE, {CONF_REQUEST_NEW_CODE: True}, id="resend"
        ),
        pytest.param(
            CONF_TRUSTED_DEVICE, {CONF_TRUSTED_DEVICE: 0}, id="trusted-device"
        ),
    ],
)
async def test_lock_with_open_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    step: str,
    user_input: dict[str, str | bool | int],
) -> None:
    """A later lock must prevent verification through the discarded session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2fa = step == CONF_VERIFICATION_CODE
    service.requires_2sa = step == CONF_TRUSTED_DEVICE
    service.trusted_devices = TRUSTED_DEVICES
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == step

    # The server no longer reports the challenge, but its form is still open.
    service.requires_2fa = service.requires_2sa = False
    service.authenticate.side_effect = PyiCloudAccountLockedException(
        -20209, Mock(spec=Response)
    )
    await _poll(hass, freezer)
    assert entry.runtime_data.api is None
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)
    service.validate_2fa_code.assert_not_called()
    service.request_2fa_code.assert_not_called()
    service.send_verification_code.assert_not_called()
    assert result["step_id"] == "reauth_confirm"
    assert len(_reauth_flows(hass)) == 1


async def test_verification_waits_for_poll(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """A code queued behind a poll must not use a session that the poll drops."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    started = threading.Event()
    release = threading.Event()

    def lock_account() -> None:
        started.set()
        assert release.wait(10)
        raise PyiCloudAccountLockedException(-20209, Mock(spec=Response))

    service.authenticate.side_effect = lock_account
    await hass.services.async_call(DOMAIN, "update", {"account": USERNAME})
    try:
        assert await hass.async_add_executor_job(started.wait, 3)
        service.requires_2fa = True
        flow = await entry.start_reauth_flow(hass)
        submit = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                flow["flow_id"], {CONF_VERIFICATION_CODE: "123456"}
            ),
            eager_start=True,
        )
        await asyncio.sleep(0)
        service.validate_2fa_code.assert_not_called()
    finally:
        release.set()
    assert (await submit)["step_id"] == "reauth_confirm"
    service.validate_2fa_code.assert_not_called()


async def test_stale_device_error_during_reauth(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """A device error on a discarded session must not abort reauthentication."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2sa = False

    def discard_session() -> None:
        entry.runtime_data.api = None
        raise PyiCloudNoDevicesException

    with patch.object(
        type(service),
        "devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=discard_session,
    ):
        result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(PyiCloudConnectionException("offline"), id="connection"),
        pytest.param(HTTPError(response=Mock(status_code=503)), id="http"),
    ],
)
async def test_reauth_retry_after_unload(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    error: Exception,
) -> None:
    """Keep an outage retryable, but never retry through an unloaded account."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2sa = False
    with patch.object(
        type(service),
        "devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=error,
    ) as devices:
        flow = await entry.start_reauth_flow(hass)
        assert flow["step_id"] == "reauth_confirm"
        assert flow["errors"] == {"base": "cannot_connect"}
        assert await hass.config_entries.async_unload(entry.entry_id)
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_PASSWORD: PASSWORD}
        )
        devices.assert_called_once_with()
    assert result["step_id"] == "reauth_confirm"
    assert not result["errors"]


async def test_stale_trusted_device_list(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Do not send a code to a device listed by a discarded session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2sa = True
    service.trusted_devices = TRUSTED_DEVICES
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == CONF_TRUSTED_DEVICE

    def discard_session() -> list[dict[str, str]]:
        entry.runtime_data.api = None
        return TRUSTED_DEVICES

    with patch.object(
        type(service),
        "trusted_devices",
        new_callable=PropertyMock,
        create=True,
        side_effect=discard_session,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_TRUSTED_DEVICE: 0}
        )
    assert result["step_id"] == "reauth_confirm"
    service.send_verification_code.assert_not_called()


@pytest.mark.parametrize("sent", [True, False])
async def test_stale_trusted_device_send(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    sent: bool,
) -> None:
    """Discard both successful and failed code delivery on an expired session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2sa = True
    service.trusted_devices = TRUSTED_DEVICES
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == CONF_TRUSTED_DEVICE

    def discard_session(device: dict[str, str]) -> bool:
        entry.runtime_data.api = None
        return sent

    service.send_verification_code.side_effect = discard_session
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_TRUSTED_DEVICE: 0}
    )
    service.send_verification_code.assert_called_once_with(TRUSTED_DEVICES[0])
    assert result["step_id"] == "reauth_confirm"
    assert not result["errors"]


async def test_stale_code_route(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Stop before validating a code if the fallback route lost its session."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2fa = True
    service.two_factor_delivery_method = "trusted_device"
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == CONF_VERIFICATION_CODE

    def discard_session() -> None:
        entry.runtime_data.api = None

    service.two_factor_delivery_method = "unknown"
    service.use_existing_trusted_device_code.side_effect = discard_session
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_VERIFICATION_CODE: "123456"}
    )
    service.use_existing_trusted_device_code.assert_called_once_with()
    service.validate_2fa_code.assert_not_called()
    assert result["step_id"] == "reauth_confirm"


async def test_lock_while_code_request_queued(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Check that the worker skips a request queued before session loss."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    service.requires_2fa = True
    flow = await entry.start_reauth_flow(hass)
    submit = hass.async_add_executor_job

    def discard_before_start(job: Callable[..., Any], *args: Any) -> Any:
        entry.runtime_data.api = None
        return submit(job, *args)

    with patch.object(hass, "async_add_executor_job", new=discard_before_start):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_REQUEST_NEW_CODE: True}
        )
    service.request_2fa_code.assert_not_called()
    assert result["step_id"] == "reauth_confirm"


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(True, id="verified"),
        pytest.param(PyiCloudAcceptTermsException(), id="terms"),
    ],
)
async def test_lock_during_verification(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    response: bool | PyiCloudAcceptTermsException,
) -> None:
    """Ignore a stale verification result and let a fresh login proceed."""
    service, _ = polling_service
    entry = await _set_up_entry(hass)
    service.requires_2fa = True
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == CONF_VERIFICATION_CODE

    def discard_session(code: str) -> bool:
        entry.runtime_data.api = None
        return verify(code)

    verify = Mock(side_effect=[response])
    service.validate_2fa_code.side_effect = discard_session
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_VERIFICATION_CODE: "123456"}
    )
    verify.assert_called_once_with("123456")
    assert result["step_id"] == "reauth_confirm"

    fresh = MagicMock(requires_2fa=False, requires_2sa=False, devices=[MagicMock()])
    with (
        patch(
            "homeassistant.components.icloud.config_flow.PyiCloudService",
            return_value=fresh,
        ),
        patch.object(hass.config_entries, "async_reload") as reload_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_PASSWORD: PASSWORD}
        )
        assert result["reason"] == "reauth_successful"
        reload_entry.assert_called_once_with(entry.entry_id)


async def test_failed_login_is_not_retried_under_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a rejected login is left for the user to fix.

    The account still has to keep its fetch timer, which is only armed once
    update_devices() completes, so it used to sit loaded with no timer at all.
    But retrying the login while the user is already being asked to log in
    either adds failed attempts against their account or quietly succeeds and
    strands the repair they were shown. Finishing that flow reloads the entry,
    which is what recovers the account.
    """
    del polling_service  # only the patched service class is needed here

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudFailedLoginException("nope"),
    ) as service:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.runtime_data.api is None
        assert [
            flow
            for flow in hass.config_entries.flow.async_progress()
            if flow["context"]["source"] == "reauth"
        ]
        attempts = service.call_count

        freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        # The timer fired, but it did not try to log in again.
        assert service.call_count == attempts

    assert hass.states.get("sensor.iphone_battery") is None


async def test_terms_acceptance_starts_reauth(hass: HomeAssistant) -> None:
    """Test that a login waiting on new terms asks the user to act.

    Only the config flow can accept them, so the account has to stay loaded
    with its fetch timer running while the reauth flow it started is open.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudAcceptTermsException("Terms not accepted"),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.LOADED
        assert config_entry.runtime_data.api is None
        assert [
            flow
            for flow in hass.config_entries.flow.async_progress()
            if flow["context"]["source"] == "reauth"
        ]


async def test_device_without_identity_is_skipped(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a device with no id is skipped rather than stored.

    pyicloud reports every requested field, using None for the ones iCloud
    left out, so an unusable device arrives looking like any other rather
    than raising on access.
    """
    _, status = polling_service
    status["id"] = None

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Nothing is stored under a None identity, so no entity is built from one.
    assert config_entry.runtime_data.devices == {}
    assert hass.states.get("sensor.iphone_battery") is None

    # A later poll picks the device up once iCloud reports it properly.
    status["id"] = "device1"

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.iphone_battery").state == "80"


async def test_pending_check_ignores_a_skipped_device(hass: HomeAssistant) -> None:
    """Test that the pending-device retry does not read a device that was skipped.

    The first device iCloud lists has no id and is still loading, so it is
    skipped. Reading its status for the pending check would schedule a retry
    for a device that was never stored, when the one that was is online.
    """
    skipped = {**_located_device_status(0.8), "id": None, "deviceStatus": "203"}
    online = _located_device_status(0.8)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService"
    ) as service_mock:
        service_instance = MagicMock()
        service_instance.requires_2fa = False
        service_instance.requires_2sa = False
        service_instance.devices = MockDevicesWithLocation(
            USER_INFO, [StrictAppleDevice(skipped), StrictAppleDevice(online)]
        )
        service_mock.return_value = service_instance

        config_entry = MockConfigEntry(
            domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
        )
        config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    account = config_entry.runtime_data
    assert list(account.devices) == ["device1"]
    # A pending first device would have shortened the interval to 15 seconds.
    assert account.fetch_interval != 0.25


async def test_polling_resumes_after_2fa_challenge(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that polling continues across a 2FA challenge.

    update_devices() returns early while a code is outstanding, which used to
    leave nothing to schedule the fetch that would notice it had been entered.
    """
    service, status = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.iphone_battery").state == "80"

    # iCloud starts asking for a verification code.
    service.requires_2fa = True
    status["batteryLevel"] = 0.6

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.iphone_battery").state == "80"

    # The user enters the code; polling has to pick up again on its own.
    service.requires_2fa = False
    service.requires_2sa = False

    # Reading cached devices during an outage cannot confirm recovery.
    with patch.object(service.devices, "refresh", side_effect=TimeoutError):
        await _poll(hass, freezer)
    assert config_entry.runtime_data.requires_verification_code

    await _poll(hass, freezer)
    assert hass.states.get("sensor.iphone_battery").state == "60"
    with patch.object(next(iter(service.devices)), "play_sound") as sound:
        await hass.services.async_call(
            DOMAIN,
            "play_sound",
            {"account": USERNAME, "device_name": "iPhone"},
            blocking=True,
        )
        sound.assert_called_once_with()


async def test_rejected_credentials_ask_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a rejected login starts reauth instead of retrying forever."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudFailedLoginException("rejected")

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The user is asked to log in again rather than the session being retried
    # every couple of minutes indefinitely.
    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert config_entry.runtime_data.api is None


async def test_2fa_challenge_keeps_session_for_reauth(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a challenge from the recovery login is kept for code entry."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.requires_2fa = True
    service.authenticate.side_effect = PyiCloudFailedLoginException("2FA required")
    challenged = MagicMock()
    challenged.requires_2fa = True

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=challenged,
    ):
        freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert config_entry.runtime_data.api is challenged
    assert config_entry.runtime_data.requires_verification_code


async def test_2fa_exception_while_polling_asks_for_a_code(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a 2FA challenge raised while polling asks the user to log in.

    authenticate() raises out of the MFA options request before requires_2fa is
    set, so the exception is the only signal that a code is what is missing.
    Without it the challenge fell through to the transient handling and was
    retried every couple of minutes without ever asking the user.

    The forced flag carries the challenge when requires_2fa is unset, so the
    session can still be used for code entry without asking for the password.
    A recovery login can meet the same challenge; its session is the one the
    code has to go through.
    """
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.requires_2fa = False
    # Pinned: an unset MagicMock is truthy, which parks the flow on the
    # trusted-device form and hides where it really goes.
    service.requires_2sa = False
    service.authenticate.side_effect = PyiCloud2FARequiredException(
        USERNAME, Mock(spec=Response)
    )

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    # The flow waits on the user at code entry, on the challenged session.
    assert [flow["step_id"] for flow in flows] == ["verification_code"]
    assert config_entry.runtime_data.api is service
    assert config_entry.runtime_data.requires_verification_code


@pytest.mark.parametrize(
    "status",
    [
        AppleAuthError.LOGIN_TOKEN_EXPIRED,
        AppleAuthError.FIND_MY_REAUTH_REQUIRED,
    ],
)
async def test_auth_status_while_polling_asks_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    status: AppleAuthError,
) -> None:
    """Test that an authentication status while polling starts reauth.

    pyicloud only raises a dedicated exception for a 409 carrying an hsa2 body,
    so every other rejection arrives as a plain PyiCloudAPIResponseException and
    the status has to be inspected rather than the exception type.
    """
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudAPIResponseException(
        "Authentication required for Account.", status
    )

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert config_entry.runtime_data.api is None


async def test_2fa_status_while_polling_keeps_the_challenged_session(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a 2FA status keeps its session, even with an unknown route.

    The code may already be on the user's device. Dropping the session and
    asking for the password would issue a new challenge the user cannot answer
    without the code they already have.
    """
    service, _ = polling_service
    service.two_factor_delivery_method = "unknown"
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudAPIResponseException(
        "Authentication required for Account.", AppleAuthError.TWO_FACTOR_REQUIRED
    )

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    account = config_entry.runtime_data
    assert account.api is service
    assert account.requires_verification_code
    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]


async def test_other_api_error_while_polling_keeps_retrying(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a non-authentication API error keeps the loop retrying.

    Reauthenticating cannot fix a server-side failure, so it has to be treated
    as transient and the next fetch still scheduled.
    """
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudAPIResponseException(
        "Service temporarily unavailable", 503
    )

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    # The session is kept and the loop keeps going rather than parking.
    assert config_entry.runtime_data.api is not None

    service.authenticate.side_effect = None
    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert service.authenticate.call_count > 1


async def test_family_device_after_setup_time_2fa(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that an account challenged during setup still builds its devices.

    setup() returns before reading the account's owner and family names when
    iCloud asks for a verification code, and polling only runs a full
    setup again when there is no session at all. The names therefore have to
    be filled in by the poll that follows the challenge, or a family device
    can never be built.
    """
    service, status = polling_service
    status["prsId"] = MEMBER_1_PERSON_ID
    service.requires_2fa = True

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.iphone_battery") is None

    # The user enters the code.
    service.requires_2fa = False
    service.requires_2sa = False

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.iphone_battery")
    assert state is not None
    assert state.state == "80"
    assert state.attributes[ATTR_OWNER_NAME] == MEMBER_1_FULL_NAME


async def test_account_with_no_devices_keeps_polling(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that an empty device response does not kill the account.

    iCloud answers with no devices while an account is still settling, and
    the status of the first device was read without checking there was one.
    """
    service, status = polling_service
    service.devices = MockDevicesWithLocation(USER_INFO, [])

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.iphone_battery") is None

    # The devices show up on a later poll.
    service.devices = MockDevicesWithLocation(USER_INFO, [FakeAppleDevice(status)])

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.iphone_battery").state == "80"


async def test_rejected_session_on_device_refresh_asks_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a session rejected while reading the devices reaches the user.

    Refreshing the devices is where a stored session is usually turned down,
    and that request was handled as an unknown error: retried every couple of
    minutes with nothing ever shown to the user.
    """
    service, _ = polling_service

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    type(service).devices = PropertyMock(
        side_effect=PyiCloudFailedLoginException("rejected")
    )

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert config_entry.runtime_data.api is None


async def test_auth_status_on_first_device_refresh_asks_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that an authentication status on the first fetch reaches the user.

    iCloud reports most rejections as an API response carrying the status
    rather than as a dedicated exception, and the first device refresh runs
    inside setup(), where an unhandled one would leave a dead entry.
    """
    service, _ = polling_service
    type(service).devices = PropertyMock(
        side_effect=PyiCloudAPIResponseException(
            "Authentication required for Account.", AppleAuthError.LOGIN_TOKEN_EXPIRED
        )
    )

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Only the user can clear a rejection, so setup fails as an authentication
    # failure and Home Assistant starts the reauth flow and stops retrying.
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert config_entry.runtime_data.api is None


async def test_rejected_session_on_first_device_refresh_asks_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Test that a session rejected on the first fetch reaches the user.

    The exceptions pyicloud raises for a rejection, as opposed to a status on a
    plain response, end up in setup() as well, where an unhandled one would
    leave a dead entry.
    """
    service, _ = polling_service
    type(service).devices = PropertyMock(
        side_effect=PyiCloudFailedLoginException("rejected")
    )

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert config_entry.runtime_data.api is None


async def test_other_api_error_on_first_device_refresh_is_not_a_rejection(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Test that an error that is not about authentication does not ask for a login.

    Only a status that says the session has to be established again is a reason
    to send the user to the password; anything else is iCloud failing, and the
    user cannot fix that by logging in.
    """
    service, _ = polling_service
    type(service).devices = PropertyMock(
        side_effect=PyiCloudAPIResponseException("Service unavailable", 503)
    )

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is not ConfigEntryState.LOADED
    assert not [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]


async def test_unreachable_icloud_on_first_device_refresh_retries_the_setup(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Test that an unreachable iCloud is reported as a connection problem."""
    service, _ = polling_service
    type(service).devices = PropertyMock(
        side_effect=PyiCloudConnectionException(reason="Connection error")
    )

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert (
        config_entry.reason
        == "An error occurred while connecting to iCloud: Connection error"
    )
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("polling_service")
@pytest.mark.parametrize(
    ("error", "reauth"),
    [
        pytest.param(
            PyiCloudAPIResponseException(
                "Authentication required", AppleAuthError.LOGIN_TOKEN_EXPIRED
            ),
            True,
            id="auth-status",
        ),
        pytest.param(PyiCloudFailedLoginException("rejected"), True, id="failed-login"),
        pytest.param(
            PyiCloudAPIResponseException("Service unavailable", 503),
            False,
            id="other-status",
        ),
    ],
)
async def test_devices_rejected_after_the_first_read_are_left_to_the_user(
    hass: HomeAssistant,
    error: Exception,
    reauth: bool,
) -> None:
    """Test that a rejection from the closing device update reaches the user.

    The devices were read once to get this far, so this one rarely fails; when
    it does, the entry still loads and the timer keeps polling.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch.object(IcloudAccount, "update_devices", side_effect=error):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert bool(hass.config_entries.flow.async_progress()) is reauth
    assert (config_entry.state is ConfigEntryState.LOADED) is reauth


async def test_auth_status_on_device_refresh_while_polling_asks_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a status from reading the devices while polling starts reauth.

    A rejected session is usually turned down when the devices are read rather
    than when logging in, and as a plain response carrying the status, so it
    is the status that has to be inspected to tell it from an outage.
    """
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    type(service).devices = PropertyMock(
        side_effect=PyiCloudAPIResponseException(
            "Authentication required for Account.", AppleAuthError.LOGIN_TOKEN_EXPIRED
        )
    )

    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert config_entry.runtime_data.api is None


async def test_missing_webauth_cookie_asks_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a cached Apple ID token without the iCloud web session reauths.

    pyicloud reuses the cached session while its token validates, but the
    setup endpoint needs the X-APPLE-WEBAUTH-TOKEN cookie. Without it every
    webservice request is rejected with 421, so a poll would otherwise look
    healthy and never raise an authentication failure the user could act on.
    """
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.session.cookies.get.return_value = None
    with patch.object(IcloudAccount, "_poll_devices") as poll:
        freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    poll.assert_not_called()
    assert config_entry.runtime_data.api is None
    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]


async def test_a_failed_setup_retry_keeps_the_account_polling(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a poll that cannot rebuild the session still arms the next one.

    With no session and nobody being asked to log in, a poll builds the service
    again. Whatever that raises must not escape into the event loop, which
    would stop the account polling for good; it is logged and retried.

    Simulate no pending reauth flow because the calendar and Reminders
    coordinators may independently start one when there is no session.
    """
    del polling_service  # only the patched service class is needed here

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    account = config_entry.runtime_data
    account.api = None

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            side_effect=Exception("boom"),
        ),
        patch.object(account, "_schedule_next_fetch") as schedule,
        patch.object(account, "_reauth_pending", return_value=False),
    ):
        await hass.services.async_call(DOMAIN, "update", blocking=True)

    assert "Error setting up iCloud account, will retry" in caplog.text
    assert account.api is None
    schedule.assert_called_once()

    # The next poll builds the session once iCloud lets it.
    with (
        patch.object(account, "_schedule_next_fetch"),
        patch.object(account, "_reauth_pending", return_value=False),
    ):
        await hass.services.async_call(DOMAIN, "update", blocking=True)

    assert account.api is not None


async def test_device_without_a_status_keeps_the_account_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a device iCloud reports no status for does not end setup.

    The pending-device check read the field straight off the payload, which
    raises for a device that does not carry it. update_devices() runs inside
    setup() before any timer is armed, so that left the entry loaded and never
    polling again.
    """
    status = _located_device_status(0.8)
    del status[DEVICE_STATUS]

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService"
    ) as service_mock:
        service_instance = MagicMock()
        service_instance.requires_2fa = False
        service_instance.requires_2sa = False
        service_instance.devices = MockDevicesWithLocation(
            USER_INFO, [StrictAppleDevice(status)]
        )
        service_mock.return_value = service_instance

        config_entry = MockConfigEntry(
            domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
        )
        config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.LOADED

        # The fetch timer is armed at the end of update_devices(), so reaching
        # a second fetch is what says the first one ran to the end.
        service_instance.authenticate.reset_mock()
        freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert service_instance.authenticate.called


class UnavailableService:
    """A session whose Find My webservice cannot be read."""

    requires_2fa = False
    requires_2sa = False

    @property
    def devices(self) -> Any:
        """Fail the way a service Apple will not answer for does."""
        raise PyiCloudAPIResponseException("Service unavailable", 503)


async def test_a_failed_fetch_keeps_the_reported_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    icloud_devices: list[dict[str, Any]],
) -> None:
    """Test that a poll which cannot read the devices removes none of them.

    What Apple currently reports is what tells a device went missing, so a
    fetch that dies before reaching that answer has to leave the devices
    alone: an error is not the account reporting nothing.
    """
    icloud_devices.extend([DEVICE, DEVICE_2])

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        entry_id="test",
        unique_id=USERNAME,
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    account = config_entry.runtime_data

    account.api = UnavailableService()
    await hass.async_add_executor_job(account.update_devices)
    await hass.async_block_till_done()

    assert set(account.devices) == {"device1", "device6"}
    for device_id in ("device1", "device6"):
        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, device_id), config_entry.entry_id
            )
            is not None
        )


async def test_a_pending_fetch_keeps_the_devices_it_did_not_list(
    hass: HomeAssistant,
    icloud_devices: list[dict[str, Any]],
) -> None:
    """Test that a device missing from a still-loading list is kept.

    Apple lists the account in stages and reports the read as pending until
    it is finished, so the devices left out of such a read are not gone from
    the account yet.
    """
    icloud_devices.extend([DEVICE, DEVICE_2])

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        entry_id="test",
        unique_id=USERNAME,
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    account = config_entry.runtime_data
    assert set(account.devices) == {"device1", "device6"}

    # The iPad has not shown up yet and the iPhone it does list is still
    # loading, so the read is only a slice of the account.
    icloud_devices.pop()
    icloud_devices[0] = {**DEVICE, "deviceStatus": "203"}

    await hass.async_add_executor_job(account.update_devices)
    await hass.async_block_till_done()

    assert set(account.devices) == {"device1", "device6"}
    # A pending read shortens the interval to the 15 second retry.
    assert account.fetch_interval == 0.25

    # The listing finishes, and the iPad is still not in it.
    icloud_devices[0] = DEVICE

    await hass.async_add_executor_job(account.update_devices)
    await hass.async_block_till_done()

    assert set(account.devices) == {"device1"}


def _setup_reauth_flows(hass: HomeAssistant) -> list:
    """Return reauth flows waiting on the user in setup tests."""
    return _reauth_flows(hass)


def _reauth_flows(hass: HomeAssistant) -> list:
    """Return the reauth flows waiting on the user."""
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]


def _setup_service(device: MockAppleDeviceWithFeatures) -> MagicMock:
    """Build a live service reporting the device the test controls."""
    api = MagicMock()
    api.requires_2fa = False
    api.requires_2sa = False
    api.two_factor_delivery_method = "trusted_device"
    api.devices = MockDevicesContainerWithFeatures(USER_INFO, [device])
    return api


class _RejectFirstDeviceRead:
    """Service that turns down the first devices read of a stored session."""

    def __init__(self, api: MagicMock, device: MockAppleDeviceWithFeatures) -> None:
        """Wrap a working service with one rejected read."""
        self._api = api
        self._device = device
        self.reads = 0

    @property
    def devices(self) -> MockDevicesContainerWithFeatures:
        """Reject once, then report the devices the way iCloud does."""
        self.reads += 1
        if self.reads == 1:
            raise PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response))
        return MockDevicesContainerWithFeatures(USER_INFO, [self._device])

    def __getattr__(self, name: str) -> Any:
        """Delegate everything else to the working service."""
        return getattr(self._api, name)


async def _assert_setup_recovered(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    device: MockAppleDeviceWithFeatures,
) -> None:
    """Check the entry is up on the recovered session and keeps polling it."""
    assert config_entry.state is ConfigEntryState.LOADED
    assert not _setup_reauth_flows(hass)
    assert hass.states.get("sensor.iphone_battery").state == "80"

    device._status["batteryLevel"] = 0.5
    freezer.tick(timedelta(minutes=DEFAULT_MAX_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.iphone_battery").state == "50"
    assert not _setup_reauth_flows(hass)


async def test_setup_recovers_a_rejection_at_service_construction(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A session turned down while building the service is replaced in setup."""
    device = MockAppleDeviceWithFeatures(dict(DEVICE))
    fresh_api = _setup_service(device)
    attempts = 0

    def build_service(*args: Any, **kwargs: Any) -> MagicMock:
        nonlocal attempts
        attempts += 1
        assert kwargs["authenticate"] is (attempts == 1)
        if attempts == 1:
            raise PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response))
        return fresh_api

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            side_effect=build_service,
        ),
        patch(
            "homeassistant.components.icloud.account.async_track_point_in_utc_time",
            wraps=async_track_point_in_utc_time,
        ) as schedule,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert schedule.call_count == 1

    assert attempts == 2
    await _assert_setup_recovered(hass, freezer, config_entry, device)


async def test_setup_recovers_a_rejection_at_device_read(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A session turned down while reading device info is replaced in setup."""
    device = MockAppleDeviceWithFeatures(dict(DEVICE))
    fresh_api = _setup_service(device)
    first_api = _RejectFirstDeviceRead(_setup_service(device), device)
    attempts = 0

    def build_service(*args: Any, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        assert kwargs["authenticate"] is (attempts == 1)
        return first_api if attempts == 1 else fresh_api

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            side_effect=build_service,
        ),
        patch(
            "homeassistant.components.icloud.account.async_track_point_in_utc_time",
            wraps=async_track_point_in_utc_time,
        ) as schedule,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert schedule.call_count == 1

    assert attempts == 2
    assert first_api.reads == 1
    await _assert_setup_recovered(hass, freezer, config_entry, device)


async def test_reload_recovers_a_rejection_at_service_construction(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A restart-style reload recovers without asking the user to log in again."""
    device = MockAppleDeviceWithFeatures(dict(DEVICE))
    fresh_api = _setup_service(device)
    armed = False
    failed = False

    def build_service(*args: Any, **kwargs: Any) -> MagicMock:
        nonlocal failed
        if armed and not failed:
            failed = True
            raise PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response))
        return fresh_api

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            side_effect=build_service,
        ),
        patch(
            "homeassistant.components.icloud.account.async_track_point_in_utc_time",
            wraps=async_track_point_in_utc_time,
        ) as schedule,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert schedule.call_count == 1

        device_ids = {
            entry.id
            for entry in dr.async_entries_for_config_entry(
                device_registry, config_entry.entry_id
            )
        }
        entity_ids = {
            entry.entity_id
            for entry in er.async_entries_for_config_entry(
                entity_registry, config_entry.entry_id
            )
        }
        assert device_ids and entity_ids
        schedule.reset_mock()

        armed = True
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert schedule.call_count == 1

    assert failed
    assert {
        entry.id
        for entry in dr.async_entries_for_config_entry(
            device_registry, config_entry.entry_id
        )
    } == device_ids
    assert {
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
    } == entity_ids
    await _assert_setup_recovered(hass, freezer, config_entry, device)


async def test_setup_reports_one_repair_when_recovery_fails(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A rejection the stored session cannot fix reaches the user once."""
    attempts = 0

    def build_service(*args: Any, **kwargs: Any) -> MagicMock:
        nonlocal attempts
        attempts += 1
        raise PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response))

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            side_effect=build_service,
        ),
        patch(
            "homeassistant.components.icloud.account.async_track_point_in_utc_time",
            wraps=async_track_point_in_utc_time,
        ) as schedule,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert schedule.call_count == 1

    assert attempts == 2
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(_setup_reauth_flows(hass)) == 1
    assert [flow["step_id"] for flow in _setup_reauth_flows(hass)] == ["reauth_confirm"]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            PyiCloudAPIResponseException(
                "Authentication required for Account.",
                AppleAuthError.LOGIN_TOKEN_EXPIRED,
            ),
            id="auth-status",
        ),
        pytest.param(PyiCloudFailedLoginException("rejected"), id="failed-login"),
        pytest.param(
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            id="auth-required",
        ),
    ],
)
async def test_setup_does_not_replace_a_session_under_an_active_repair(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Test that an active repair keeps its rejected session untouched."""
    monkeypatch.setattr(IcloudAccount, "_reauth_pending", lambda self: True)
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService", side_effect=error
    ) as service:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert service.call_count == 1
    assert [flow["step_id"] for flow in _setup_reauth_flows(hass)] == ["reauth_confirm"]


async def test_setup_recovery_stands_down_when_another_poll_recovered(
    hass: HomeAssistant,
) -> None:
    """Test that recovery does not replace a session another poll installed."""
    device = MockAppleDeviceWithFeatures(dict(DEVICE))
    rejecting = _RejectFirstDeviceRead(_setup_service(device), device)
    recover = IcloudAccount._recover_setup_rejection

    def _another_poll_recovers_first(
        account: IcloudAccount, err: Exception, rejected: Any
    ) -> bool:
        account.api = _setup_service(device)
        return recover(account, err, rejected)

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.icloud.account.PyiCloudService",
            return_value=rejecting,
        ) as service,
        patch.object(
            IcloudAccount,
            "_recover_setup_rejection",
            autospec=True,
            side_effect=_another_poll_recovers_first,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert service.call_count == 1
    assert rejecting.reads == 1


async def test_setup_recovery_outage_leaves_repair_to_setup(
    hass: HomeAssistant,
) -> None:
    """Test that an outage while rebuilding the service leaves repair to setup."""
    device = MockAppleDeviceWithFeatures(dict(DEVICE))
    rejecting = _RejectFirstDeviceRead(_setup_service(device), device)
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=[rejecting, PyiCloudConnectionException("offline")],
    ) as service:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert service.call_count == 2
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(_setup_reauth_flows(hass)) == 1


@pytest.mark.parametrize(
    ("error", "expected_step"),
    [
        pytest.param(
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            "verification_code",
            id="challenge",
        ),
        pytest.param(
            PyiCloudFailedLoginException("still rejected"),
            "reauth_confirm",
            id="rejected",
        ),
    ],
)
async def test_setup_recovery_handles_a_rejected_replacement(
    hass: HomeAssistant, error: Exception, expected_step: str
) -> None:
    """Test that a second rejection ends the bounded setup recovery."""
    fresh = _setup_service(MockAppleDeviceWithFeatures(dict(DEVICE)))
    fresh.authenticate.side_effect = error
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=[
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            fresh,
        ],
    ) as service:
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert service.call_count == 2
    assert [flow["step_id"] for flow in _setup_reauth_flows(hass)] == [expected_step]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            PyiCloudAPIResponseException(
                "Authentication required for Account.",
                AppleAuthError.LOGIN_TOKEN_EXPIRED,
            ),
            id="auth-status",
        ),
        pytest.param(PyiCloudFailedLoginException("rejected"), id="failed-login"),
        pytest.param(
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            id="auth-required",
        ),
        pytest.param(
            PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
            id="2fa-exception",
        ),
        pytest.param(
            PyiCloudAPIResponseException(
                "Authentication required for Account.",
                AppleAuthError.TWO_FACTOR_REQUIRED,
            ),
            id="2fa-status",
        ),
    ],
)
async def test_a_rejected_session_is_replaced_by_a_fresh_login(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test that a session iCloud turns down is replaced without asking the user."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    account = config_entry.runtime_data
    (device,) = account.devices.values()
    assert hass.states.get("sensor.iphone_battery").state == "80"

    fresh_apple_device = FakeAppleDevice(_located_device_status(0.5))
    fresh = MagicMock()
    fresh.requires_2fa = False
    fresh.requires_2sa = False
    fresh.devices = MockDevicesWithLocation(USER_INFO, [fresh_apple_device])
    service.authenticate.side_effect = error

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=fresh,
    ) as login:
        await _poll(hass, freezer)

    assert login.call_count == 1
    assert not _reauth_flows(hass)
    assert account.api is fresh
    assert hass.states.get("sensor.iphone_battery").state == "50"
    assert device.device is fresh_apple_device
    assert account.calendar_coordinator is not None
    assert account.calendar_coordinator._calendars is fresh.calendar
    assert account.reminders_coordinator is not None
    assert account.reminders_coordinator.reminders is fresh.reminders

    button = entity_registry.async_get_entity_id("button", DOMAIN, "device1_play_sound")
    assert button is not None
    with patch.object(fresh_apple_device, "play_sound") as play_sound:
        await hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
    play_sound.assert_called_once_with()


async def test_setup_recovery_propagates_an_unrelated_replacement_error(
    hass: HomeAssistant,
) -> None:
    """Test that an outage during recovery is retried, not blamed on credentials."""
    fresh = MagicMock()
    fresh.authenticate.side_effect = ConnectionError("not an auth failure")
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=[
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            fresh,
        ],
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert not _setup_reauth_flows(hass)


async def test_device_read_status_recovers_with_the_stored_session(
    hass: HomeAssistant,
) -> None:
    """Test that an auth status from the device read gets one silent recovery."""
    device = MockAppleDeviceWithFeatures(dict(DEVICE))
    api = _setup_service(device)

    class _RejectDeviceRead:
        """Report one rejected devices read, then delegate to the live service."""

        def __init__(self) -> None:
            self.failed = False

        @property
        def devices(self) -> MockDevicesContainerWithFeatures:
            if not self.failed:
                self.failed = True
                raise PyiCloudAPIResponseException(
                    "Authentication required for Account.",
                    AppleAuthError.LOGIN_TOKEN_EXPIRED,
                )
            return api.devices

        def __getattr__(self, name: str) -> Any:
            return getattr(api, name)

    fresh_device = MockAppleDeviceWithFeatures(dict(DEVICE))
    fresh_device._status["batteryLevel"] = 0.5
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=[_RejectDeviceRead(), _setup_service(fresh_device)],
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.iphone_battery").state == "50"
    assert not _setup_reauth_flows(hass)


async def test_a_fresh_login_is_tried_once_before_asking_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a rejection the fresh login cannot fix is left to the user."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudFailedLoginException("rejected")

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudFailedLoginException("still rejected"),
    ) as login:
        await _poll(hass, freezer)

        assert login.call_count == 1
        assert _reauth_flows(hass)
        assert config_entry.runtime_data.api is None

        await _poll(hass, freezer)

        assert login.call_count == 1


async def test_a_challenge_the_fresh_login_meets_too_is_left_to_the_user(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a code is asked for when the fresh login is challenged as well."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloud2FARequiredException(
        USERNAME, Mock(spec=Response)
    )
    challenged = MagicMock()
    challenged.requires_2fa = True

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=challenged,
    ) as login:
        await _poll(hass, freezer)

    assert login.call_count == 1
    assert _reauth_flows(hass)
    assert config_entry.runtime_data.api is challenged


async def test_a_challenge_during_recovery_keeps_the_new_session(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a challenge on the replacement session survives to code entry."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudFailedLoginException("rejected")
    challenged = MagicMock()
    challenged.authenticate.side_effect = PyiCloud2FARequiredException(
        USERNAME, Mock(spec=Response)
    )

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=challenged,
    ) as login:
        await _poll(hass, freezer)

    assert login.call_count == 1
    assert _reauth_flows(hass)
    assert config_entry.runtime_data.api is challenged
    assert config_entry.runtime_data.requires_verification_code


async def test_a_session_held_by_the_reauth_flow_is_not_replaced(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that polling leaves the session the user is entering a code for."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloud2FARequiredException(
        USERNAME, Mock(spec=Response)
    )
    challenged = MagicMock()
    challenged.requires_2fa = True
    challenged.authenticate.side_effect = PyiCloud2FARequiredException(
        USERNAME, Mock(spec=Response)
    )

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        return_value=challenged,
    ) as login:
        await _poll(hass, freezer)
        assert login.call_count == 1
        assert _reauth_flows(hass)

        # A second poll of the challenged session must not log in under the
        # user, who may be entering a code on the current one.
        await _poll(hass, freezer)

    assert login.call_count == 1
    assert config_entry.runtime_data.api is challenged


async def test_a_login_that_fails_for_another_reason_keeps_the_session(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that an outage while logging in again does not lose the session."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    service.authenticate.side_effect = PyiCloudFailedLoginException("rejected")

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=PyiCloudConnectionException("unreachable"),
    ) as login:
        await _poll(hass, freezer)

    assert login.call_count == 1
    assert not _reauth_flows(hass)
    assert config_entry.runtime_data.api is service


async def test_polls_that_overlap_log_in_once(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Test that two polls meeting the same rejection share one new session."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    account = config_entry.runtime_data

    service.authenticate.side_effect = PyiCloudFailedLoginException("rejected")
    fresh = MagicMock()
    fresh.requires_2fa = False
    fresh.requires_2sa = False
    fresh.devices = MockDevicesWithLocation(
        USER_INFO, [FakeAppleDevice(_located_device_status(0.5))]
    )

    def slow_login(*args: Any, **kwargs: Any) -> MagicMock:
        # Long enough for the other poll to reach the same rejection.
        time.sleep(0.2)
        return fresh

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=slow_login,
    ) as login:
        await asyncio.gather(
            hass.services.async_call(DOMAIN, "update", blocking=True),
            hass.services.async_call(DOMAIN, "update", blocking=True),
        )

    assert login.call_count == 1
    assert account.api is fresh


async def test_a_poll_that_waited_for_a_refused_login_stands_down(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the poll waiting on a login that was refused does not fail."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    account = config_entry.runtime_data

    service.authenticate.side_effect = PyiCloudFailedLoginException("rejected")

    def refused_login(*args: Any, **kwargs: Any) -> MagicMock:
        time.sleep(0.2)
        raise PyiCloudFailedLoginException("still rejected")

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService",
        side_effect=refused_login,
    ) as login:
        await asyncio.gather(
            hass.services.async_call(DOMAIN, "update", blocking=True),
            hass.services.async_call(DOMAIN, "update", blocking=True),
        )

    assert login.call_count == 1
    assert account.api is None
    assert "Error updating iCloud devices" not in caplog.text


async def test_a_stale_poll_failure_does_not_discard_the_new_session(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
) -> None:
    """Test that a failure of a replaced session is ignored.

    Two polls can overlap, and the session the first one failed on may already
    have been replaced by the second. Acting on that stale failure would
    discard the new session, possibly one held by an open verification form.
    """
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    account = config_entry.runtime_data

    fresh = MagicMock()
    fresh.requires_2fa = True

    def _fail_after_replacement() -> None:
        account.api = fresh
        raise PyiCloudFailedLoginException("stale rejection")

    service.authenticate.side_effect = _fail_after_replacement
    await hass.async_add_executor_job(account._poll_devices)

    assert account.api is fresh
    assert not _reauth_flows(hass)


async def test_a_challenge_under_an_active_flow_keeps_the_session(
    hass: HomeAssistant,
    polling_service: tuple[MagicMock, dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a challenged poll does not discard the session the form uses."""
    service, _ = polling_service
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    account = config_entry.runtime_data
    account.requires_verification_code = True
    monkeypatch.setattr(account, "_reauth_pending", lambda: True)
    service.authenticate.side_effect = PyiCloud2FARequiredException(
        USERNAME, Mock(spec=Response)
    )

    await hass.async_add_executor_job(account._poll_devices)

    assert account.api is service
    assert account.requires_verification_code
    assert account.fetch_interval == account.max_interval


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            PyiCloudAPIResponseException("Server error", 502), id="api-response"
        ),
        pytest.param(HTTPError(response=MagicMock(status_code=503)), id="http-error"),
    ],
)
async def test_setup_server_error_retries_without_a_password_repair(
    hass: HomeAssistant, error: Exception
) -> None:
    """Test that a 5xx during setup is retried, not blamed on the password."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.icloud.account.PyiCloudService", side_effect=error
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            PyiCloudServiceUnavailable("unavailable"), id="service-unavailable"
        ),
        pytest.param(
            PyiCloudAPIResponseException("Server error", "503"), id="string-status"
        ),
    ],
)
def test_server_error_detection_covers_non_numeric_shapes(error: Exception) -> None:
    """Test that all library outage shapes are recognised as server errors."""
    assert is_server_error(error)
