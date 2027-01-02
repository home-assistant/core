"""Tests for Repetier-Server integration setup, WebSocket push, YAML import, and devices."""

from typing import Any
from unittest.mock import patch

from aiorepetier import (
    RepetierAuthenticationError,
    RepetierCommandError,
    RepetierConnectionError,
    RepetierResponseError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from homeassistant.components.homeassistant.const import HomeAssistantService
from homeassistant.components.repetier.const import DEFAULT_PORT, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import (
    MOCK_API_KEY,
    MOCK_HOST,
    MOCK_SERVER_UUID,
    MockRepetierClient,
    build_mock_server,
)

MK4_STATUS_ENTITY_ID = "sensor.prusa_mk4_status"


async def _remove_device(
    ws_client: MockHAClientWebSocket, device_id: str, config_entry_id: str
) -> bool:
    """Try to remove a device via the websocket API and return whether it succeeded."""
    await ws_client.send_json_auto_id(
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": config_entry_id,
            "device_id": device_id,
        }
    )
    response = await ws_client.receive_json()
    return bool(response["success"])


async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test setting up and unloading a config entry registers hub and printer devices."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_repetier_client.start_listening.assert_called_once()

    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERVER_UUID), mock_config_entry.entry_id
    )
    assert hub_device is not None
    assert hub_device.name == "Workshop Repetier"
    assert hub_device.manufacturer == "Repetier"
    assert hub_device.model == "Repetier-Server"
    assert hub_device.sw_version == "1.4.4"
    assert hub_device.entry_type is dr.DeviceEntryType.SERVICE
    assert hub_device.configuration_url == f"http://{MOCK_HOST}:{DEFAULT_PORT}"

    mk4_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_SERVER_UUID}_prusa_mk4"), mock_config_entry.entry_id
    )
    assert mk4_device is not None
    assert mk4_device.name == "Prusa MK4"
    assert mk4_device.manufacturer is None
    assert mk4_device.sw_version == "Marlin"
    assert mk4_device.via_device_id == hub_device.id

    voron_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_SERVER_UUID}_voron_v0"), mock_config_entry.entry_id
    )
    assert voron_device is not None
    assert voron_device.name == "Voron V0"
    assert voron_device.via_device_id == hub_device.id

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_repetier_client.async_close.assert_awaited_once()


async def test_homeassistant_stop_shuts_down_cleanly(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test EVENT_HOMEASSISTANT_STOP closes the client without logging disconnect."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_repetier_client.async_close.assert_awaited_once()
    assert "lost; reconnecting" not in caplog.text


async def test_hub_and_printer_metadata_updates_device_registry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_printers_data: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test hub and printer device name and sw_version update on metadata changes."""
    mock_printers_data[1]["online"] = 0
    mock_printers_data[1]["firmware"] = None

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    voron_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_SERVER_UUID}_voron_v0"), mock_config_entry.entry_id
    )
    assert voron_device is not None
    assert voron_device.name == "Voron V0"
    assert voron_device.sw_version is None

    mock_repetier_client.server_info = build_mock_server(
        {
            "name": "Repetier-Server",
            "servername": "Renamed Repetier",
            "serveruuid": MOCK_SERVER_UUID,
            "version": "1.4.18",
        }
    )
    mock_printers_data[1]["online"] = 1
    mock_printers_data[1]["name"] = "Voron V0.2"
    mock_printers_data[1]["firmware"] = "Klipper"
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERVER_UUID), mock_config_entry.entry_id
    )
    assert hub_device is not None
    assert hub_device.name == "Renamed Repetier"
    assert hub_device.sw_version == "1.4.18"

    voron_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_SERVER_UUID}_voron_v0"), mock_config_entry.entry_id
    )
    assert voron_device is not None
    assert voron_device.name == "Voron V0.2"
    assert voron_device.sw_version == "Klipper"


@pytest.mark.parametrize(
    ("connect_error", "expected_state"),
    [
        pytest.param(
            RepetierConnectionError("refused"),
            ConfigEntryState.SETUP_RETRY,
            id="connection_error",
        ),
        pytest.param(
            RepetierResponseError("bad json"),
            ConfigEntryState.SETUP_RETRY,
            id="response_error",
        ),
        pytest.param(
            RepetierCommandError("command failed"),
            ConfigEntryState.SETUP_RETRY,
            id="command_error",
        ),
        pytest.param(
            RepetierAuthenticationError("rejected"),
            ConfigEntryState.SETUP_ERROR,
            id="invalid_auth",
        ),
    ],
)
async def test_setup_entry_failures(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    connect_error: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test setup handles connection, response, and authentication errors."""
    mock_repetier_client.async_connect.side_effect = connect_error

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is expected_state


async def test_setup_entry_missing_server_info(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
) -> None:
    """Test setup retries when the server returns no server info."""
    mock_repetier_client.server_info = None

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_coordinator_disconnect_reconnect_and_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test disconnect marks entities unavailable and logs once until restored."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_STATUS_ENTITY_ID, "printing")

    # Manual entity update while already connected calls client.async_refresh()
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: MK4_STATUS_ENTITY_ID},
        blocking=True,
    )
    mock_repetier_client.async_refresh.assert_awaited_once()

    # Simulate WebSocket disconnect (twice — should only log warning once)
    mock_repetier_client.connected = False
    mock_repetier_client.push_update()
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_STATUS_ENTITY_ID, STATE_UNAVAILABLE)
    assert caplog.text.count("lost; reconnecting") == 1

    # Simulate WebSocket reconnect via push update
    mock_repetier_client.connected = True
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_STATUS_ENTITY_ID, "printing")
    assert caplog.text.count("restored") == 1

    # Simulate disconnect followed by manual update_entity reconnect
    mock_repetier_client.connected = False
    mock_repetier_client.push_update()
    await hass.async_block_till_done()
    assert hass.states.is_state(MK4_STATUS_ENTITY_ID, STATE_UNAVAILABLE)

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: MK4_STATUS_ENTITY_ID},
        blocking=True,
    )
    assert hass.states.is_state(MK4_STATUS_ENTITY_ID, "printing")
    assert caplog.text.count("restored") == 2


async def test_background_listener_auth_failure_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
) -> None:
    """Test an auth error in the background WebSocket listener triggers reauth."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_repetier_client.fail_listener(RepetierAuthenticationError("revoked"))
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_stale_printer_device_cleanup_and_manual_removal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_printers_data: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removed printers are cleaned up and manual removal checks active devices."""
    assert await async_setup_component(hass, "config", {})
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)

    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_SERVER_UUID), mock_config_entry.entry_id
    )
    mk4_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_SERVER_UUID}_prusa_mk4"), mock_config_entry.entry_id
    )
    assert hub_device is not None
    assert mk4_device is not None
    assert not await _remove_device(
        ws_client, hub_device.id, mock_config_entry.entry_id
    )
    assert not await _remove_device(
        ws_client, mk4_device.id, mock_config_entry.entry_id
    )

    removed_printer = mock_printers_data.pop(1)
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{MOCK_SERVER_UUID}_voron_v0"), mock_config_entry.entry_id
        )
        is None
    )

    # Re-adding the removed printer recreates its device and entities cleanly.
    mock_printers_data.append(removed_printer)
    mock_repetier_client.push_update()
    await hass.async_block_till_done()
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{MOCK_SERVER_UUID}_voron_v0"), mock_config_entry.entry_id
        )
        is not None
    )
    assert hass.states.is_state("sensor.voron_v0_status", "idle")

    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{MOCK_SERVER_UUID}_old_printer")},
        name="Old Printer",
    )
    assert await _remove_device(ws_client, stale_device.id, mock_config_entry.entry_id)
    assert device_registry.async_get(stale_device.id) is None


async def test_remove_device_rejected_when_entry_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device removal returns False cleanly when the config entry is not loaded."""
    assert await async_setup_component(hass, "config", {})
    mock_repetier_client.async_connect.side_effect = RepetierConnectionError("offline")
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{MOCK_SERVER_UUID}_old_printer")},
        name="Old Printer",
    )
    ws_client = await hass_ws_client(hass)
    assert not await _remove_device(
        ws_client, stale_device.id, mock_config_entry.entry_id
    )
    assert device_registry.async_get(stale_device.id) is not None


async def test_yaml_setup_empty(hass: HomeAssistant) -> None:
    """Test setup without YAML configuration succeeds cleanly."""
    assert await async_setup_component(hass, DOMAIN, {}) is True
    await hass.async_block_till_done()
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_yaml_setup_duplicate_names_rejected(hass: HomeAssistant) -> None:
    """Test legacy YAML schema rejects duplicate entry names."""
    config = {
        DOMAIN: [
            {
                CONF_NAME: "Shop",
                CONF_HOST: MOCK_HOST,
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            },
            {
                CONF_NAME: "shop",
                CONF_HOST: "192.168.1.51",
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            },
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is False


@pytest.mark.usefixtures("mock_repetier_client")
async def test_yaml_import_success_and_duplicate_server_creates_deprecation_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test sequential YAML import deduplicates entries and creates deprecation issue."""
    config = {
        DOMAIN: [
            {
                CONF_NAME: "Primary",
                CONF_HOST: MOCK_HOST,
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            },
            {
                CONF_NAME: "Alias",
                CONF_HOST: "repetier.local",
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            },
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is True
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == MOCK_SERVER_UUID
    assert entries[0].state is ConfigEntryState.LOADED

    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.translation_key == "deprecated_yaml"
    assert len(issue_registry.issues) == 1


@pytest.mark.usefixtures("mock_repetier_client")
async def test_yaml_import_skips_issue_when_flow_in_progress(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test YAML import does not create an untranslated issue if a UI flow is open."""
    config = {
        DOMAIN: [
            {
                CONF_HOST: MOCK_HOST,
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            }
        ]
    }
    with patch.object(
        hass.config_entries.flow,
        "async_init",
        return_value={"type": FlowResultType.ABORT, "reason": "already_in_progress"},
    ):
        assert await async_setup_component(hass, DOMAIN, config) is True
        await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_config_entry")
async def test_yaml_import_already_configured_offline(
    hass: HomeAssistant,
    mock_repetier_client: MockRepetierClient,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test YAML import of an already-configured server creates deprecation issue."""
    mock_repetier_client.async_connect.side_effect = RepetierConnectionError("offline")
    config = {
        DOMAIN: [
            {
                CONF_HOST: MOCK_HOST,
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            }
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is True
    await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert (
        issue_registry.async_get_issue(
            HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
        )
        is not None
    )


@pytest.mark.parametrize(
    ("connect_error", "expected_reason"),
    [
        pytest.param(
            RepetierConnectionError("refused"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            RepetierAuthenticationError("bad key"), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(RuntimeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_yaml_import_failure_creates_import_issue(
    hass: HomeAssistant,
    mock_repetier_client: MockRepetierClient,
    issue_registry: ir.IssueRegistry,
    connect_error: Exception,
    expected_reason: str,
) -> None:
    """Test failed YAML import creates an import-specific repair issue."""
    mock_repetier_client.async_connect.side_effect = connect_error
    config = {
        DOMAIN: [
            {
                CONF_HOST: MOCK_HOST,
                CONF_PORT: DEFAULT_PORT,
                CONF_API_KEY: MOCK_API_KEY,
            }
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config) is True
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{expected_reason}"
    )
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.translation_key == f"deprecated_yaml_import_issue_{expected_reason}"
    assert len(issue_registry.issues) == 1
