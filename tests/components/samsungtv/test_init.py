"""Tests for the Samsung TV Integration."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.samsungtv.const import (
    CONF_SESSION_ID,
    CONF_SSDP_MAIN_TV_AGENT_LOCATION,
    CONF_SSDP_RENDERING_CONTROL_LOCATION,
    DOMAIN,
    ENTRY_RELOAD_COOLDOWN,
    METHOD_ENCRYPTED_WEBSOCKET,
    METHOD_LEGACY,
    METHOD_WEBSOCKET,
    UPNP_SVC_MAIN_TV_AGENT,
    UPNP_SVC_RENDERING_CONTROL,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_PIN,
    CONF_TOKEN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

from . import setup_samsungtv_entry
from .const import (
    ENTRYDATA_ENCRYPTED_WEBSOCKET,
    ENTRYDATA_LEGACY,
    ENTRYDATA_WEBSOCKET,
    MOCK_SSDP_DATA_MAIN_TV_AGENT_ST,
    MOCK_SSDP_DATA_RENDERING_CONTROL_ST,
)


@pytest.mark.parametrize(
    "entry_data",
    [ENTRYDATA_LEGACY, ENTRYDATA_ENCRYPTED_WEBSOCKET, ENTRYDATA_WEBSOCKET],
    ids=[METHOD_LEGACY, METHOD_ENCRYPTED_WEBSOCKET, METHOD_WEBSOCKET],
)
@pytest.mark.usefixtures(
    "remote_encrypted_websocket",
    "remote_legacy",
    "remote_websocket",
    "rest_api_failing",
)
async def test_setup(
    hass: HomeAssistant,
    entry_data: dict[str, Any],
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test Samsung TV integration loads and fill device registry."""
    entry = await setup_samsungtv_entry(hass, entry_data)

    assert entry.state is ConfigEntryState.LOADED

    device_entries = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert device_entries == snapshot


@pytest.mark.usefixtures("remote_websocket")
async def test_setup_h_j_model(
    hass: HomeAssistant, rest_api: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test Samsung TV integration is setup."""
    rest_api.rest_device_info.return_value = await async_load_json_object_fixture(
        hass, "device_info_UE48JU6400.json", DOMAIN
    )
    entry = await setup_samsungtv_entry(
        hass, {**ENTRYDATA_WEBSOCKET, CONF_MODEL: "UE48JU6400"}
    )

    assert entry.state is ConfigEntryState.LOADED

    assert "H and J series use an encrypted protocol" in caplog.text


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_setup_updates_from_ssdp(hass: HomeAssistant) -> None:
    """Test setting up the entry fetches data from ssdp cache."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRYDATA_WEBSOCKET, entry_id="sample-entry-id"
    )
    entry.add_to_hass(hass)

    assert not entry.data.get(CONF_SSDP_MAIN_TV_AGENT_LOCATION)
    assert not entry.data.get(CONF_SSDP_RENDERING_CONTROL_LOCATION)

    async def _mock_async_get_discovery_info_by_st(hass: HomeAssistant, mock_st: str):
        if mock_st == UPNP_SVC_RENDERING_CONTROL:
            return [MOCK_SSDP_DATA_RENDERING_CONTROL_ST]
        if mock_st == UPNP_SVC_MAIN_TV_AGENT:
            return [MOCK_SSDP_DATA_MAIN_TV_AGENT_ST]
        raise ValueError(f"Unknown st {mock_st}")

    with patch(
        "homeassistant.components.samsungtv.ssdp.async_get_discovery_info_by_st",
        _mock_async_get_discovery_info_by_st,
    ):
        await hass.config_entries.async_setup(entry.entry_id)

    assert (
        entry.data[CONF_SSDP_MAIN_TV_AGENT_LOCATION] == "http://10.10.12.34:7676/smp_2_"
    )
    assert (
        entry.data[CONF_SSDP_RENDERING_CONTROL_LOCATION]
        == "http://10.10.12.34:7676/smp_15_"
    )


@pytest.mark.usefixtures("remote_encrypted_websocket", "rest_api")
async def test_reauth_triggered_encrypted(hass: HomeAssistant) -> None:
    """Test reauth flow is triggered for encrypted TVs."""
    encrypted_entry_data = {**ENTRYDATA_ENCRYPTED_WEBSOCKET}
    del encrypted_entry_data[CONF_TOKEN]
    del encrypted_entry_data[CONF_SESSION_ID]

    entry = await setup_samsungtv_entry(hass, encrypted_entry_data)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows_in_progress = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert len(flows_in_progress) == 1


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_incorrectly_formatted_mac_fixed(hass: HomeAssistant) -> None:
    """Test incorrectly formatted mac is corrected."""
    # Incorrect MAC cleanup introduced in #110599, can be removed in 2026.3
    await setup_samsungtv_entry(
        hass,
        {**ENTRYDATA_WEBSOCKET, CONF_MAC: "aabbaaaaaaaa"},
    )
    await hass.async_block_till_done()

    config_entries = hass.config_entries.async_entries(DOMAIN)
    assert len(config_entries) == 1
    assert config_entries[0].data[CONF_MAC] == "aa:bb:aa:aa:aa:aa"


async def test_migrate_future_version_returns_false(
    hass: HomeAssistant,
) -> None:
    """Test migration failure for downgraded future config entry version."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRYDATA_WEBSOCKET,
        entry_id="sample-entry-id",
        version=3,
        minor_version=0,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def _assert_single_reload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_reload: AsyncMock,
    entry: ConfigEntry,
) -> None:
    """Assert the entry is reloaded exactly once, including after the cooldown."""
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_reload.assert_called_once_with(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_reconfigure_loaded_entry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test reconfiguring a loaded entry, which has an update listener."""
    entry = await setup_samsungtv_entry(hass, ENTRYDATA_WEBSOCKET)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.update_listeners

    result = await entry.start_reconfigure_flow(hass)
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "new-host"}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert entry.data[CONF_HOST] == "10.20.43.21"
        await _assert_single_reload(hass, freezer, mock_reload, entry)


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_reconfigure_loaded_entry_slow_unload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the entry is reloaded once when unloading outlasts the cooldown."""
    entry = await setup_samsungtv_entry(hass, ENTRYDATA_WEBSOCKET)
    assert entry.state is ConfigEntryState.LOADED

    unload_event = asyncio.Event()

    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def _slow_unload_platforms(
        entry: ConfigEntry, platforms: list[Platform]
    ) -> None:
        await unload_event.wait()
        await unload_platforms(entry, platforms)

    result = await entry.start_reconfigure_flow(hass)
    with (
        patch.object(
            hass.config_entries,
            "async_unload_platforms_or_raise",
            _slow_unload_platforms,
        ),
        patch.object(
            hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
        ) as mock_reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "new-host"}
        )
        assert result["reason"] == "reconfigure_successful"

        freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
        async_fire_time_changed(hass)
        unload_event.set()
        await _assert_single_reload(hass, freezer, mock_reload, entry)


@pytest.mark.parametrize(
    "token",
    [
        pytest.param("987654321", id="new_token"),
        pytest.param(ENTRYDATA_WEBSOCKET[CONF_TOKEN], id="same_token"),
    ],
)
@pytest.mark.usefixtures("rest_api")
async def test_reauth_websocket_loaded_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    token: str,
) -> None:
    """Test reauthenticating a loaded entry, which has an update listener."""
    remote_websocket.token = ENTRYDATA_WEBSOCKET[CONF_TOKEN]
    entry = await setup_samsungtv_entry(hass, ENTRYDATA_WEBSOCKET)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.update_listeners

    result = await entry.start_reauth_flow(hass)
    remote_websocket.token = token
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data[CONF_TOKEN] == token
        await _assert_single_reload(hass, freezer, mock_reload, entry)


@pytest.mark.usefixtures("remote_encrypted_websocket", "rest_api")
async def test_reauth_encrypted_loaded_entry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test reauthenticating a loaded encrypted entry."""
    entry = await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.update_listeners

    result = await entry.start_reauth_flow(hass)
    with (
        patch(
            "homeassistant.components.samsungtv.config_flow.SamsungTVEncryptedWSAsyncAuthenticator",
            autospec=True,
        ) as authenticator_mock,
        patch.object(
            hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
        ) as mock_reload,
    ):
        authenticator_mock.return_value.try_pin.return_value = "new_token"
        authenticator_mock.return_value.get_session_id_and_close.return_value = "3"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "reauth_confirm_encrypted"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PIN: "1234"}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data[CONF_TOKEN] == "new_token"
        assert entry.data[CONF_SESSION_ID] == "3"
        await _assert_single_reload(hass, freezer, mock_reload, entry)
