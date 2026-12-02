"""Test the TCL Smart Home integration setup."""

from unittest.mock import AsyncMock, MagicMock, patch

from pytest_homeassistant.common import MockConfigEntry
from tcl_iot_cloud import TCLAuthError, TCLConnectionError

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.tcl_smart_home.const import (
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN_EXPIRES,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setting up and unloading the integration creates climate."""
    assert mock_loaded_entry.state is ConfigEntryState.LOADED
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_loaded_entry.entry_id
    )
    climate = [item for item in entities if item.domain == CLIMATE_DOMAIN]
    assert len(climate) == 1
    assert hass.states.get(climate[0].entity_id) is not None

    assert await hass.config_entries.async_unload(mock_loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_loaded_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_not_ready_on_connection_error(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when the cloud is unreachable."""
    mock_api.async_get_devices = AsyncMock(side_effect=TCLConnectionError("offline"))
    mock_config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.application_secret",
            return_value="test-secret",
        ),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_legacy_entry_and_auth_error(
    hass: HomeAssistant,
    mock_api: MagicMock,
) -> None:
    """Test legacy entries get CN and auth failures become not-ready."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="TCL Smart Home",
        unique_id=f"{DOMAIN}_legacy",
        data={
            CONF_ACCESS_TOKEN: "access-token",
            CONF_REFRESH_TOKEN: "refresh-token",
            CONF_TOKEN_EXPIRES: 9999999999999,
            CONF_VERIFY_SSL: False,
        },
    )
    entry.add_to_hass(hass)
    mock_api.async_get_devices = AsyncMock(side_effect=TCLAuthError("expired"))
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.application_secret",
            return_value="test-secret",
        ),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.data.get("country_code") == "CN"
    assert entry.data.get(CONF_VERIFY_SSL) is True
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_missing_secret_and_bad_country(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test missing CN secret and invalid country routing."""
    mock_config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.application_secret",
            return_value="",
        ),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    bad = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_zz",
        data={
            "country_code": "ZZ",
            CONF_ACCESS_TOKEN: "access-token",
            CONF_REFRESH_TOKEN: "refresh-token",
            CONF_TOKEN_EXPIRES: 9999999999999,
        },
    )
    bad.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.get_country_route",
            side_effect=ValueError("bad"),
        ),
    ):
        assert not await hass.config_entries.async_setup(bad.entry_id)
        await hass.async_block_till_done()
    assert bad.state is ConfigEntryState.SETUP_RETRY


async def test_async_setup_registers_frontend(hass: HomeAssistant) -> None:
    """Test domain setup registers the QR frontend helper."""
    from homeassistant.components import tcl_smart_home as component

    with patch(
        "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
        new_callable=AsyncMock,
    ) as mock_qr:
        assert await component.async_setup(hass, {})
        mock_qr.assert_awaited()
