"""Tests for the Mitsubishi Comfort integration setup."""

from collections.abc import Generator
from dataclasses import replace
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from mitsubishi_comfort import DeviceInfo, DeviceStatus
from mitsubishi_comfort.exceptions import AuthenticationError, DeviceConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant import config_entries
from homeassistant.components.mitsubishi_comfort.const import (
    CONF_ADDRESSES,
    CONF_CREDENTIALS,
    DEFAULT_SCAN_INTERVAL,
    DISCOVERED_DEVICES,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .conftest import (
    MOCK_ADDRESS,
    MOCK_MAC,
    MOCK_PASSWORD,
    MOCK_SERIAL,
    MOCK_USERNAME,
    create_mock_indoor_unit,
)

LIVING_ROOM = "climate.living_room"
BEDROOM = "climate.bedroom"


@pytest.fixture
def mock_two_devices(
    mock_config_entry: MockConfigEntry,
    mock_cloud_account: AsyncMock,
    mock_device_info: DeviceInfo,
) -> Generator[tuple[MagicMock, MagicMock]]:
    """Discover two units with known local addresses."""
    second_info = replace(
        mock_device_info, serial="SECOND", label="Bedroom", mac="11:22:33:44:55:66"
    )
    mock_cloud_account.discover_devices.return_value["SECOND"] = second_info
    mock_config_entry.data[CONF_ADDRESSES][second_info.mac] = "192.168.1.101"
    first = create_mock_indoor_unit()
    second = create_mock_indoor_unit()
    second.serial = "SECOND"
    second.name = "Bedroom"
    with patch(
        "homeassistant.components.mitsubishi_comfort._make_device",
        side_effect=[first, second],
    ):
        yield first, second


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(False, id="no-data"),
        pytest.param(DeviceConnectionError("offline"), id="connection-error"),
    ],
)
async def test_setup_partial_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_two_devices: tuple[MagicMock, MagicMock],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    failure: bool | DeviceConnectionError,
) -> None:
    """An initially offline unit recovers through polling without blocking others."""
    healthy, offline = mock_two_devices
    recovered_status = offline.status
    offline.status = DeviceStatus()
    offline.update_status.side_effect = [failure, failure, True]
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(LIVING_ROOM).state == "cool"
    assert hass.states.get(BEDROOM).state == STATE_UNAVAILABLE
    assert caplog.text.count("Error fetching initial data for Bedroom:") == 1
    healthy.update_status.assert_awaited_once()
    offline.update_status.assert_awaited_once()

    caplog.clear()
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert offline.update_status.await_count == 2
    assert hass.states.get(LIVING_ROOM).state == "cool"
    assert hass.states.get(BEDROOM).state == STATE_UNAVAILABLE
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]

    offline.status = recovered_status
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert offline.update_status.await_count == 3
    assert hass.states.get(BEDROOM).state == "cool"
    assert hass.states.get(BEDROOM).attributes["current_temperature"] == 23.5
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(False, id="no-data"),
        pytest.param(DeviceConnectionError("offline"), id="connection-error"),
    ],
)
async def test_setup_all_devices_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_two_devices: tuple[MagicMock, MagicMock],
    failure: bool | DeviceConnectionError,
) -> None:
    """Retry setup when none of the units can be reached."""
    first, second = mock_two_devices
    first.update_status.side_effect = [failure]
    second.update_status.side_effect = [failure]
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    first.update_status.assert_awaited_once()
    second.update_status.assert_awaited_once()
    assert hass.states.get(LIVING_ROOM) is None
    assert hass.states.get(BEDROOM) is None


@pytest.mark.usefixtures("mock_two_devices")
async def test_setup_unexpected_refresh_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Partial setup must not suppress unexpected coordinator errors."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.mitsubishi_comfort.coordinator.MitsubishiComfortCoordinator.async_config_entry_first_refresh",
        side_effect=[None, RuntimeError("unexpected")],
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


def _cache_entry(ip: str, mac: str = MOCK_MAC) -> DhcpServiceInfo:
    """Build a DHCP cache entry (the cache stores MACs without separators)."""
    return DhcpServiceInfo(
        ip=ip, hostname="kumo", macaddress=mac.replace(":", "").lower()
    )


async def test_setup_entry_success(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
) -> None:
    """Test successful setup of a config entry."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get_entity_id("climate", DOMAIN, "SERIAL001")


async def test_setup_entry_device_owns_session(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_cloud_account: AsyncMock,
    mock_indoor_unit: MagicMock,
) -> None:
    """Test LAN devices get no shared session.

    The adapters have room for very few connections; only a session the
    library owns is closed after each poll.
    """
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.mitsubishi_comfort.IndoorUnit",
        return_value=mock_indoor_unit,
    ) as mock_indoor_unit_cls:
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_indoor_unit_cls.call_args.kwargs.get("session") is None


@pytest.mark.parametrize(
    ("exception", "expected_state"),
    [
        (AuthenticationError("bad creds"), ConfigEntryState.SETUP_ERROR),
        (DeviceConnectionError("Connection refused"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_entry_login_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_cloud_account: AsyncMock,
    exception: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test setup translates login failures into the expected config entry state."""
    mock_config_entry.add_to_hass(hass)
    mock_cloud_account.login.side_effect = exception

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


async def test_setup_entry_no_devices_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test setup raises a setup error when no devices are found."""
    mock_config_entry.add_to_hass(hass)
    mock_cloud_account.discover_devices.return_value = {}

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_no_address_loads_and_registers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test setup with no known LAN address loads and registers the device.

    The cloud returns each device's credentials but never its LAN IP. Without a
    resolved address the device cannot be polled, so it creates no entity — but
    it is registered with its MAC so "registered_devices" DHCP discovery can
    supply the IP and reload the entry. Setup must not retry (which would hammer
    the cloud API) since retrying can never resolve the address. The missing
    address is surfaced as a repair issue rather than failing silently.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert not er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, dr.format_mac(MOCK_MAC)), entry.entry_id
    )
    issue_id = f"missing_address_{entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.config_entry_id == entry.entry_id
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.data == {"entry_id": entry.entry_id}

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("entry_data", "cache", "expected_addresses", "expect_issue"),
    [
        pytest.param(
            {CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
            [_cache_entry(MOCK_ADDRESS)],
            {dr.format_mac(MOCK_MAC): MOCK_ADDRESS},
            False,
            id="seeds_missing_address",
        ),
        pytest.param(
            {
                CONF_USERNAME: MOCK_USERNAME,
                CONF_PASSWORD: MOCK_PASSWORD,
                CONF_ADDRESSES: {dr.format_mac(MOCK_MAC): MOCK_ADDRESS},
            },
            [_cache_entry("192.168.1.222")],
            {dr.format_mac(MOCK_MAC): MOCK_ADDRESS},
            False,
            id="stored_address_wins",
        ),
        pytest.param(
            {CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
            [_cache_entry("192.168.1.60", mac="99:99:99:99:99:99")],
            {},
            True,
            id="ignores_unowned_mac",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_integration")
async def test_setup_entry_dhcp_cache_seeding(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    entry_data: dict[str, Any],
    cache: list[DhcpServiceInfo],
    expected_addresses: dict[str, str],
    expect_issue: bool,
) -> None:
    """Test setup consults the DHCP discovery cache for missing addresses.

    A device sighted before it was registered never re-fires
    registered_devices discovery, so setup looks the sighting cache up instead
    of waiting for a new sighting. Stored addresses are never overwritten by
    the cache (live discovery handles genuine IP changes), and sightings of
    MACs the account does not own are ignored.
    """
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data, unique_id="user-12345")
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.mitsubishi_comfort.async_discovered_service_info",
        return_value=cache,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data.get(CONF_ADDRESSES, {}) == expected_addresses
    issue = issue_registry.async_get_issue(DOMAIN, f"missing_address_{entry.entry_id}")
    assert (issue is not None) is expect_issue


async def test_setup_entry_caches_and_replays_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
) -> None:
    """Test credentials are persisted on the entry and replayed to discovery."""
    mock_account, _ = mock_setup_integration
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # The first setup has nothing to replay and persists the discovered
    # credentials for the next one.
    assert mock_account.discover_devices.call_args.kwargs["cached_credentials"] == {}
    credentials = {
        MOCK_SERIAL: {
            "password": "dGVzdHBhc3M=",
            "crypto_serial": "0102030405060708090a",
            "mac": MOCK_MAC,
        }
    }
    assert mock_config_entry.data[CONF_CREDENTIALS] == credentials

    # A reload replays the persisted credentials so discovery can skip the
    # rate-limited Socket.IO fetch.
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_account.discover_devices.call_args.kwargs["cached_credentials"] == (
        credentials
    )


async def test_setup_entry_resolves_address_from_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
) -> None:
    """Test the LAN address is injected from the entry's persisted cache.

    The cloud-discovered device carries no address; the entity is only created
    because the entry holds a previously resolved address for the device's MAC.
    """
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get_entity_id("climate", DOMAIN, "SERIAL001")
    assert mock_config_entry.data[CONF_ADDRESSES][dr.format_mac(MOCK_MAC)] == (
        MOCK_ADDRESS
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, f"missing_address_{mock_config_entry.entry_id}"
    )


async def test_setup_entry_prunes_stale_addresses(
    hass: HomeAssistant,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
) -> None:
    """Test a stored address for a device no longer on the account is dropped."""
    stale_mac = dr.format_mac("99:99:99:99:99:99")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: MOCK_USERNAME,
            CONF_PASSWORD: MOCK_PASSWORD,
            CONF_ADDRESSES: {
                dr.format_mac(MOCK_MAC): MOCK_ADDRESS,
                stale_mac: "192.168.1.99",
            },
        },
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_ADDRESSES] == {dr.format_mac(MOCK_MAC): MOCK_ADDRESS}


async def test_setup_entry_skips_incomplete_devices(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_device_info: DeviceInfo,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup skips devices the cloud returned incomplete data for.

    Without a password and cryptoSerial the local API cannot be authenticated,
    and without a MAC the device cannot be keyed in the address cache, so the
    device is skipped (no coordinator, no entity) and the gap is logged. Any
    recovered field is still cached — discover_devices() consumes them
    independently, and the password in particular may never be returned by
    the throttled Socket.IO fetch again.
    """
    incomplete_info = DeviceInfo(
        serial="SERIAL002",
        label="Bedroom",
        address="",
        mac="11:22:33:44:55:66",
        unit_type="ductless",
        password="",
        crypto_serial="",
    )
    no_mac_info = DeviceInfo(
        serial="SERIAL003",
        label="Attic",
        address="",
        mac="",
        unit_type="ductless",
        password="dGVzdHBhc3M=",
        crypto_serial="0102030405060708090a",
    )
    mock_account, _ = mock_setup_integration
    mock_account.discover_devices.return_value = {
        "SERIAL001": mock_device_info,
        "SERIAL002": incomplete_info,
        "SERIAL003": no_mac_info,
    }
    mock_config_entry.add_to_hass(hass)

    with caplog.at_level(
        logging.DEBUG, logger="homeassistant.components.mitsubishi_comfort"
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get_entity_id("climate", DOMAIN, "SERIAL001")
    assert entity_registry.async_get_entity_id("climate", DOMAIN, "SERIAL002") is None
    assert entity_registry.async_get_entity_id("climate", DOMAIN, "SERIAL003") is None
    assert (
        "The cloud returned incomplete local connection data for 2 device(s):"
        " Attic, Bedroom" in caplog.text
    )
    assert mock_config_entry.data[CONF_CREDENTIALS] == {
        "SERIAL001": {
            "password": "dGVzdHBhc3M=",
            "crypto_serial": "0102030405060708090a",
            "mac": MOCK_MAC,
        },
        "SERIAL002": {
            "password": "",
            "crypto_serial": "",
            "mac": "11:22:33:44:55:66",
        },
        "SERIAL003": {
            "password": "dGVzdHBhc3M=",
            "crypto_serial": "0102030405060708090a",
            "mac": "",
        },
    }
    # Incomplete devices are not addressless: an issue for them would open a
    # fix flow with zero fields.
    assert not issue_registry.async_get_issue(
        DOMAIN, f"missing_address_{mock_config_entry.entry_id}"
    )


async def test_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
) -> None:
    """Test unloading a config entry."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_entry_registers_mac_less_devices_separately(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
) -> None:
    """Test MAC-less devices get their own registry entries, sans connection.

    Connections are globally indexed, so registering an empty MAC would merge
    every MAC-less device into the first one's registry entry.
    """
    mock_account, _ = mock_setup_integration
    mock_account.discover_devices.return_value = {
        "SERIAL002": DeviceInfo(
            serial="SERIAL002",
            label="Bedroom",
            address="",
            mac="",
            unit_type="ductless",
            password="dGVzdHBhc3M=",
            crypto_serial="0102030405060708090a",
        ),
        "SERIAL003": DeviceInfo(
            serial="SERIAL003",
            label="Attic",
            address="",
            mac="",
            unit_type="ductless",
            password="dGVzdHBhc3M=",
            crypto_serial="0102030405060708090a",
        ),
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    bedroom = device_registry.async_get_device_by_identifier(
        (DOMAIN, "SERIAL002"), entry.entry_id
    )
    attic = device_registry.async_get_device_by_identifier(
        (DOMAIN, "SERIAL003"), entry.entry_id
    )
    assert bedroom is not None
    assert attic is not None
    assert bedroom.id != attic.id
    assert not bedroom.connections
    assert not attic.connections


async def test_failed_unload_keeps_missing_address_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test a failed platform unload keeps the actionable repair issue.

    A failed unload leaves the entry active with its addressless devices, so
    the issue is the only UI path to fix them.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"missing_address_{entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=False,
    ):
        assert not await hass.config_entries.async_unload(entry.entry_id)

    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_setup_retry_raises_issue_from_cached_credentials(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test a cloud-down setup still offers the fix flow from stored data.

    The issue is not persistent, so a restart that cannot reach the cloud must
    reconcile it from the entry data alone.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: MOCK_USERNAME,
            CONF_PASSWORD: MOCK_PASSWORD,
            CONF_CREDENTIALS: {
                MOCK_SERIAL: {
                    "password": "dGVzdHBhc3M=",
                    "crypto_serial": "0102030405060708090a",
                    "mac": MOCK_MAC,
                }
            },
        },
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)
    mock_cloud_account.login.side_effect = DeviceConnectionError("cloud down")

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, f"missing_address_{entry.entry_id}")


async def test_setup_retry_clears_stale_issue_when_all_addressed(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test a cloud-down setup clears an issue whose devices got addresses."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: MOCK_USERNAME,
            CONF_PASSWORD: MOCK_PASSWORD,
            CONF_ADDRESSES: {dr.format_mac(MOCK_MAC): MOCK_ADDRESS},
            CONF_CREDENTIALS: {
                MOCK_SERIAL: {
                    "password": "dGVzdHBhc3M=",
                    "crypto_serial": "0102030405060708090a",
                    "mac": MOCK_MAC,
                },
                # A MAC-only record cannot be probed, so it must not count
                # as addressless.
                "SERIAL002": {
                    "password": "",
                    "crypto_serial": "",
                    "mac": "11:22:33:44:55:66",
                },
            },
        },
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)
    issue_id = f"missing_address_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="missing_address",
        data={"entry_id": entry.entry_id},
    )
    mock_cloud_account.login.side_effect = DeviceConnectionError("cloud down")

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_remove_never_loaded_entry_clears_missing_address_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
    mock_device_info: DeviceInfo,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test removing an entry stuck in setup retry clears the repair issue.

    Removal never calls async_unload_entry for an entry that failed setup; core
    deletes the issue because it is linked to the entry.
    """
    mock_account, mock_device = mock_setup_integration
    mock_account.discover_devices.return_value = {
        MOCK_SERIAL: mock_device_info,
        "SERIAL002": DeviceInfo(
            serial="SERIAL002",
            label="Bedroom",
            address="",
            mac="11:22:33:44:55:66",
            unit_type="ductless",
            password="dGVzdHBhc3M=",
            crypto_serial="0102030405060708090a",
        ),
    }
    mock_device.update_status.side_effect = DeviceConnectionError("boom")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"missing_address_{mock_config_entry.entry_id}"
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_reload_keeps_ignored_missing_address_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test reloading keeps the missing-address repair issue and its ignore."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"missing_address_{entry.entry_id}"
    issue_registry.async_ignore(DOMAIN, issue_id, True)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.dismissed_version is not None


async def test_first_setup_reuses_config_flow_discovery(
    hass: HomeAssistant,
    mock_setup_integration: tuple[AsyncMock, MagicMock],
    mock_device_info: DeviceInfo,
) -> None:
    """Test the first setup reuses the flow's discovery instead of fetching again.

    The request that finishes the config flow waits for the entry's first
    setup. A device still missing its password would make a fresh discovery
    retry the minute-long Socket.IO fetch inside that request, so the first
    setup must use the devices the flow already discovered.
    """
    mock_account, _ = mock_setup_integration
    mock_account.discover_devices.return_value = {
        MOCK_SERIAL: mock_device_info,
        "SERIAL002": DeviceInfo(
            serial="SERIAL002",
            label="Bedroom",
            address="",
            mac="11:22:33:44:55:66",
            unit_type="ductless",
            password="",
            crypto_serial="",
        ),
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: MOCK_USERNAME, CONF_PASSWORD: MOCK_PASSWORD},
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["description_placeholders"] == {"devices": "Bedroom"}
    assert result["result"].state is ConfigEntryState.LOADED
    # Only the flow reached the cloud; setup reused its discovery.
    assert mock_account.login.call_count == 1
    assert mock_account.discover_devices.call_count == 1
    assert not hass.data[DISCOVERED_DEVICES]

    # Later setups discover afresh.
    assert await hass.config_entries.async_reload(result["result"].entry_id)
    await hass.async_block_till_done()
    assert mock_account.discover_devices.call_count == 2


REMOTE_SERIAL = "REMOTE001"
REMOTE_MAC = "11:22:33:44:55:66"


@pytest.fixture
def mock_remote_device(
    mock_cloud_account: AsyncMock, mock_device_info: DeviceInfo
) -> DeviceInfo:
    """Discover a second unit at another site, which DHCP never sees."""
    remote = replace(
        mock_device_info, serial=REMOTE_SERIAL, label="Cabin", mac=REMOTE_MAC
    )
    mock_cloud_account.discover_devices.return_value[REMOTE_SERIAL] = remote
    return remote


def _register_device(
    device_registry: dr.DeviceRegistry,
    entry: MockConfigEntry,
    serial: str,
    disabled_by: dr.DeviceEntryDisabler | None,
) -> dr.DeviceEntry:
    """Register a device for the entry, as an earlier setup would have."""
    return device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, serial)},
        disabled_by=disabled_by,
    )


@pytest.mark.usefixtures("mock_setup_integration", "mock_remote_device")
async def test_setup_entry_skips_disabled_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a disabled addressless device is neither set up nor reported.

    An account can hold units at several sites; units at another site never
    get a LAN address here, so disabling them must clear the repair issue.
    """
    mock_config_entry.add_to_hass(hass)
    _register_device(
        device_registry, mock_config_entry, REMOTE_SERIAL, dr.DeviceEntryDisabler.USER
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.keys() == {MOCK_SERIAL}
    assert not issue_registry.async_get_issue(
        DOMAIN, f"missing_address_{mock_config_entry.entry_id}"
    )
    remote = device_registry.async_get_device_by_identifier(
        (DOMAIN, REMOTE_SERIAL), mock_config_entry.entry_id
    )
    assert remote
    assert remote.disabled_by is dr.DeviceEntryDisabler.USER
    # Credentials stay cached so re-enabling the device needs no extra fetch.
    assert REMOTE_SERIAL in mock_config_entry.data[CONF_CREDENTIALS]


@pytest.mark.usefixtures("mock_setup_integration", "mock_remote_device")
async def test_toggling_addressless_device_reloads(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test disabling and re-enabling an entity-less device reloads the entry.

    The entity registry's disabled handler only reloads for devices that have
    entities; an addressless device has none.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"missing_address_{mock_config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert mock_cloud_account.discover_devices.call_count == 1

    remote = device_registry.async_get_device_by_identifier(
        (DOMAIN, REMOTE_SERIAL), mock_config_entry.entry_id
    )
    assert remote
    device_registry.async_update_device(
        remote.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_cloud_account.discover_devices.call_count == 2
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)

    device_registry.async_update_device(remote.id, disabled_by=None)
    await hass.async_block_till_done()

    assert mock_cloud_account.discover_devices.call_count == 3
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.usefixtures("mock_setup_integration")
async def test_disabling_device_with_entities_does_not_reload(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_cloud_account: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the entity registry, not this listener, handles devices with entities."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERIAL), mock_config_entry.entry_id
    )
    assert device
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert mock_cloud_account.discover_devices.call_count == 1


@pytest.mark.usefixtures("mock_setup_integration", "mock_remote_device")
async def test_disabling_entry_does_not_reload_via_devices(
    hass: HomeAssistant,
    mock_cloud_account: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test disabling the config entry, which disables its devices, stays unloaded."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_set_disabled_by(
        mock_config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert mock_cloud_account.discover_devices.call_count == 1


async def test_setup_retry_ignores_disabled_devices_for_issue(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    mock_cloud_account: AsyncMock,
) -> None:
    """Test a cloud-down setup does not report a disabled device as addressless."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: MOCK_USERNAME,
            CONF_PASSWORD: MOCK_PASSWORD,
            CONF_ADDRESSES: {dr.format_mac(MOCK_MAC): MOCK_ADDRESS},
            CONF_CREDENTIALS: {
                MOCK_SERIAL: {
                    "password": "dGVzdHBhc3M=",
                    "crypto_serial": "0102030405060708090a",
                    "mac": MOCK_MAC,
                },
                REMOTE_SERIAL: {
                    "password": "dGVzdHBhc3M=",
                    "crypto_serial": "0102030405060708090a",
                    "mac": REMOTE_MAC,
                },
            },
        },
        unique_id="user-12345",
    )
    entry.add_to_hass(hass)
    _register_device(device_registry, entry, REMOTE_SERIAL, dr.DeviceEntryDisabler.USER)
    mock_cloud_account.login.side_effect = DeviceConnectionError("cloud down")

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not issue_registry.async_get_issue(
        DOMAIN, f"missing_address_{entry.entry_id}"
    )
