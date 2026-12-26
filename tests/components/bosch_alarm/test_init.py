"""Tests for bosch alarm integration init."""

from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2 import Panel
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.bosch_alarm.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import setup_integration


@pytest.fixture(autouse=True)
def disable_platform_only():
    """Disable platforms to speed up tests."""
    with patch("homeassistant.components.bosch_alarm.PLATFORMS", []):
        yield


@pytest.mark.usefixtures("mock_panel")
@pytest.mark.parametrize("model", ["solution_3000", "amax_3000"])
@pytest.mark.parametrize(
    ("host", "expected_url"),
    [
        pytest.param("192.0.2.1", "https://192.0.2.1", id="ipv4"),
        pytest.param("panel.example.com", "https://panel.example.com", id="hostname"),
        pytest.param("fe80::1", "https://[fe80::1]", id="ipv6"),
    ],
)
async def test_panel_configuration_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    host: str,
    expected_url: str,
) -> None:
    """Test that the panel device links to its configuration page."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_HOST: host}
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    panel_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id or mock_config_entry.entry_id),
        mock_config_entry.entry_id,
    )
    assert panel_device
    assert panel_device.configuration_url == expected_url


@pytest.mark.usefixtures("mock_panel")
@pytest.mark.parametrize("model", ["b5512"])
async def test_panel_without_configuration_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that B and G series panels, which have no web interface, get no link."""
    await setup_integration(hass, mock_config_entry)

    panel_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id or mock_config_entry.entry_id),
        mock_config_entry.entry_id,
    )
    assert panel_device
    assert panel_device.configuration_url is None


@pytest.mark.parametrize("model", ["solution_3000"])
@pytest.mark.parametrize("exception", [PermissionError()])
async def test_incorrect_auth(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test errors with incorrect auth."""
    mock_panel.connect.side_effect = exception
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize("model", ["solution_3000"])
@pytest.mark.parametrize("exception", [TimeoutError()])
async def test_connection_error(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test errors with incorrect auth."""
    mock_panel.connect.side_effect = exception
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_panel")
@pytest.mark.parametrize("model", ["solution_3000"])
async def test_remove_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test only devices of network modules the panel no longer reports can be removed."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client(hass)
    unique_id = mock_config_entry.unique_id or mock_config_entry.entry_id

    panel_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, unique_id), mock_config_entry.entry_id
    )
    response = await client.remove_device(panel_device.id)
    assert not response["success"]

    fitted_module_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{unique_id}_network_module_1")},
    )
    response = await client.remove_device(fitted_module_device.id)
    assert not response["success"]

    removed_module_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{unique_id}_network_module_2")},
    )
    response = await client.remove_device(removed_module_device.id)
    assert response["success"]
    assert device_registry.async_get(removed_module_device.id) is None


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_history_not_loaded(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the panel's history log is not loaded."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    load_selector = mock_panel.connect.call_args.args[0]
    assert load_selector & Panel.LOAD_STATUS
    assert not load_selector & Panel.LOAD_HISTORY
