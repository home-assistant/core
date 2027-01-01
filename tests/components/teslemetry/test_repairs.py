"""Test the Teslemetry repairs."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from copy import deepcopy
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from aiohttp import ClientError
from aiohttp.test_utils import TestClient
from bleak.exc import BleakError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from tesla_fleet_api.exceptions import (
    BadGateway,
    BluetoothCommandFailed,
    BluetoothTimeout,
    BluetoothTransportError,
    InvalidResponse,
    NotOnWhitelistFault,
    PrivateKeyError,
    SessionInfoAuthenticationFault,
    TeslaFleetError,
    TeslaFleetMessageFaultBusy,
    TeslaFleetMessageFaultInternal,
    TeslaFleetMessageFaultKeychainIsFull,
    TeslaFleetMessageFaultTimeout,
    TeslaFleetMessageFaultUnknownKeyId,
)
from tesla_fleet_api.tesla.bluetooth import TeslaBluetooth
from tesla_fleet_api.tesla.powerwall import (
    PowerwallAuthenticationError,
    PowerwallConnectionError,
    PowerwallError,
)

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.network import Adapter
from homeassistant.components.repairs import ConfirmRepairFlow, FlowType, RepairsFlow
from homeassistant.components.teslemetry.const import (
    CONF_LEGACY_GATEWAY,
    CONF_SITE_ID,
    CONF_VIN,
    DOMAIN,
    ISSUE_ENERGY_SITE_NOT_LOADED,
    ISSUE_TYPE_BLE_KEY_REJECTED,
    RSA_PARENT_KEY,
    SUBENTRY_TYPE_ENERGY_SITE,
    SUBENTRY_TYPE_VEHICLE,
)
from homeassistant.components.teslemetry.coordinator import (
    ENERGY_LIVE_INTERVAL,
    ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD,
    METADATA_INTERVAL,
    VEHICLE_INTERVAL,
)
from homeassistant.components.teslemetry.repairs import async_create_fix_flow
from homeassistant.components.teslemetry.services import TeslemetryService
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_HOST,
    CONF_PASSWORD,
    CommonServiceArgument,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component

from . import mock_config_entry, setup_platform
from .const import COMMAND_OK, GATEWAY_DIN, METADATA, PRODUCTS

VEHICLE_VIN = "LRW3F7EK4NC700000"
ADDRESS = "AA:BB:CC:DD:EE:FF"
OTHER_VIN = "LRW3F7EK4NC799999"
OTHER_ADDRESS = "11:22:33:44:55:66"
FLASH_LIGHTS_ENTITY_ID = "button.test_flash_lights"
UNNAMED_FLASH_LIGHTS_ENTITY_ID = "button.flash_lights"
SITE_ID = 123456
HOST = "192.168.91.1"
NEW_HOST = "192.168.91.2"
PASSWORD = "abcde"
MANUAL_HOST = "192.168.91.3"
ENTRY_ID = "01JTESLEMETRYENTRY00000000"
GATEWAY_ISSUE_ID = f"gateway_not_found_{ENTRY_ID}_{SITE_ID}"
BLE_KEY_ISSUE_ID = f"{ISSUE_TYPE_BLE_KEY_REJECTED}_{ENTRY_ID}_{VEHICLE_VIN}"
FIND_GATEWAY_ADDRESS = (
    "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.find_gateway_address"
)


def _vehicle_issue_id(entry: MockConfigEntry) -> str:
    """Return the id of the key repair issue of the vehicle."""
    return f"key_{entry.entry_id}_{VEHICLE_VIN}"


def _metadata_with_issue(issue: str | None) -> dict[str, Any]:
    """Return a copy of the metadata with the vehicle issue set."""
    metadata = deepcopy(METADATA)
    metadata["vehicles"][VEHICLE_VIN]["issue"] = issue
    return metadata


def _metadata_with_polling(polling: bool | None, issue: str | None) -> dict[str, Any]:
    """Return a copy of the metadata with the vehicle polling and issue set."""
    metadata = _metadata_with_issue(issue)
    metadata["vehicles"][VEHICLE_VIN]["polling"] = polling
    return metadata


def _metadata_without_vehicle() -> dict[str, Any]:
    """Return a copy of the metadata without the vehicle."""
    metadata = deepcopy(METADATA)
    del metadata["vehicles"][VEHICLE_VIN]
    return metadata


def _metadata_with_vehicle_access(access: bool) -> dict[str, Any]:
    """Return a copy of the metadata with the vehicle access set."""
    metadata = _metadata_with_issue("key")
    metadata["vehicles"][VEHICLE_VIN]["access"] = access
    return metadata


@pytest.mark.parametrize("issue_type", ["key", "streaming_toggle"])
async def test_repair_issue_created(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    issue_type: str,
) -> None:
    """Test a repair issue is created for an unresolved vehicle metadata issue."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue(issue_type),
    ):
        entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    issue = issue_registry.async_get_issue(
        DOMAIN, f"{issue_type}_{entry.entry_id}_{VEHICLE_VIN}"
    )
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_key == issue_type
    assert issue.data == {
        "entry_id": entry.entry_id,
        "vin": VEHICLE_VIN,
        "issue_type": issue_type,
        "vehicle": "Home Assistant",
    }


@pytest.mark.parametrize("issue", [None, "no_data"])
async def test_no_repair_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    issue: str | None,
) -> None:
    """Test no repair issue is created when there is no actionable issue."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue(issue),
    ):
        entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is None
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"streaming_toggle_{entry.entry_id}_{VEHICLE_VIN}"
        )
        is None
    )


async def test_repair_issue_auto_resolves(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a repair issue is removed once the metadata issue clears."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue("key"),
    ):
        entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is not None

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue(None),
    ):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is None


async def test_unpaired_streaming_vehicle_does_not_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_vehicle_data: AsyncMock,
    mock_stream_get_config: AsyncMock,
) -> None:
    """Test a streaming vehicle without its key gets a repair and is not polled."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_polling(True, "key"),
    ):
        entry = await setup_platform(hass)

        freezer.tick(VEHICLE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is not None
    mock_vehicle_data.assert_not_called()
    mock_stream_get_config.assert_called()


@pytest.mark.parametrize(
    "issue_type",
    [
        pytest.param("key", id="key_paired"),
        pytest.param("streaming_toggle", id="toggle_enabled"),
    ],
)
async def test_vehicle_able_to_stream_reloads_into_streaming(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_vehicle_data: AsyncMock,
    mock_stream_get_config: AsyncMock,
    mock_stream_update_config: AsyncMock,
    issue_type: str,
) -> None:
    """Test fixing a vehicle reloads the entry so its streaming fields register."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_polling(True, issue_type),
    ):
        entry = await setup_platform(hass)
    assert issue_registry.async_get_issue(
        DOMAIN, f"{issue_type}_{entry.entry_id}_{VEHICLE_VIN}"
    )
    mock_stream_get_config.reset_mock()
    mock_stream_update_config.reset_mock()

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_polling(False, None),
    ):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        # A polling vehicle's last scheduled poll can land on the same tick.
        mock_vehicle_data.reset_mock()
        freezer.tick(VEHICLE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{issue_type}_{entry.entry_id}_{VEHICLE_VIN}"
        )
        is None
    )
    mock_vehicle_data.assert_not_called()
    mock_stream_get_config.assert_called()
    mock_stream_update_config.assert_called()


@pytest.mark.parametrize(
    ("issue", "polling_after", "issue_registered"),
    [
        pytest.param(None, True, False, id="legacy"),
        pytest.param(None, None, False, id="legacy_fleet_status_unknown"),
        pytest.param("streaming_toggle", True, True, id="streaming_toggle_off"),
    ],
)
async def test_polling_vehicle_stays_polling(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_vehicle_data: AsyncMock,
    mock_stream_get_config: AsyncMock,
    issue: str | None,
    polling_after: bool | None,
    issue_registered: bool,
) -> None:
    """Test a vehicle without a key issue polls and is not reloaded."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_polling(True, issue),
    ):
        entry = await setup_platform(hass)

    assert entry.state is ConfigEntryState.LOADED
    mock_vehicle_data.assert_called()
    mock_stream_get_config.assert_not_called()
    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is None
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"streaming_toggle_{entry.entry_id}_{VEHICLE_VIN}"
        )
        is not None
    ) is issue_registered

    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=_metadata_with_polling(polling_after, issue),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_reload.assert_not_called()


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param(_metadata_without_vehicle(), id="removed"),
        pytest.param(
            _metadata_with_vehicle_access(False),
            id="access_revoked",
        ),
    ],
)
async def test_repair_issue_removed_when_vehicle_no_longer_available(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    metadata: dict[str, Any],
) -> None:
    """Test a repair issue is removed once the vehicle is no longer available."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue("key"),
    ):
        entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is not None

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=metadata,
    ):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry)) is None


async def test_ignored_repair_issue_kept_while_valid(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an ignored repair issue survives metadata polls and reloads."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue("key"),
    ):
        entry = await setup_platform(hass, [])
        issue_id = _vehicle_issue_id(entry)
        ir.async_ignore_issue(hass, DOMAIN, issue_id, True)
        issue = issue_registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        dismissed_version = issue.dismissed_version
        assert dismissed_version is not None
        events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)

        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        with patch("homeassistant.components.teslemetry.PLATFORMS", []):
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.active
    assert issue.dismissed_version == dismissed_version
    assert not [event for event in events if event.data["action"] == "remove"]


async def test_stale_repair_issues_deleted_on_setup(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test repair issues of vehicles gone from the account are deleted on setup.

    Repair issues owned by another config entry, or created before issues were
    linked to their config entry, are left alone. Linked repair issues keyed by
    vehicle only, from before issues were keyed by config entry, are deleted.
    """
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain=DOMAIN)
    other_entry.add_to_hass(hass)
    for issue_id, config_entry_id in (
        ("key_GONE", entry.entry_id),
        ("key_OTHER_ACCOUNT", other_entry.entry_id),
        ("key_GONE_UNLINKED", None),
        (f"key_{VEHICLE_VIN}", entry.entry_id),
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            config_entry_id=config_entry_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="key",
            translation_placeholders={"vehicle": "Vehicle"},
            data={"entry_id": config_entry_id or entry.entry_id},
        )

    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=_metadata_with_issue("key"),
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, "key_GONE") is None
    assert issue_registry.async_get_issue(DOMAIN, "key_OTHER_ACCOUNT")
    assert issue_registry.async_get_issue(DOMAIN, "key_GONE_UNLINKED")
    assert issue_registry.async_get_issue(DOMAIN, f"key_{VEHICLE_VIN}") is None
    issue = issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry))
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id


async def test_repair_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the fix flow re-checks metadata and resolves once fixed."""
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue("key"),
    ):
        entry = await setup_platform(hass)
    assert entry.state is ConfigEntryState.LOADED

    issue_id = _vehicle_issue_id(entry)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    flow_id = result["flow_id"]
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"

    # Submitting while the key is still unpaired keeps the form open
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue("key"),
    ):
        result = await process_repair_fix_flow(client, flow_id, json={})
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["errors"] == {"base": "not_resolved"}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Once the key is paired, re-checking resolves the issue
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue(None),
    ):
        result = await process_repair_fix_flow(client, flow_id, json={})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_repair_issues_per_entry_for_shared_vehicle(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Two accounts sharing a vehicle keep separate repair issues."""
    base = mock_config_entry()
    other_entry = MockConfigEntry(
        domain=base.domain,
        version=base.version,
        minor_version=base.minor_version,
        unique_id="other-account",
        data=dict(base.data),
    )
    other_entry.add_to_hass(hass)
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_issue("key"),
    ):
        # Setting up the domain sets up both entries
        entry = await setup_platform(hass, [])
    assert entry.state is ConfigEntryState.LOADED
    assert other_entry.state is ConfigEntryState.LOADED
    ir.async_ignore_issue(hass, DOMAIN, _vehicle_issue_id(entry), True)

    for config_entry in (entry, other_entry):
        issue = issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(config_entry))
        assert issue is not None
        assert issue.config_entry_id == config_entry.entry_id
        assert issue.data is not None
        assert issue.data["entry_id"] == config_entry.entry_id

    await hass.config_entries.async_remove(other_entry.entry_id)

    assert (
        issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(other_entry)) is None
    )
    issue = issue_registry.async_get_issue(DOMAIN, _vehicle_issue_id(entry))
    assert issue is not None
    assert issue.dismissed_version is not None


@pytest.mark.parametrize(
    "data",
    [
        None,
        {"entry_id": "missing"},
        {"entry_id": 123, "vin": VEHICLE_VIN, "issue_type": "key", "vehicle": "Car"},
        {"issue_type": ISSUE_TYPE_BLE_KEY_REJECTED},
        {
            "issue_type": ISSUE_TYPE_BLE_KEY_REJECTED,
            "entry_id": "entry",
            "subentry_id": 123,
        },
    ],
)
async def test_repair_invalid_data_returns_confirm_flow(
    hass: HomeAssistant,
    data: dict[str, Any] | None,
) -> None:
    """Test invalid repair flow data falls back to a confirm flow."""
    flow = await async_create_fix_flow(hass, "key_VIN", data)
    assert isinstance(flow, ConfirmRepairFlow)


def _entry_with_ble_vehicles(
    entry_id: str = ENTRY_ID, unique_id: str | None = None
) -> MockConfigEntry:
    """Return an entry with Bluetooth subentries for another vehicle and the account vehicle."""
    entry = mock_config_entry()
    return MockConfigEntry(
        domain=entry.domain,
        version=entry.version,
        minor_version=entry.minor_version,
        entry_id=entry_id,
        unique_id=unique_id or entry.unique_id,
        data=dict(entry.data),
        subentries_data=[
            # Listed first so the repair cannot find the right vehicle by position.
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_VEHICLE,
                unique_id=OTHER_VIN,
                title="Other",
                data={CONF_VIN: OTHER_VIN, CONF_ADDRESS: OTHER_ADDRESS},
            ),
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_VEHICLE,
                unique_id=VEHICLE_VIN,
                title="Test",
                data={CONF_VIN: VEHICLE_VIN, CONF_ADDRESS: ADDRESS},
            ),
        ],
    )


def _vehicle_subentry(entry: MockConfigEntry) -> ConfigSubentry:
    """Return the account vehicle's Bluetooth subentry."""
    return next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.unique_id == VEHICLE_VIN
    )


async def _setup_ble_vehicles(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, AsyncMock]:
    """Set up the entry's Bluetooth vehicles, returning each vehicle's Bluetooth backend."""
    assert await async_setup_component(hass, "repairs", {})
    entry.add_to_hass(hass)
    bluetooth_vehicles: dict[str, AsyncMock] = {}

    def _create_bluetooth(vin: str, **kwargs: object) -> AsyncMock:
        bluetooth_vehicle = bluetooth_vehicles[vin] = AsyncMock()
        bluetooth_vehicle.set_device = MagicMock()
        bluetooth_vehicle.listen_vehicle_lock_state = MagicMock()
        bluetooth_vehicle.listen_charge_port = MagicMock()
        bluetooth_vehicle.listen_closure_statuses = MagicMock()
        bluetooth_vehicle.listen_gear = MagicMock()
        bluetooth_vehicle.listen_tonneau = MagicMock()
        bluetooth_vehicle.listen_tonneau_percent_open = MagicMock()
        return bluetooth_vehicle

    # TeslaBluetooth is mocked so no vehicle key file is written.
    with (
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.BUTTON]),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.side_effect = (
            _create_bluetooth
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return bluetooth_vehicles


async def _press_flash_lights(
    hass: HomeAssistant,
    ble_device: MagicMock | None,
    entity_id: str = FLASH_LIGHTS_ENTITY_ID,
) -> None:
    """Send a vehicle command with the vehicle's Bluetooth lookup returning ble_device."""
    with patch(
        "homeassistant.components.teslemetry.async_ble_device_from_address",
        return_value=ble_device,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def _raise_ble_key_issue(
    hass: HomeAssistant,
) -> tuple[MockConfigEntry, dict[str, AsyncMock]]:
    """Set up Bluetooth vehicles and have the account vehicle reject the key."""
    entry = _entry_with_ble_vehicles()
    bluetooth_vehicles = await _setup_ble_vehicles(hass, entry)
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.side_effect = NotOnWhitelistFault()

    await _press_flash_lights(hass, MagicMock())

    assert ir.async_get(hass).async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None
    return entry, bluetooth_vehicles


async def _submit_ble_key_fix_flow(
    client: TestClient, flow_id: str, ble_device: MagicMock | None
) -> dict[str, Any]:
    """Submit the confirm step with the vehicle's Bluetooth lookup returning ble_device."""
    with patch(
        "homeassistant.components.teslemetry.async_ble_device_from_address",
        return_value=ble_device,
    ):
        return await process_repair_fix_flow(client, flow_id, json={})


async def _hang() -> None:
    """Never return, like a Bluetooth call to a vehicle that stops responding."""
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    ("key_error", "display_name", "entity_id", "vehicle"),
    [
        pytest.param(
            NotOnWhitelistFault(),
            "Test",
            FLASH_LIGHTS_ENTITY_ID,
            "Test",
            id="not_on_whitelist",
        ),
        pytest.param(
            TeslaFleetMessageFaultUnknownKeyId(),
            "Test",
            FLASH_LIGHTS_ENTITY_ID,
            "Test",
            id="unknown_key_id",
        ),
        pytest.param(
            NotOnWhitelistFault(),
            None,
            UNNAMED_FLASH_LIGHTS_ENTITY_ID,
            VEHICLE_VIN,
            id="unnamed_vehicle",
        ),
    ],
)
async def test_ble_key_rejected_raises_repair(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_products: MagicMock,
    key_error: TeslaFleetError,
    display_name: str | None,
    entity_id: str,
    vehicle: str,
) -> None:
    """A key rejection over Bluetooth raises a repair and the command still reaches the cloud."""
    products = deepcopy(PRODUCTS)
    products["response"][0]["display_name"] = display_name
    mock_products.return_value = products
    entry = _entry_with_ble_vehicles()
    bluetooth_vehicles = await _setup_ble_vehicles(hass, entry)
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.side_effect = key_error

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.flash_lights", return_value=COMMAND_OK
    ) as cloud:
        await _press_flash_lights(hass, MagicMock(), entity_id)

    cloud.assert_awaited_once()
    # The cloud succeeding in the same call must not clear the repair.
    issue = issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == ISSUE_TYPE_BLE_KEY_REJECTED
    assert issue.translation_placeholders == {"vehicle": vehicle}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.is_fixable
    assert issue.data == {
        "issue_type": ISSUE_TYPE_BLE_KEY_REJECTED,
        "entry_id": entry.entry_id,
        "subentry_id": _vehicle_subentry(entry).subentry_id,
    }


async def test_ble_key_rejected_repair_clears_on_bluetooth_success(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """A later command succeeding over Bluetooth clears the repair."""
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.flash_lights.side_effect = None
    bluetooth_vehicle.flash_lights.return_value = COMMAND_OK

    with patch("tesla_fleet_api.teslemetry.Vehicle.flash_lights") as cloud:
        await _press_flash_lights(hass, MagicMock())

    cloud.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


@pytest.mark.parametrize(
    "ble_error",
    [
        pytest.param(BluetoothTimeout(), id="timeout"),
        pytest.param(BluetoothTransportError(), id="transport"),
        pytest.param(BluetoothCommandFailed(), id="command_failed"),
        pytest.param(BleakError("no route"), id="bleak"),
    ],
)
async def test_ble_non_key_failure_raises_no_repair(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, ble_error: Exception
) -> None:
    """A Bluetooth failure that is not a key rejection fails over without a repair."""
    bluetooth_vehicles = await _setup_ble_vehicles(hass, _entry_with_ble_vehicles())
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.side_effect = ble_error

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.flash_lights", return_value=COMMAND_OK
    ) as cloud:
        await _press_flash_lights(hass, MagicMock())

    cloud.assert_awaited_once()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


@pytest.mark.parametrize(
    ("ble_error", "raised"),
    [
        pytest.param(
            TeslaFleetMessageFaultKeychainIsFull(),
            HomeAssistantError,
            id="keychain_full",
        ),
        pytest.param(TeslaFleetMessageFaultBusy(), HomeAssistantError, id="busy"),
        pytest.param(ValueError("unexpected"), ValueError, id="unexpected"),
    ],
)
async def test_ble_failover_unsafe_failure_skips_cloud(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    ble_error: Exception,
    raised: type[Exception],
) -> None:
    """A Bluetooth failure the library marks unsafe to retry is not sent to the cloud."""
    bluetooth_vehicles = await _setup_ble_vehicles(hass, _entry_with_ble_vehicles())
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.side_effect = ble_error

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.flash_lights", return_value=COMMAND_OK
        ) as cloud,
        pytest.raises(raised),
    ):
        await _press_flash_lights(hass, MagicMock())

    cloud.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


async def test_ble_key_rejected_ignores_cloud_rejection(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """A key rejection from the cloud is not a Bluetooth key rejection."""
    bluetooth_vehicles = await _setup_ble_vehicles(hass, _entry_with_ble_vehicles())

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.flash_lights",
            side_effect=NotOnWhitelistFault(),
        ) as cloud,
        pytest.raises(HomeAssistantError),
    ):
        # Out of Bluetooth range, so only the cloud is asked.
        await _press_flash_lights(hass, None)

    cloud.assert_awaited_once()
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


async def test_ble_key_rejected_repair_clears_on_unload(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Unloading the entry clears the repair along with the router that raised it."""
    entry, _ = await _raise_ble_key_issue(hass)

    with patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_unload(entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


async def test_ble_key_rejected_repair_per_entry_for_shared_vehicle(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Unloading another account sharing the vehicle keeps this account's repair."""
    await _raise_ble_key_issue(hass)
    other_entry = _entry_with_ble_vehicles(
        entry_id="01JTESLEMETRYENTRY99999999", unique_id="other-account"
    )
    await _setup_ble_vehicles(hass, other_entry)

    with patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_unload(other_entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None


@pytest.mark.usefixtures("enable_bluetooth")
async def test_ble_key_fix_flow_hands_off_to_reconfigure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The fix flow opens the rejecting vehicle's reconfigure flow, which clears it."""
    entry, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.side_effect = NotOnWhitelistFault()
    subentry = _vehicle_subentry(entry)
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"vehicle": "Test"}

    result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure"
    assert result["result"]["entry_id"] == entry.entry_id
    flow_type, flow_id = result["next_flow"]
    assert flow_type == FlowType.CONFIG_SUBENTRIES_FLOW
    assert hass.config_entries.subentries.async_get(flow_id) == {
        "flow_id": flow_id,
        "handler": (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
        "context": {"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
        "step_id": "scan",
    }
    # Handing off does not resolve the repair; the key is still rejected.
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None

    info = MagicMock()
    info.name = TeslaBluetooth().get_name(VEHICLE_VIN)
    info.address = ADDRESS
    # The reconfigure flow's own link sees the key rejected, then approved with the key card.
    reconfigure_vehicle = AsyncMock()
    reconfigure_vehicle.handshakeVehicleSecurity.side_effect = [
        NotOnWhitelistFault(),
        None,
    ]
    key_card_tapped = asyncio.Event()
    reconfigure_vehicle.pair.side_effect = key_card_tapped.wait
    parent = MagicMock()
    parent.get_name.return_value = info.name
    parent.vehicles.createBluetooth.return_value = reconfigure_vehicle
    with (
        patch(
            "homeassistant.components.teslemetry.config_flow.async_discovered_service_info",
            return_value=[info],
        ),
        patch(
            "homeassistant.components.teslemetry.config_flow.async_get_ble_parent",
            return_value=parent,
        ),
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.BUTTON]),
    ):
        result = await hass.config_entries.subentries.async_configure(flow_id, {})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "instructions"

        result = await hass.config_entries.subentries.async_configure(flow_id, {})
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["progress_action"] == "pair"
        # Waiting on the key card does not resolve the repair either.
        assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None

        key_card_tapped.set()
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_configure(flow_id)
        # The reconfigure schedules a reload, which unloads the router that raised the repair.
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    parent.vehicles.createBluetooth.assert_called_once_with(
        VEHICLE_VIN, device=info.device
    )
    reconfigure_vehicle.pair.assert_awaited_once()
    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


@pytest.mark.parametrize(
    ("repair_scanners", "ble_device", "handshakes"),
    [
        pytest.param(0, None, 0, id="no_scanner"),
        # The scanner goes away before the reconfigure flow starts.
        pytest.param(1, MagicMock(), 1, id="reconfigure_aborts"),
    ],
)
async def test_ble_key_fix_flow_no_bluetooth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    repair_scanners: int,
    ble_device: MagicMock | None,
    handshakes: int,
) -> None:
    """Without a connectable Bluetooth scanner the fix flow aborts and keeps the repair."""
    # No enable_bluetooth fixture here, so the reconfigure flow finds no scanner.
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.side_effect = NotOnWhitelistFault()
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    with patch(
        "homeassistant.components.teslemetry.repairs.async_scanner_count",
        return_value=repair_scanners,
    ):
        result = await _submit_ble_key_fix_flow(client, result["flow_id"], ble_device)

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "bluetooth_not_available"
    assert "next_flow" not in result
    assert bluetooth_vehicle.handshakeVehicleSecurity.await_count == handshakes
    assert not hass.config_entries.subentries.async_progress()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None


@pytest.mark.usefixtures("enable_bluetooth")
async def test_ble_key_fix_flow_handshake_succeeds(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A key the vehicle accepts again over Bluetooth finishes the repair without re-pairing."""
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.return_value = None
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())

    assert result["type"] == FlowResultType.CREATE_ENTRY
    bluetooth_vehicle.handshakeVehicleSecurity.assert_awaited_once_with()
    bluetooth_vehicle.disconnect.assert_not_awaited()
    assert not hass.config_entries.subentries.async_progress()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None


@pytest.mark.usefixtures("enable_bluetooth")
@pytest.mark.parametrize(
    "key_error",
    [
        pytest.param(NotOnWhitelistFault(), id="not_on_whitelist"),
        pytest.param(TeslaFleetMessageFaultUnknownKeyId(), id="unknown_key_id"),
    ],
)
async def test_ble_key_fix_flow_key_still_rejected(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    key_error: TeslaFleetError,
) -> None:
    """Either key rejection from the Bluetooth handshake hands off to the reconfigure flow."""
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.side_effect = key_error
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure"
    assert result["next_flow"][0] == FlowType.CONFIG_SUBENTRIES_FLOW
    bluetooth_vehicle.handshakeVehicleSecurity.assert_awaited_once_with()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None


@pytest.mark.usefixtures("enable_bluetooth")
@pytest.mark.parametrize(
    "disconnect_side_effect",
    [
        pytest.param(None, id="disconnected"),
        pytest.param(BleakError(), id="bleak_error"),
        pytest.param(BluetoothTransportError(), id="library_error"),
        pytest.param(_hang, id="hung"),
    ],
)
async def test_ble_key_fix_flow_disconnects_before_reconfigure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    disconnect_side_effect: BaseException | Callable[[], Awaitable[None]] | None,
) -> None:
    """A rejected key releases the repair's Bluetooth link before the reconfigure flow opens its own."""
    entry, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.side_effect = NotOnWhitelistFault()
    bluetooth_vehicle.disconnect.side_effect = disconnect_side_effect
    subentry = _vehicle_subentry(entry)
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    # One parent records both calls, so their order can be asserted.
    calls = MagicMock()
    calls.attach_mock(bluetooth_vehicle.disconnect, "disconnect")
    with (
        patch.object(
            hass.config_entries.subentries,
            "async_init",
            wraps=hass.config_entries.subentries.async_init,
        ) as reconfigure,
        # Bound the hung disconnect without waiting out the real timeout.
        patch("homeassistant.components.teslemetry.repairs.BLE_DISCONNECT_TIMEOUT", 0),
    ):
        calls.attach_mock(reconfigure, "reconfigure")
        result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())
    # The entry unload at teardown disconnects again, and must not hang.
    bluetooth_vehicle.disconnect.side_effect = None

    assert calls.mock_calls == [
        call.disconnect(),
        call.reconfigure(
            (entry.entry_id, SUBENTRY_TYPE_VEHICLE),
            context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
        ),
    ]
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure"
    assert result["next_flow"][0] == FlowType.CONFIG_SUBENTRIES_FLOW
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None


@pytest.mark.usefixtures("enable_bluetooth")
async def test_ble_key_fix_flow_checks_the_repaired_vehicle(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_products: MagicMock,
    mock_metadata: MagicMock,
) -> None:
    """Another vehicle accepting its key cannot clear this vehicle's repair."""
    products = deepcopy(PRODUCTS)
    other_product = deepcopy(products["response"][0])
    other_product["vin"] = OTHER_VIN
    other_product["display_name"] = "Other"
    # Listed first so the repair cannot find the right router by position.
    products["response"].insert(0, other_product)
    mock_products.return_value = products
    metadata = deepcopy(METADATA)
    metadata["vehicles"][OTHER_VIN] = metadata["vehicles"][VEHICLE_VIN]
    mock_metadata.return_value = metadata
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.side_effect = NotOnWhitelistFault()
    other_bluetooth_vehicle = bluetooth_vehicles[OTHER_VIN]
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure"
    bluetooth_vehicle.handshakeVehicleSecurity.assert_awaited_once_with()
    other_bluetooth_vehicle.handshakeVehicleSecurity.assert_not_awaited()
    other_bluetooth_vehicle.disconnect.assert_not_awaited()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None


@pytest.mark.usefixtures("enable_bluetooth")
@pytest.mark.parametrize(
    ("ble_device", "handshake_side_effect", "error", "handshakes"),
    [
        pytest.param(None, None, "cannot_connect", 0, id="out_of_range"),
        pytest.param(
            MagicMock(), BluetoothTransportError(), "cannot_connect", 1, id="transport"
        ),
        pytest.param(
            MagicMock(), BluetoothTimeout(), "cannot_connect", 1, id="bluetooth_timeout"
        ),
        pytest.param(MagicMock(), _hang, "cannot_connect", 1, id="hung"),
        pytest.param(
            MagicMock(), TeslaFleetMessageFaultBusy(), "cannot_connect", 1, id="busy"
        ),
        pytest.param(
            MagicMock(),
            TeslaFleetMessageFaultTimeout(),
            "cannot_connect",
            1,
            id="subsystem_timeout",
        ),
        pytest.param(
            MagicMock(),
            TeslaFleetMessageFaultInternal(),
            "cannot_connect",
            1,
            id="booting",
        ),
        pytest.param(
            MagicMock(),
            TeslaFleetMessageFaultKeychainIsFull(),
            "unknown",
            1,
            id="other_fault",
        ),
        pytest.param(
            MagicMock(),
            SessionInfoAuthenticationFault(),
            "unknown",
            1,
            id="session_info_unauthenticated",
        ),
    ],
)
async def test_ble_key_fix_flow_keeps_repair_open(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    ble_device: MagicMock | None,
    handshake_side_effect: BaseException | Callable[[], Awaitable[None]] | None,
    error: str,
    handshakes: int,
) -> None:
    """A handshake that cannot prove the key either way re-shows the form without re-pairing."""
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    bluetooth_vehicle.handshakeVehicleSecurity.side_effect = handshake_side_effect
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    # Bound the hung handshake without waiting out the real timeout.
    with patch("homeassistant.components.teslemetry.repairs.BLE_HANDSHAKE_TIMEOUT", 0):
        result = await _submit_ble_key_fix_flow(client, result["flow_id"], ble_device)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"] == {"vehicle": "Test"}
    assert bluetooth_vehicle.handshakeVehicleSecurity.await_count == handshakes
    bluetooth_vehicle.disconnect.assert_not_awaited()
    assert not hass.config_entries.subentries.async_progress()
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is not None


@pytest.mark.usefixtures("enable_bluetooth")
async def test_ble_key_fix_flow_aborts_when_issue_clears_mid_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A Bluetooth success that clears the issue while the form is open aborts the flow."""
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    bluetooth_vehicles[VEHICLE_VIN].flash_lights.side_effect = None
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.return_value = COMMAND_OK
    await _press_flash_lights(hass, MagicMock())
    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None

    result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "issue_resolved"
    bluetooth_vehicles[VEHICLE_VIN].handshakeVehicleSecurity.assert_not_awaited()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_ble_key_fix_flow_aborts_when_issue_clears_while_starting(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A Bluetooth success that clears the issue while the flow starts aborts the flow."""
    _, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.side_effect = None
    bluetooth_vehicles[VEHICLE_VIN].flash_lights.return_value = COMMAND_OK

    async def _clear_issue_then_create_fix_flow(
        hass: HomeAssistant,
        issue_id: str,
        data: dict[str, str | int | float | None] | None,
    ) -> RepairsFlow:
        # The repairs manager has looked up the issue, the first step has not run yet
        await _press_flash_lights(hass, MagicMock())
        return await async_create_fix_flow(hass, issue_id, data)

    client = await hass_client()
    with patch(
        "homeassistant.components.teslemetry.repairs.async_create_fix_flow",
        _clear_issue_then_create_fix_flow,
    ):
        result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)

    assert issue_registry.async_get_issue(DOMAIN, BLE_KEY_ISSUE_ID) is None
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "issue_resolved"
    bluetooth_vehicles[VEHICLE_VIN].handshakeVehicleSecurity.assert_not_awaited()


async def _unload_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Unload the entry."""
    assert await hass.config_entries.async_unload(entry.entry_id)


async def _remove_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Remove the entry."""
    await hass.config_entries.async_remove(entry.entry_id)


async def _remove_subentry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Remove the vehicle's Bluetooth subentry, which reloads the entry onto the cloud."""
    hass.config_entries.async_remove_subentry(
        entry, _vehicle_subentry(entry).subentry_id
    )
    await hass.async_block_till_done()


async def _reload_without_vehicle(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Reload the entry after the vehicle has left the account."""
    products = deepcopy(PRODUCTS)
    products["response"] = [
        product for product in products["response"] if product.get("vin") != VEHICLE_VIN
    ]
    with patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products):
        assert await hass.config_entries.async_reload(entry.entry_id)


@pytest.mark.usefixtures("enable_bluetooth")
@pytest.mark.parametrize(
    "lose_bluetooth_router",
    [
        pytest.param(_unload_entry, id="entry_unloaded"),
        pytest.param(_remove_entry, id="entry_removed"),
        pytest.param(_remove_subentry, id="subentry_removed"),
        pytest.param(_reload_without_vehicle, id="vehicle_left_account"),
    ],
)
async def test_ble_key_fix_flow_bluetooth_not_loaded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    lose_bluetooth_router: Callable[[HomeAssistant, MockConfigEntry], Awaitable[None]],
) -> None:
    """A vehicle that loses its Bluetooth router while the fix flow is open aborts instead of guessing."""
    entry, bluetooth_vehicles = await _raise_ble_key_issue(hass)
    bluetooth_vehicle = bluetooth_vehicles[VEHICLE_VIN]
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, BLE_KEY_ISSUE_ID)
    with patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.BUTTON]):
        await lose_bluetooth_router(hass, entry)
    # Losing the router clears the issue, so raise it again to reach the router guard.
    ir.async_create_issue(
        hass,
        DOMAIN,
        BLE_KEY_ISSUE_ID,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="ble_key_rejected",
        translation_placeholders={"vehicle": "Test"},
    )

    result = await _submit_ble_key_fix_flow(client, result["flow_id"], MagicMock())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "bluetooth_not_loaded"
    bluetooth_vehicle.handshakeVehicleSecurity.assert_not_awaited()
    assert not hass.config_entries.subentries.async_progress()


@pytest.fixture
def mock_powerwall_client() -> Generator[MagicMock]:
    """Mock the local Powerwall gateway client, starting unreachable."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.din = None
    client.connect = AsyncMock(
        return_value=GATEWAY_DIN, side_effect=PowerwallConnectionError("unreachable")
    )
    client.get_status = AsyncMock()
    client.get_components = AsyncMock(
        side_effect=PowerwallConnectionError("unreachable")
    )
    with patch(
        "homeassistant.components.teslemetry.helpers.PowerwallClient",
        return_value=client,
    ):
        yield client


def _adapter(address: str, network_prefix: int = 24) -> Adapter:
    """Return an enabled network adapter with one IPv4 address."""
    return Adapter(
        name="eth0",
        index=0,
        enabled=True,
        auto=True,
        default=True,
        ipv4=[{"address": address, "network_prefix": network_prefix}],
        ipv6=[],
    )


async def _fail_local_polls(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Advance through enough failed local live polls to raise gateway_not_found."""
    for poll in range(ENERGY_LIVE_LOCAL_FAILURE_THRESHOLD):
        for _ in range(2**poll):
            freezer.tick(ENERGY_LIVE_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()


async def _setup_entry_with_lost_gateway(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    subentry_data: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up an entry whose paired gateway could not be found."""
    assert await async_setup_component(hass, "repairs", {})
    hass.data[RSA_PARENT_KEY] = b"test-key-pem"
    base = mock_config_entry()
    entry = MockConfigEntry(
        domain=base.domain,
        entry_id=ENTRY_ID,
        version=base.version,
        minor_version=base.minor_version,
        unique_id=base.unique_id,
        data=dict(base.data),
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
                unique_id=str(SITE_ID),
                title="Energy Site",
                data={
                    CONF_SITE_ID: SITE_ID,
                    CONF_HOST: HOST,
                    CONF_PASSWORD: PASSWORD,
                    **(subentry_data or {}),
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    with (
        patch(FIND_GATEWAY_ADDRESS, new=AsyncMock(return_value=None)),
        patch(
            "tesla_fleet_api.tesla.powerwall.energysite.PowerwallEnergySite.live_status",
            side_effect=PowerwallConnectionError("unreachable"),
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _fail_local_polls(hass, freezer)
    return entry


def _host_default(result: dict[str, Any]) -> str | None:
    """Return the host field default from a serialized host form, or None if blank."""
    return next(
        field.get("default")
        for field in result["data_schema"]
        if field["name"] == CONF_HOST
    )


async def test_gateway_repair_fixed_through_cloud(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_client: MagicMock,
) -> None:
    """The fix flow persists the address the cloud reports once it verifies."""
    entry = await _setup_entry_with_lost_gateway(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None
    client = await hass_client()

    mock_powerwall_client.connect.side_effect = None
    with (
        patch(FIND_GATEWAY_ADDRESS, new=AsyncMock(return_value=NEW_HOST)),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data == {
        CONF_SITE_ID: SITE_ID,
        CONF_HOST: NEW_HOST,
        CONF_PASSWORD: PASSWORD,
    }
    mock_reload.assert_called_once_with(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_gateway_repair_verifies_gateway_1_with_full_password(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The fix flow verifies a Gateway 1 with its full password."""
    gateway = MagicMock()
    gateway.__aenter__ = AsyncMock(return_value=gateway)
    gateway.__aexit__ = AsyncMock(return_value=False)
    gateway.din = None
    gateway.connect = AsyncMock(
        return_value=GATEWAY_DIN, side_effect=PowerwallConnectionError("unreachable")
    )
    gateway.get_status = AsyncMock()
    gateway.get_components = AsyncMock(
        side_effect=PowerwallConnectionError("unreachable")
    )
    with patch(
        "homeassistant.components.teslemetry.helpers.PowerwallClient"
    ) as mock_client:
        mock_client.legacy_gateway.return_value = gateway
        entry = await _setup_entry_with_lost_gateway(
            hass,
            freezer,
            {CONF_PASSWORD: "long-wifi-password", CONF_LEGACY_GATEWAY: True},
        )
        assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is not None
        client = await hass_client()

        gateway.connect.side_effect = None
        with (
            patch(FIND_GATEWAY_ADDRESS, new=AsyncMock(return_value=NEW_HOST)),
            patch.object(hass.config_entries, "async_schedule_reload"),
        ):
            result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    mock_client.assert_not_called()
    assert mock_client.legacy_gateway.call_args.kwargs["host"] == NEW_HOST
    assert (
        mock_client.legacy_gateway.call_args.kwargs["gateway_password"]
        == "long-wifi-password"
    )
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data == {
        CONF_SITE_ID: SITE_ID,
        CONF_HOST: NEW_HOST,
        CONF_PASSWORD: "long-wifi-password",
        CONF_LEGACY_GATEWAY: True,
    }


@pytest.mark.parametrize(
    ("lookup_result", "expected_step", "expected_default", "lookup_errors"),
    [
        pytest.param([None], "host_off_network", None, {}, id="no_address"),
        pytest.param(InvalidResponse(), "host", HOST, {}, id="invalid_response"),
        pytest.param(ClientError(), "host", HOST, {}, id="client_error"),
        pytest.param(TimeoutError(), "host", HOST, {}, id="timeout_error"),
        pytest.param(
            [NEW_HOST],
            "host",
            NEW_HOST,
            {"base": "cannot_connect"},
            id="new_address_unreachable",
        ),
    ],
)
@pytest.mark.parametrize(
    ("connect_error", "status_error", "error", "expected_log"),
    [
        pytest.param(
            PowerwallConnectionError("unreachable"),
            None,
            "cannot_connect",
            f"Local Powerwall verify failed at {MANUAL_HOST}: unreachable",
            id="cannot_connect",
        ),
        pytest.param(
            PowerwallAuthenticationError("denied"),
            None,
            "invalid_auth",
            f"Powerwall at {MANUAL_HOST} rejected the password: denied",
            id="invalid_auth",
        ),
        pytest.param(
            None,
            PowerwallAuthenticationError("unapproved"),
            "key_not_approved",
            "Powerwall rejected the signed read: unapproved",
            id="key_not_approved",
        ),
        pytest.param(
            ["1707000-30-L--TG00000000000A"],
            None,
            "wrong_gateway",
            f"Powerwall at {MANUAL_HOST} accepted the password, part number 1707000",
            id="wrong_gateway",
        ),
    ],
)
async def test_gateway_repair_manual_address(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
    mock_powerwall_client: MagicMock,
    lookup_result: list[str | None] | Exception,
    expected_step: str,
    expected_default: str | None,
    lookup_errors: dict[str, str],
    connect_error: Exception | list[str] | None,
    status_error: PowerwallError | None,
    error: str,
    expected_log: str,
) -> None:
    """The fix flow asks for the address when the cloud lookup cannot fix it."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.teslemetry")
    entry = await _setup_entry_with_lost_gateway(hass, freezer)
    client = await hass_client()

    with patch(FIND_GATEWAY_ADDRESS, new=AsyncMock(side_effect=lookup_result)):
        result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == expected_step
    assert result["description_placeholders"] == {"site": "Energy Site"}
    assert _host_default(result) == expected_default
    assert result["errors"] == lookup_errors

    mock_powerwall_client.connect.side_effect = connect_error
    mock_powerwall_client.get_status.side_effect = status_error
    result = await process_repair_fix_flow(
        client, result["flow_id"], json={CONF_HOST: MANUAL_HOST}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == expected_step
    assert result["errors"] == {"base": error}
    assert _host_default(result) == MANUAL_HOST
    assert expected_log in caplog.text

    mock_powerwall_client.connect.side_effect = None
    mock_powerwall_client.get_status.side_effect = None
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await process_repair_fix_flow(
            client, result["flow_id"], json={CONF_HOST: f" {NEW_HOST} "}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == NEW_HOST
    assert subentry.data[CONF_PASSWORD] == PASSWORD
    mock_reload.assert_called_once_with(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_gateway_repair_accepts_replaced_gateway(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    mock_products: AsyncMock,
    mock_powerwall_client: MagicMock,
) -> None:
    """An open repair accepts the gateway Tesla reports after a hardware replacement."""
    entry = await _setup_entry_with_lost_gateway(hass, freezer)
    client = await hass_client()

    new_gateway_din = "1707000-30-L--TG00000000000A"
    products = deepcopy(PRODUCTS)
    products["response"][1]["gateway_id"] = new_gateway_din
    mock_products.return_value = products
    with (
        patch(FIND_GATEWAY_ADDRESS, new=AsyncMock(return_value=None)),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)
    assert result["type"] == FlowResultType.FORM

    mock_powerwall_client.connect.side_effect = None
    mock_powerwall_client.connect.return_value = new_gateway_din
    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await process_repair_fix_flow(
            client, result["flow_id"], json={CONF_HOST: MANUAL_HOST}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == MANUAL_HOST


@pytest.mark.parametrize(
    ("adapter", "expected_step"),
    [
        pytest.param(_adapter("192.168.3.10", 24), "host_internal", id="home_lan"),
        pytest.param(_adapter("192.168.0.10", 16), "host_internal", id="wider_bridge"),
        pytest.param(_adapter("192.168.90.10", 24), "host", id="on_internal_network"),
    ],
)
async def test_gateway_repair_internal_address(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_client: MagicMock,
    adapter: Adapter,
    expected_step: str,
) -> None:
    """When only 192.168.90.x is reported, warn off-network and still offer it last."""
    entry = await _setup_entry_with_lost_gateway(hass, freezer)
    client = await hass_client()
    internal_status = {
        "response": {
            "eth": {"ipv4_config": {"address": "192.168.90.2"}},
            "wifi": {},
        }
    }

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.get_networking_status",
            return_value=internal_status,
        ),
        patch(
            "homeassistant.components.network.async_get_adapters",
            return_value=[adapter],
        ),
    ):
        result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == expected_step
    assert _host_default(result) == "192.168.90.2"
    assert result["errors"] == {"base": "cannot_connect"}

    mock_powerwall_client.connect.side_effect = None
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await process_repair_fix_flow(
            client, result["flow_id"], json={CONF_HOST: NEW_HOST}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == NEW_HOST
    mock_reload.assert_called_once_with(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


async def test_gateway_repair_internal_address_bridged_auto_fixes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_powerwall_client: MagicMock,
) -> None:
    """When bridged into 192.168.90.0/24 and it connects, the fix flow saves it."""
    entry = await _setup_entry_with_lost_gateway(hass, freezer)
    client = await hass_client()
    internal_status = {
        "response": {
            "eth": {"ipv4_config": {"address": "192.168.90.2"}},
            "wifi": {},
        }
    }

    mock_powerwall_client.connect.side_effect = None
    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.get_networking_status",
            return_value=internal_status,
        ),
        patch(
            "homeassistant.components.network.async_get_adapters",
            return_value=[_adapter("192.168.3.10", 24)],
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    assert subentry.data[CONF_HOST] == "192.168.90.2"
    mock_reload.assert_called_once_with(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, GATEWAY_ISSUE_ID) is None


@pytest.mark.usefixtures("mock_powerwall_client")
async def test_gateway_repair_key_load_failure_aborts(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
) -> None:
    """The fix flow aborts when the RSA key cannot be loaded."""
    await _setup_entry_with_lost_gateway(hass, freezer)
    client = await hass_client()

    with patch(
        "homeassistant.components.teslemetry.repairs._async_get_rsa_key_pem",
        side_effect=PrivateKeyError("malformed", "Not a valid PEM private key"),
    ):
        result = await start_repair_fix_flow(client, DOMAIN, GATEWAY_ISSUE_ID)

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.parametrize(
    ("entry_id", "subentry_id"),
    [
        pytest.param("missing", None, id="missing_entry"),
        pytest.param(None, "missing", id="missing_subentry"),
    ],
)
@pytest.mark.usefixtures("mock_powerwall_client")
async def test_gateway_repair_aborts_without_loaded_site(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    entry_id: str | None,
    subentry_id: str | None,
) -> None:
    """The fix flow aborts when its entry or site is no longer loaded."""
    entry = await _setup_entry_with_lost_gateway(hass, freezer)
    subentry = entry.get_subentries_of_type(SUBENTRY_TYPE_ENERGY_SITE)[0]
    ir.async_create_issue(
        hass,
        DOMAIN,
        "gateway_not_found_stale",
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="gateway_not_found",
        translation_placeholders={"site": "Energy Site"},
        data={
            "entry_id": entry_id or entry.entry_id,
            "subentry_id": subentry_id or subentry.subentry_id,
        },
    )
    client = await hass_client()

    result = await start_repair_fix_flow(client, DOMAIN, "gateway_not_found_stale")

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


def _energy_issue_id(entry: MockConfigEntry) -> str:
    """Return the id of the pairing repair issue of the energy site."""
    return f"energy_site_not_paired_{entry.entry_id}_{SITE_ID}"


def _metadata_with_paired(paired: bool | None) -> dict[str, Any]:
    """Return a copy of the metadata with the energy site paired flag set."""
    metadata = deepcopy(METADATA)
    metadata["energy_sites"][str(SITE_ID)]["paired"] = paired
    return metadata


def _products_without_battery() -> dict[str, Any]:
    """Return a copy of the products with a solar-only energy site."""
    products = deepcopy(PRODUCTS)
    site = next(
        product
        for product in products["response"]
        if product.get("energy_site_id") == SITE_ID
    )
    site["components"]["battery"] = False
    return products


async def _resume_battery_operation(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Call a cloud-signed battery service, which refuses an unpaired site."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.RESUME_BATTERY_OPERATION,
            {CommonServiceArgument.DEVICE_ID: device.id},
            blocking=True,
        )


@pytest.mark.parametrize(
    "paired", [pytest.param(False, id="not_paired"), pytest.param(None, id="unknown")]
)
async def test_energy_site_repair_issue_created_by_command(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    paired: bool | None,
) -> None:
    """Test only a refused battery command raises the repair, not setup or metadata."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(paired),
    ):
        entry = await setup_platform(hass, [])
        assert entry.state is ConfigEntryState.LOADED
        assert issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is None

        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is None

        await _resume_battery_operation(hass, entry)

    issue = issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry))
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_key == "energy_site_not_paired"
    assert issue.translation_placeholders == {
        "site": "Energy Site",
        "link": f"https://teslemetry.com/console/energy/{SITE_ID}/setup",
    }
    assert issue.data == {
        "entry_id": entry.entry_id,
        "site_id": SITE_ID,
        "site": "Energy Site",
        "link": f"https://teslemetry.com/console/energy/{SITE_ID}/setup",
    }


async def test_no_energy_site_repair_issue_without_battery(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a refused battery command raises no repair for a site without a Powerwall."""
    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=_metadata_with_paired(False),
        ),
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.products",
            return_value=_products_without_battery(),
        ),
    ):
        entry = await setup_platform(hass, [])
        await _resume_battery_operation(hass, entry)

    assert issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is None


async def test_energy_site_repair_issue_cleared_when_paired(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair issue is deleted once a metadata poll reports the site paired."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(False),
    ):
        entry = await setup_platform(hass, [])
        await _resume_battery_operation(hass, entry)
    assert issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is not None

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(True),
    ):
        freezer.tick(METADATA_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is None


def _products_without_site() -> dict[str, Any]:
    """Return a copy of the products without the energy site."""
    products = deepcopy(PRODUCTS)
    products["response"] = [
        product
        for product in products["response"]
        if product.get("energy_site_id") != SITE_ID
    ]
    return products


@pytest.mark.parametrize(
    ("paired", "products", "kept"),
    [
        pytest.param(False, PRODUCTS, True, id="still_unpaired"),
        pytest.param(True, PRODUCTS, False, id="paired"),
        pytest.param(False, _products_without_site(), False, id="site_removed"),
    ],
)
async def test_energy_site_repair_issue_refreshed_on_setup(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    paired: bool,
    products: dict[str, Any],
    kept: bool,
) -> None:
    """Test setup keeps the repair only while its battery site is still unpaired."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(False),
    ):
        entry = await setup_platform(hass, [])
        await _resume_battery_operation(hass, entry)
    assert issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is not None

    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=_metadata_with_paired(paired),
        ),
        patch("tesla_fleet_api.teslemetry.Teslemetry.products", return_value=products),
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(DOMAIN, _energy_issue_id(entry)) is not None
    ) is kept


async def test_energy_site_repair_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the fix flow re-checks metadata and resolves once paired."""
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(False),
    ):
        entry = await setup_platform(hass, [])
        await _resume_battery_operation(hass, entry)
    issue_id = _energy_issue_id(entry)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    flow_id = result["flow_id"]
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "site": "Energy Site",
        "link": f"https://teslemetry.com/console/energy/{SITE_ID}/setup",
    }

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(None),
    ):
        result = await process_repair_fix_flow(client, flow_id, json={})
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "not_resolved"}
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(True),
    ):
        result = await process_repair_fix_flow(client, flow_id, json={})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(None, id="no_data"),
        pytest.param(
            {"entry_id": "missing", "site_id": SITE_ID, "site": "Site", "link": "x"},
            id="missing_entry",
        ),
        pytest.param(
            {"entry_id": ENTRY_ID, "site_id": str(SITE_ID), "site": "Site"},
            id="malformed",
        ),
    ],
)
async def test_energy_site_repair_invalid_data_returns_confirm_flow(
    hass: HomeAssistant,
    data: dict[str, Any] | None,
) -> None:
    """Test invalid pairing repair data falls back to a confirm flow."""
    flow = await async_create_fix_flow(
        hass, f"energy_site_not_paired_{ENTRY_ID}_{SITE_ID}", data
    )
    assert isinstance(flow, ConfirmRepairFlow)


async def test_energy_site_not_loaded_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    mock_site_info: AsyncMock,
) -> None:
    """Test the fix flow reloads until the energy site can be read."""
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    site_info = mock_site_info.side_effect
    mock_site_info.side_effect = BadGateway
    entry = await setup_platform(hass)
    issue_id = f"{ISSUE_ENERGY_SITE_NOT_LOADED}_{entry.entry_id}_{SITE_ID}"

    result = await start_repair_fix_flow(client, DOMAIN, issue_id)
    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"site": "Energy Site"}

    result = await process_repair_fix_flow(client, flow_id, json={})
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "not_resolved"}
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    mock_site_info.side_effect = site_info
    result = await process_repair_fix_flow(client, flow_id, json={})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert hass.states.get("sensor.energy_site_battery_power").state == "5.06"
