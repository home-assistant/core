"""Tests for the luci integration."""

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from openwrt_luci_rpc.exceptions import PageNotFoundError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from requests.exceptions import ConnectionError as RequestsConnectionError

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.device_tracker.legacy import Device
from homeassistant.components.luci.const import DOMAIN, ISSUE_LEGACY_KNOWN_DEVICES
from homeassistant.components.luci.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PLATFORM, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .conftest import MOCK_DEVICE_1, MOCK_DEVICE_2, MOCK_DEVICE_3

YAML_CONFIG = {
    DEVICE_TRACKER_DOMAIN: {
        CONF_PLATFORM: DOMAIN,
        CONF_HOST: "192.168.1.1",
        CONF_USERNAME: "root",
        CONF_PASSWORD: "password",
    }
}


def _issue_id(entry_id: str) -> str:
    """Return the per-entry issue ID for the legacy known_devices repair."""
    return f"{ISSUE_LEGACY_KNOWN_DEVICES}_{entry_id}"


@pytest.mark.usefixtures("mock_luci_client")
async def test_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unloading a config entry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_entry_cannot_connect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
) -> None:
    """Test setup fails with ConfigEntryNotReady on connection error."""
    mock_luci_client.is_logged_in.side_effect = RequestsConnectionError

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_luci_mod_rpc_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
) -> None:
    """Test setup fails without retry when the router has no luci-mod-rpc."""
    mock_luci_client.is_logged_in.side_effect = PageNotFoundError("404")

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "luci_mod_rpc_missing"
    assert not hass.config_entries.flow.async_progress()


async def test_setup_entry_invalid_auth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
) -> None:
    """Test setup fails with ConfigEntryAuthFailed and starts a reauth flow."""
    mock_luci_client.is_logged_in.return_value = False

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.usefixtures("mock_device_tracker_conf")
async def test_yaml_import_invalid_auth(
    hass: HomeAssistant,
    mock_luci_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test importing YAML config creates an issue on invalid auth."""
    mock_luci_client.is_logged_in.return_value = False

    assert await async_setup_component(hass, DEVICE_TRACKER_DOMAIN, YAML_CONFIG)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, "yaml_import_invalid_auth")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {"host": "192.168.1.1"}


@pytest.mark.parametrize(
    ("side_effect", "issue_id"),
    [
        pytest.param(
            RequestsConnectionError, "yaml_import_cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            PageNotFoundError("404"),
            "yaml_import_luci_mod_rpc_missing",
            id="luci_mod_rpc_missing",
        ),
    ],
)
@pytest.mark.usefixtures("mock_device_tracker_conf")
async def test_yaml_import_connect_error(
    hass: HomeAssistant,
    mock_luci_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    side_effect: Exception | type[Exception],
    issue_id: str,
) -> None:
    """Test importing YAML config creates an issue when the router fails."""
    mock_luci_client.is_logged_in.side_effect = side_effect

    assert await async_setup_component(hass, DEVICE_TRACKER_DOMAIN, YAML_CONFIG)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {"host": "192.168.1.1"}


@pytest.mark.usefixtures("mock_luci_client")
async def test_legacy_known_devices_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an issue is raised for known_devices.yaml entries we now track."""
    legacy_devices = [
        Device(hass, timedelta(0), True, "router_phone", MOCK_DEVICE_2.mac),
        Device(hass, timedelta(0), True, "homeserver", MOCK_DEVICE_1.mac),
    ]

    with patch(
        "homeassistant.components.luci.async_load_config",
        return_value=legacy_devices,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    issue_id = _issue_id(mock_config_entry.entry_id)
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {
        "host": "192.168.1.1",
        "path": "known_devices.yaml",
        "devices": "- `homeserver`\n- `router_phone`",
    }

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_luci_client")
async def test_legacy_known_devices_issue_kept_on_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test reloading keeps the issue and its ignore."""
    legacy_devices = [
        Device(hass, timedelta(0), True, "homeserver", MOCK_DEVICE_1.mac),
    ]
    issue_id = _issue_id(mock_config_entry.entry_id)

    with patch(
        "homeassistant.components.luci.async_load_config",
        return_value=legacy_devices,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        issue_registry.async_ignore(DOMAIN, issue_id, True)

        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.dismissed_version is not None


@pytest.mark.usefixtures("mock_luci_client")
async def test_legacy_known_devices_no_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test untracked and unrelated known_devices.yaml entries are ignored."""
    legacy_devices = [
        Device(hass, timedelta(0), False, "homeserver", MOCK_DEVICE_1.mac),
        Device(hass, timedelta(0), True, "other_router_device", "99:99:99:99:99:99"),
    ]

    with patch(
        "homeassistant.components.luci.async_load_config",
        return_value=legacy_devices,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry.entry_id))
        is None
    )


async def test_legacy_known_devices_issue_on_new_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the issue is raised for a device that only shows up after setup."""
    mock_luci_client.get_all_connected_devices.return_value = [MOCK_DEVICE_1]
    legacy_devices = [
        Device(hass, timedelta(0), True, "late_arrival", MOCK_DEVICE_3.mac),
    ]

    with patch(
        "homeassistant.components.luci.async_load_config",
        return_value=legacy_devices,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert (
            issue_registry.async_get_issue(
                DOMAIN, _issue_id(mock_config_entry.entry_id)
            )
            is None
        )

        mock_luci_client.get_all_connected_devices.return_value = [
            MOCK_DEVICE_1,
            MOCK_DEVICE_3,
        ]
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        # The scheduled coordinator refresh is a background task.
        await hass.async_block_till_done(wait_background_tasks=True)

    issue = issue_registry.async_get_issue(
        DOMAIN, _issue_id(mock_config_entry.entry_id)
    )
    assert issue is not None
    assert issue.translation_placeholders == {
        "host": "192.168.1.1",
        "path": "known_devices.yaml",
        "devices": "- `late_arrival`",
    }


async def test_legacy_known_devices_check_cancelled_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a check still running when the entry unloads cannot raise the issue."""
    legacy_devices = [
        Device(hass, timedelta(0), True, "late_arrival", MOCK_DEVICE_3.mac),
    ]
    release_load = asyncio.Event()
    calls = 0

    async def _load_config(
        path: str, hass: HomeAssistant, consider_home: timedelta
    ) -> list[Device]:
        nonlocal calls
        calls += 1
        # Let the check during setup finish, but leave the later one suspended.
        if calls > 1:
            await release_load.wait()
        return legacy_devices

    mock_luci_client.get_all_connected_devices.return_value = [MOCK_DEVICE_1]

    with patch(
        "homeassistant.components.luci.async_load_config", side_effect=_load_config
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        # Released while unloading, so a check left running would raise the issue.
        mock_config_entry.async_on_unload(release_load.set)

        # A conflicting MAC starts a check that blocks before it can raise.
        coordinator = mock_config_entry.runtime_data
        coordinator.async_set_updated_data(
            {MOCK_DEVICE_1.mac: MOCK_DEVICE_1, MOCK_DEVICE_3.mac: MOCK_DEVICE_3}
        )

        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        issue_registry.async_get_issue(DOMAIN, _issue_id(mock_config_entry.entry_id))
        is None
    )


async def test_legacy_known_devices_issue_per_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a second router without conflicts keeps the first router's issue."""
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="01JBVVVJ87F6G5V0QJX6HBC94U",
        data={
            CONF_HOST: "192.168.2.1",
            CONF_USERNAME: "root",
            CONF_PASSWORD: "password",
        },
    )
    legacy_devices = [
        Device(hass, timedelta(0), True, "homeserver", MOCK_DEVICE_1.mac),
    ]

    with patch(
        "homeassistant.components.luci.async_load_config",
        return_value=legacy_devices,
    ):
        mock_luci_client.get_all_connected_devices.return_value = [MOCK_DEVICE_1]
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        # The second router tracks a device with no known_devices.yaml entry.
        mock_luci_client.get_all_connected_devices.return_value = [MOCK_DEVICE_3]
        other_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(other_entry.entry_id)
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, _issue_id(mock_config_entry.entry_id)
    )
    assert issue is not None
    assert issue.translation_placeholders == {
        "host": "192.168.1.1",
        "path": "known_devices.yaml",
        "devices": "- `homeserver`",
    }
    assert (
        issue_registry.async_get_issue(DOMAIN, _issue_id(other_entry.entry_id)) is None
    )


@pytest.mark.parametrize(
    ("mac", "removable"),
    [
        pytest.param(MOCK_DEVICE_1.mac, False, id="connected"),
        pytest.param(MOCK_DEVICE_3.mac, True, id="stale"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_luci_client")
async def test_remove_config_entry_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    mac: str,
    removable: bool,
) -> None:
    """Test only client devices which are not connected can be removed."""
    mock_config_entry.add_to_hass(hass)
    # A client device left over from before the router stopped reporting it
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MOCK_DEVICE_3.mac)},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})

    connection = (dr.CONNECTION_NETWORK_MAC, mac)
    device = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device is not None
    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)

    assert response["success"] is removable
    assert (
        device_registry.async_get_device_by_connection(
            connection, mock_config_entry.entry_id
        )
        is None
    ) is removable


async def test_remove_config_entry_device_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test client devices can be removed while the entry is not loaded."""
    mock_luci_client.is_logged_in.side_effect = RequestsConnectionError
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MOCK_DEVICE_1.mac)},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert await async_setup_component(hass, "config", {})

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)

    assert response["success"]
    assert device_registry.async_get(device.id) is None


async def test_remove_departed_client_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_luci_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a departed client's device is removable and re-created on reconnect."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "config", {})
    connection = (dr.CONNECTION_NETWORK_MAC, MOCK_DEVICE_1.mac)
    unique_id = f"{mock_config_entry.entry_id}_{MOCK_DEVICE_1.mac}"

    mock_luci_client.get_all_connected_devices.return_value = [MOCK_DEVICE_2]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device is not None
    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert response["success"]
    assert (
        device_registry.async_get_device_by_connection(
            connection, mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, unique_id)
        is None
    )

    mock_luci_client.get_all_connected_devices.return_value = [
        MOCK_DEVICE_1,
        MOCK_DEVICE_2,
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get_device_by_connection(
        connection, mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == MOCK_DEVICE_1.hostname
    assert (
        entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, unique_id)
        is not None
    )
