"""Tests for TP-Link Omada diagnostics."""

import json
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_json_array_fixture
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props
from tplink_omada_client.clients import OmadaWirelessClient

from homeassistant.components.tplink_omada.const import (
    CONF_SHOW_ONLY_ADOPTED_DEVICES,
    DOMAIN,
)
from homeassistant.core import HomeAssistant


async def test_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics payload and redaction."""
    connected_clients_data = await async_load_json_array_fixture(
        hass, "connected-clients.json", DOMAIN
    )

    controller = init_integration.runtime_data
    controller.clients_coordinator.data = {
        client["mac"]: OmadaWirelessClient(client)
        for client in connected_clients_data[:2]
    }

    result = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)

    assert {"entry", "runtime"} <= result.keys()
    assert {"devices", "clients", "gateway"} <= result["runtime"].keys()

    entry_data = result["entry"]["data"]
    assert entry_data["host"] == "**REDACTED**"
    assert entry_data["username"] == "**REDACTED**"
    assert entry_data["password"] == "**REDACTED**"

    # Runtime sections should use pseudonymized MAC keys rather than raw values.
    assert "AA-BB-CC-DD-EE-FF" not in result["runtime"]["devices"]
    assert "16-32-50-ED-FB-15" not in result["runtime"]["clients"]
    assert len(result["runtime"]["clients"]) == 2

    payload = json.dumps(result)
    assert "AA-BB-CC-DD-EE-FF" not in payload
    assert "16-32-50-ED-FB-15" not in payload
    assert "2E-DC-E1-C4-37-D3" not in payload
    assert "192.168.1.177" not in payload
    assert "OFFICE_SSID" not in payload
    assert "140.100.128.10" not in payload
    assert "SuperSecretPsk" not in payload

    assert result == snapshot(exclude=props("entry_id", "created_at", "modified_at"))


async def test_entry_diagnostics_no_gateway(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test diagnostics when no gateway coordinator is present."""
    controller = init_integration.runtime_data
    controller._gateway_coordinator = None

    result = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)

    assert result["runtime"]["gateway"] is None


@pytest.mark.parametrize("clients", [None, {}])
async def test_entry_diagnostics_empty_data(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    clients: dict[str, OmadaWirelessClient] | None,
) -> None:
    """Test diagnostics with empty devices and clients and no gateway."""
    controller = init_integration.runtime_data
    controller.devices_coordinator.data = {}
    controller.clients_coordinator.data = clients
    controller._gateway_coordinator = None

    result = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)

    assert result["runtime"]["devices"] == {}
    assert result["runtime"]["clients"] == {}
    assert result["runtime"]["gateway"] is None


@pytest.mark.usefixtures("mock_omada_client")
async def test_entry_diagnostics_without_client_tracking(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_omada_site_client: MagicMock,
) -> None:
    """Diagnostics do not initialize client coordinators with tracking off."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_SHOW_ONLY_ADOPTED_DEVICES: True}
    )
    with (
        patch(
            "homeassistant.components.tplink_omada.controller.OmadaClientsCoordinator"
        ) as clients_coordinator,
        patch(
            "homeassistant.components.tplink_omada.controller.OmadaKnownClientsCoordinator"
        ) as known_clients_coordinator,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        result = await get_diagnostics_for_config_entry(
            hass, hass_client, mock_config_entry
        )
        clients_coordinator.assert_not_called()
        known_clients_coordinator.assert_not_called()

    assert result["runtime"]["clients"] == {}
    assert result["runtime"]["devices"]
    mock_omada_site_client.get_known_clients.assert_not_called()
    mock_omada_site_client.get_connected_clients.assert_not_called()
