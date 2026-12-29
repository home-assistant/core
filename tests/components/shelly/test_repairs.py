"""Test repairs handling for Shelly."""

from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

from aioshelly.const import MODEL_CAMERA, MODEL_PLUG, MODEL_WALL_DISPLAY
from aioshelly.exceptions import DeviceConnectionError, NotInitialized, RpcCallError
import pytest
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.shelly.const import (
    BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID,
    COIOT_UNCONFIGURED_ISSUE_ID,
    CONF_BLE_SCANNER_MODE,
    DEPRECATED_FIRMWARE_ISSUE_ID,
    DOMAIN,
    FIRMWARE_UNSUPPORTED_ISSUE_ID,
    IR_RAW_RECEIVE_DISABLED_ISSUE_ID,
    MAX_PUSH_UPDATE_FAILURES,
    OPEN_WIFI_AP_ISSUE_ID,
    OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID,
    PUSH_UPDATE_ISSUE_ID,
    RTSP_DISABLED_ISSUE_ID,
    BLEScannerMode,
    DeprecatedFirmwareInfo,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from . import MOCK_MAC, init_integration, mock_block_device_push_update_failure

IR_RAW_RECEIVE_FIRMWARE = "20260903-114309/g0b4c0d1"


async def test_ble_scanner_unsupported_firmware_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair issues handling for BLE scanner with unsupported firmware."""
    issue_id = BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(
        hass, 2, options={CONF_BLE_SCANNER_MODE: BLEScannerMode.ACTIVE}
    )

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "create_entry"
    assert mock_rpc_device.trigger_ota_update.call_count == 1

    # Assert the issue is no longer present
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_unsupported_firmware_issue_update_not_available(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair issues handling when firmware update is not available."""
    issue_id = BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(
        hass, 2, options={CONF_BLE_SCANNER_MODE: BLEScannerMode.ACTIVE}
    )

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    monkeypatch.setitem(mock_rpc_device.status, "sys", {"available_updates": {}})
    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "abort"
    assert result["reason"] == "update_not_available"
    assert mock_rpc_device.trigger_ota_update.call_count == 0

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


async def test_rpc_device_unsupported_firmware_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair issue for RPC device running unsupported firmware."""
    issue_id = FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=MOCK_MAC)
    monkeypatch.setattr(mock_rpc_device, "firmware_supported", False)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 2)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "create_entry"
    assert mock_rpc_device.trigger_ota_update.call_count == 1

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_block_device_unsupported_firmware_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair issue for block device running unsupported firmware."""
    issue_id = FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=MOCK_MAC)
    monkeypatch.delitem(mock_block_device.settings, "coiot")
    monkeypatch.setattr(mock_block_device, "firmware_supported", False)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {
        "device_name": "Test name",
        "ip_address": "192.168.1.37",
    }

    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "create_entry"
    assert mock_block_device.trigger_ota_update.call_count == 1

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize(
    ("has_update", "exception", "reason", "ota_calls"),
    [
        pytest.param(False, None, "update_not_available", 0, id="no_update"),
        pytest.param(True, DeviceConnectionError, "cannot_connect", 1, id="exc"),
    ],
)
async def test_block_device_unsupported_firmware_issue_abort(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
    has_update: bool,
    exception: type[Exception] | None,
    reason: str,
    ota_calls: int,
) -> None:
    """Test block device unsupported firmware repair flow aborts."""
    issue_id = FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=MOCK_MAC)
    monkeypatch.delitem(mock_block_device.settings, "coiot")
    monkeypatch.setattr(mock_block_device, "firmware_supported", False)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1)

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    monkeypatch.setitem(mock_block_device.status["update"], "has_update", has_update)
    mock_block_device.trigger_ota_update.side_effect = exception
    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "abort"
    assert result["reason"] == reason
    assert mock_block_device.trigger_ota_update.call_count == ota_calls

    assert issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize(
    "exception", [DeviceConnectionError, RpcCallError(999, "Unknown error")]
)
async def test_unsupported_firmware_issue_exc(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    exception: Exception,
) -> None:
    """Test repair issues handling when OTA update ends with an exception."""
    issue_id = BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(
        hass, 2, options={CONF_BLE_SCANNER_MODE: BLEScannerMode.ACTIVE}
    )

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    mock_rpc_device.trigger_ota_update.side_effect = exception
    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"
    assert mock_rpc_device.trigger_ota_update.call_count == 1

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


async def test_outbound_websocket_incorrectly_enabled_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test repair issues handling for the outbound WebSocket incorrectly enabled."""
    ws_url = "ws://10.10.10.10:8123/api/shelly/ws"
    monkeypatch.setitem(
        mock_rpc_device.config, "ws", {"enable": True, "server": ws_url}
    )

    issue_id = OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 2)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "create_entry"
    assert mock_rpc_device.ws_setconfig.call_count == 1
    assert mock_rpc_device.ws_setconfig.call_args[0] == (False, ws_url)
    assert mock_rpc_device.trigger_reboot.call_count == 1

    # Assert the issue is no longer present
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


@pytest.mark.parametrize(
    ("ws_url", "issue_expected"),
    [
        ("wss://homeassistant.example.com/api/shelly/ws", True),
        ("ws://192.168.1.50:8123/api/shelly/ws", True),
        ("ws://10.10.10.10:8123/other/ws", False),
        (None, False),
    ],
)
async def test_outbound_websocket_issue_other_url_form(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    ws_url: str | None,
    issue_expected: bool,
) -> None:
    """Test the outbound WebSocket issue matches the path, not the full URL."""
    monkeypatch.setitem(
        mock_rpc_device.config, "ws", {"enable": True, "server": ws_url}
    )

    issue_id = OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID.format(unique=MOCK_MAC)
    entry = await init_integration(hass, 2)

    assert entry.state is ConfigEntryState.LOADED
    assert bool(issue_registry.async_get_issue(DOMAIN, issue_id)) is issue_expected


async def test_repairs_skipped_when_device_not_initialized(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair checks are skipped when the RPC device is not initialized."""
    mock_rpc_device.initialized = False
    type(mock_rpc_device).config = property(
        lambda self: (_ for _ in ()).throw(NotInitialized)
    )

    await init_integration(hass, 2)

    assert len(issue_registry.issues) == 0


@pytest.mark.parametrize(
    "exception", [DeviceConnectionError, RpcCallError(999, "Unknown error")]
)
async def test_outbound_websocket_incorrectly_enabled_issue_exc(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
) -> None:
    """Test repair issues handling when ws_setconfig ends with an exception."""
    ws_url = "ws://10.10.10.10:8123/api/shelly/ws"
    monkeypatch.setitem(
        mock_rpc_device.config, "ws", {"enable": True, "server": ws_url}
    )

    issue_id = OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 2)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    mock_rpc_device.ws_setconfig.side_effect = exception
    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"
    assert mock_rpc_device.ws_setconfig.call_count == 1

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


async def test_deprecated_firmware_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repair issues handling deprecated firmware."""
    issue_id = DEPRECATED_FIRMWARE_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    with patch(
        "homeassistant.components.shelly.repairs.DEPRECATED_FIRMWARES",
        {
            MODEL_WALL_DISPLAY: DeprecatedFirmwareInfo(
                {"min_firmware": "2.3.0", "ha_version": "2025.10.0"}
            )
        },
    ):
        entry = await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    # The default fw version in tests is 1.0.0, the repair issue should be created.
    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "create_entry"
    assert mock_rpc_device.trigger_ota_update.call_count == 1

    # Assert the issue is no longer present
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


def _create_unlinked_issue(
    hass: HomeAssistant, issue_id: str, translation_key: str
) -> None:
    """Create an issue as it was raised before issues were linked to entries."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=translation_key,
        translation_placeholders={
            "device_name": "Test name",
            "ip_address": "192.168.1.37",
            "firmware": "1.0.0",
            "ha_version": "2025.10.0",
        },
    )


@pytest.mark.usefixtures("mock_rpc_device")
async def test_deprecated_firmware_issue_linked_on_setup(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test setup links an issue raised before it was linked to the entry."""
    issue_id = DEPRECATED_FIRMWARE_ISSUE_ID.format(unique=MOCK_MAC)
    _create_unlinked_issue(hass, issue_id, "deprecated_firmware")
    issue_registry.async_ignore(DOMAIN, issue_id, True)
    with patch(
        "homeassistant.components.shelly.repairs.DEPRECATED_FIRMWARES",
        {
            MODEL_WALL_DISPLAY: DeprecatedFirmwareInfo(
                {"min_firmware": "2.3.0", "ha_version": "2025.10.0"}
            )
        },
    ):
        entry = await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.dismissed_version is not None


@pytest.mark.parametrize(
    ("issue_id_format", "translation_key"),
    [
        (
            BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID,
            "ble_scanner_firmware_unsupported",
        ),
        (DEPRECATED_FIRMWARE_ISSUE_ID, "deprecated_firmware"),
        (
            OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID,
            "outbound_websocket_incorrectly_enabled",
        ),
    ],
)
async def test_unlinked_issue_removed_with_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    issue_id_format: str,
    translation_key: str,
) -> None:
    """Test removing an entry that never set up deletes its unlinked issue."""
    issue_id = issue_id_format.format(unique=MOCK_MAC)
    _create_unlinked_issue(hass, issue_id, translation_key)
    entry = await init_integration(hass, 2, skip_setup=True)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_open_wifi_ap_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test repair issues handling for open WiFi AP."""
    monkeypatch.setitem(
        mock_rpc_device.config,
        "wifi",
        {"ap": {"enable": True, "is_open": True}},
    )

    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 2)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "confirm"})
    assert result["type"] == "create_entry"
    assert mock_rpc_device.wifi_setconfig.call_count == 1
    assert mock_rpc_device.wifi_setconfig.call_args[1] == {"ap_enable": False}
    assert mock_rpc_device.trigger_reboot.call_count == 1

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_open_wifi_ap_issue_no_restart(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test repair issues handling for open WiFi AP when restart not required."""
    monkeypatch.setitem(
        mock_rpc_device.config,
        "wifi",
        {"ap": {"enable": True, "is_open": True}},
    )

    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 2)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    mock_rpc_device.wifi_setconfig.return_value = {"restart_required": False}

    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "confirm"})
    assert result["type"] == "create_entry"
    assert mock_rpc_device.wifi_setconfig.call_count == 1
    assert mock_rpc_device.wifi_setconfig.call_args[1] == {"ap_enable": False}
    assert mock_rpc_device.trigger_reboot.call_count == 0

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


@pytest.mark.parametrize(
    "exception", [DeviceConnectionError, RpcCallError(999, "Unknown error")]
)
async def test_open_wifi_ap_issue_exc(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
) -> None:
    """Test repair issues handling when wifi_setconfig ends with an exception."""
    monkeypatch.setitem(
        mock_rpc_device.config,
        "wifi",
        {"ap": {"enable": True, "is_open": True}},
    )

    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 2)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    mock_rpc_device.wifi_setconfig.side_effect = exception
    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "confirm"})
    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"
    assert mock_rpc_device.wifi_setconfig.call_count == 1

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


async def test_no_open_wifi_ap_issue_with_password(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test no repair issue is created when WiFi AP has a password."""
    monkeypatch.setitem(
        mock_rpc_device.config,
        "wifi",
        {"ap": {"enable": True, "is_open": False}},
    )

    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=MOCK_MAC)
    await init_integration(hass, 2)

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_no_open_wifi_ap_issue_when_disabled(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test no repair issue is created when WiFi AP is disabled."""
    monkeypatch.setitem(
        mock_rpc_device.config,
        "wifi",
        {"ap": {"enable": False, "is_open": True}},
    )

    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=MOCK_MAC)
    await init_integration(hass, 2)

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_open_wifi_ap_issue_ignore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test ignoring the open WiFi AP issue."""
    monkeypatch.setitem(
        mock_rpc_device.config,
        "wifi",
        {"ap": {"enable": True, "is_open": True}},
    )

    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 2)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "ignore"})
    assert result["type"] == "abort"
    assert result["reason"] == "issue_ignored"
    assert mock_rpc_device.wifi_setconfig.call_count == 0

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.dismissed_version

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize(
    "ignore_missing_translations", ["component.shelly.issues.other_issue.title"]
)
async def test_other_fixable_issues(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test fixing another issue."""
    issue_id = "other_issue"
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 2)
    assert mock_rpc_device.initialized is True

    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="other_issue",
    )

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "confirm"
    assert result["type"] == "form"

    result = await process_repair_fix_flow(client, flow_id)
    assert result["type"] == "create_entry"


@pytest.mark.parametrize(
    "coiot",
    [
        {"enabled": False, "update_period": 15, "peer": "10.10.10.10:5683"},
        {"enabled": True, "update_period": 15, "peer": "7.7.7.7:5683"},
    ],
)
async def test_coiot_disabled_or_wrong_peer_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    coiot: dict[str, Any],
) -> None:
    """Test repair issues handling wrong or disabled CoIoT configuration."""
    monkeypatch.setitem(mock_block_device.settings, "coiot", coiot)
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "confirm"})

    assert result["type"] == "create_entry"
    assert mock_block_device.configure_coiot_protocol.call_count == 1

    # Assert the issue is no longer present
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_coiot_wrong_peer_no_issue_while_receiving_push_updates(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a periodic push restarts the window for a wrong-peer repair."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": True, "update_period": 15, "peer": "7.7.7.7:5683"},
    )
    monkeypatch.setattr(
        "homeassistant.components.shelly.utils.async_get_source_ip",
        AsyncMock(return_value="10.10.10.10"),
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    await init_integration(hass, 1)

    for _ in range(MAX_PUSH_UPDATE_FAILURES - 1):
        mock_block_device.mock_update_reply()
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    mock_block_device.mock_update()
    await hass.async_block_till_done()

    # The next replies must not count toward the previous streak.
    for _ in range(MAX_PUSH_UPDATE_FAILURES - 1):
        mock_block_device.mock_update_reply()
        await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    mock_block_device.mock_update_reply()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)


async def test_coiot_issue_removed_on_reload(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the CoIoT issue is removed by a push update after a reload."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": True, "update_period": 15, "peer": "7.7.7.7:5683"},
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    entry = await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    mock_block_device.mock_update()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_coiot_issue_stays_ignored_on_reload(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test an ignored CoIoT issue stays ignored after a reload."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": True, "update_period": 15, "peer": "7.7.7.7:5683"},
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    entry = await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)
    issue_registry.async_ignore(DOMAIN, issue_id, True)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.dismissed_version


async def test_coiot_exception(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test CoIoT exception handling in fix flow."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": False, "update_period": 15, "peer": "7.7.7.7:5683"},
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    mock_block_device.configure_coiot_protocol.side_effect = DeviceConnectionError
    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "confirm"})

    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"
    assert mock_block_device.configure_coiot_protocol.call_count == 1

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


async def test_coiot_configured_no_issue_created(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test no repair issues when CoIoT configuration is valid."""
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_coiot_key_missing_no_issue_created(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test no repair issues when CoIoT configuration is missing."""
    monkeypatch.delitem(
        mock_block_device.settings,
        "coiot",
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_coiot_push_issue_created(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test CoIoT push update issue created and removed with the entry."""
    issue_id = PUSH_UPDATE_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 1)

    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


MULTI_HOMED_SOURCE_IPS = {
    "10.10.10.11": "192.168.72.11",
}


async def _multi_homed_source_ip(hass: HomeAssistant, target_ip: str) -> str:
    return MULTI_HOMED_SOURCE_IPS[target_ip]


async def test_coiot_peer_on_device_interface_no_issue(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test no CoIoT issue when the peer is the address that reaches the device."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": True, "update_period": 15, "peer": "192.168.72.11:5683"},
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    with (
        patch(
            "homeassistant.components.shelly.utils.async_get_source_ip",
            side_effect=_multi_homed_source_ip,
        ),
    ):
        await hass.async_block_till_done()
        await init_integration(hass, 1)
        await mock_block_device_push_update_failure(hass, mock_block_device)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert issue_registry.async_get_issue(
        DOMAIN, PUSH_UPDATE_ISSUE_ID.format(unique=MOCK_MAC)
    )


async def test_coiot_fix_flow_sets_device_interface_peer(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the CoIoT fix flow sets the address that reaches the device."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": True, "update_period": 15, "peer": "7.7.7.7:5683"},
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    with (
        patch(
            "homeassistant.components.shelly.utils.async_get_source_ip",
            side_effect=_multi_homed_source_ip,
        ),
        patch(
            "homeassistant.components.shelly.repairs.async_get_source_ip",
            side_effect=_multi_homed_source_ip,
        ),
    ):
        await hass.async_block_till_done()
        await init_integration(hass, 1)
        await mock_block_device_push_update_failure(hass, mock_block_device)
        assert issue_registry.async_get_issue(DOMAIN, issue_id)

        client = await hass_client()
        result = await start_repair_fix_flow(client, DOMAIN, issue_id)
        result = await process_repair_fix_flow(
            client, result["flow_id"], {"next_step_id": "confirm"}
        )

    assert result["type"] == "create_entry"
    mock_block_device.configure_coiot_protocol.assert_called_once_with(
        "192.168.72.11", 5683
    )


async def test_coiot_issue_ignore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test ignoring the CoIoT unconfigured issue."""
    monkeypatch.setitem(
        mock_block_device.settings,
        "coiot",
        {"enabled": False, "update_period": 15, "peer": "7.7.7.7:5683"},
    )
    issue_id = COIOT_UNCONFIGURED_ISSUE_ID.format(unique=MOCK_MAC)

    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = result["flow_id"]
    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(client, flow_id, {"next_step_id": "ignore"})
    assert result["type"] == "abort"
    assert result["reason"] == "issue_ignored"
    assert mock_block_device.configure_coiot_protocol.call_count == 0

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.dismissed_version


async def test_plug_1_push_update_issue_created(
    hass: HomeAssistant,
    mock_block_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test push update repair issue when device is Shelly Plug 1."""
    monkeypatch.setattr(mock_block_device, "model", MODEL_PLUG)
    issue_id = PUSH_UPDATE_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 1, model=MODEL_PLUG)
    await mock_block_device_push_update_failure(hass, mock_block_device)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


async def test_rtsp_disabled_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_camera_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test repair issue when camera RTSP is disabled."""
    monkeypatch.setitem(
        mock_camera_rpc_device.config["camera:0"]["rtsp"], "enable", False
    )

    issue_id = RTSP_DISABLED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 3, MODEL_CAMERA)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": "confirm"}
    )
    assert result["type"] == "create_entry"
    assert mock_camera_rpc_device.set_camera_rtsp.call_count == 1
    assert mock_camera_rpc_device.set_camera_rtsp.call_args[0] == (0, True)

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_no_rtsp_disabled_issue_when_enabled(
    hass: HomeAssistant,
    mock_camera_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test no repair issue when camera RTSP is enabled."""
    issue_id = RTSP_DISABLED_ISSUE_ID.format(unique=MOCK_MAC)
    await init_integration(hass, 3, MODEL_CAMERA)

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0


async def test_rtsp_disabled_issue_ignore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_camera_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test ignoring the RTSP disabled issue."""
    monkeypatch.setitem(
        mock_camera_rpc_device.config["camera:0"]["rtsp"], "enable", False
    )

    issue_id = RTSP_DISABLED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 3, MODEL_CAMERA)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": "ignore"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "issue_ignored"
    assert mock_camera_rpc_device.set_camera_rtsp.call_count == 0

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.dismissed_version


@pytest.mark.parametrize(
    "exception", [DeviceConnectionError, RpcCallError(999, "Unknown error")]
)
async def test_rtsp_disabled_issue_exc(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_camera_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
) -> None:
    """Test repair issue handling when set_camera_rtsp ends with an exception."""
    mock_camera_rpc_device.set_camera_rtsp.side_effect = exception
    monkeypatch.setitem(
        mock_camera_rpc_device.config["camera:0"]["rtsp"], "enable", False
    )

    issue_id = RTSP_DISABLED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    await init_integration(hass, 3, MODEL_CAMERA)

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": "confirm"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"
    assert mock_camera_rpc_device.set_camera_rtsp.call_count == 1

    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 1


@pytest.mark.parametrize(
    (
        "side_effect",
        "next_step_id",
        "result_type",
        "reason",
        "call_count",
        "issue_exists",
    ),
    [
        (None, "confirm", "create_entry", None, 1, False),
        (None, "ignore", "abort", "issue_ignored", 0, True),
        (DeviceConnectionError, "confirm", "abort", "cannot_connect", 1, True),
        (
            RpcCallError(999, "Unknown error"),
            "confirm",
            "abort",
            "cannot_connect",
            1,
            True,
        ),
    ],
)
async def test_ir_raw_receive_disabled_issue_fix_flow(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    side_effect: Exception | type[Exception] | None,
    next_step_id: str,
    result_type: str,
    reason: str | None,
    call_count: int,
    issue_exists: bool,
) -> None:
    """Test the infrared RAW receive disabled repair issue fix flow."""
    mock_rpc_device.ir_set_raw_receive.side_effect = side_effect
    monkeypatch.setattr(mock_rpc_device, "firmware_version", IR_RAW_RECEIVE_FIRMWARE)
    monkeypatch.setitem(mock_rpc_device.config["ir"], "raw_receive", False)

    issue_id = IR_RAW_RECEIVE_DISABLED_ISSUE_ID.format(unique=MOCK_MAC)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    entry = await init_integration(hass, 2)

    assert (issue := issue_registry.async_get_issue(DOMAIN, issue_id))
    assert issue.config_entry_id == entry.entry_id
    assert len(issue_registry.issues) == 1

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, issue_id)

    assert result["step_id"] == "init"
    assert result["type"] == "menu"

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": next_step_id}
    )
    assert result["type"] == result_type
    assert result.get("reason") == reason
    assert (
        mock_rpc_device.ir_set_raw_receive.call_args_list == [call(True)] * call_count
    )

    assert bool(issue_registry.async_get_issue(DOMAIN, issue_id)) is issue_exists
    assert len(issue_registry.issues) == int(issue_exists)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize(
    ("ir_config", "ir_status", "firmware_version"),
    [
        ({"ir": {"raw_receive": True}}, {"ir": {}}, IR_RAW_RECEIVE_FIRMWARE),
        ({}, {}, IR_RAW_RECEIVE_FIRMWARE),
        ({"ir": {"raw_receive": False}}, {"ir": {}}, "20260902-114309/g0b4c0d1"),
        ({"ir": {"raw_receive": False}}, {"ir": {}}, "some fw string"),
    ],
)
async def test_no_ir_raw_receive_disabled_issue(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
    ir_config: dict[str, dict[str, bool]],
    ir_status: dict[str, dict[str, Any]],
    firmware_version: str,
) -> None:
    """Test no repair issue.

    RAW receive is enabled, there is no IR component or the firmware does not
    support RAW receive.
    """
    monkeypatch.setattr(mock_rpc_device, "config", ir_config)
    monkeypatch.setattr(mock_rpc_device, "status", ir_status)
    monkeypatch.setattr(mock_rpc_device, "firmware_version", firmware_version)

    issue_id = IR_RAW_RECEIVE_DISABLED_ISSUE_ID.format(unique=MOCK_MAC)
    await init_integration(hass, 2)

    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert len(issue_registry.issues) == 0
