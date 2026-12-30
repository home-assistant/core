"""Provide common SFR Box fixtures."""

from collections.abc import AsyncGenerator, Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture
from sfrbox_api.models import (
    DslInfo,
    FtthInfo,
    SystemInfo,
    VoipCallHistoryCall,
    VoipCallHistoryList,
    VoipInfo,
    WanInfo,
)

from homeassistant.components.sfr_box.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.sfr_box.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture(name="config_entry")
def get_config_entry(hass: HomeAssistant) -> ConfigEntry:
    """Create and register mock config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        data={CONF_HOST: "192.168.0.1"},
        unique_id="e4:5d:51:00:11:22",
        options={},
        entry_id="123456",
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture(name="config_entry_with_auth")
def get_config_entry_with_auth(hass: HomeAssistant) -> ConfigEntry:
    """Create and register mock config entry."""
    config_entry_with_auth = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        data={
            CONF_HOST: "192.168.0.1",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "password",
        },
        unique_id="e4:5d:51:00:11:23",
        options={},
        entry_id="1234567",
    )
    config_entry_with_auth.add_to_hass(hass)
    return config_entry_with_auth


@pytest.fixture
async def dsl_get_info(hass: HomeAssistant) -> AsyncGenerator[DslInfo]:
    """Fixture for SFRBox.dsl_get_info."""
    dsl_info = DslInfo(
        **(await async_load_json_object_fixture(hass, "dsl_getInfo.json", DOMAIN))
    )
    with patch(
        "homeassistant.components.sfr_box.coordinator.SFRBox.dsl_get_info",
        return_value=dsl_info,
    ):
        yield dsl_info


@pytest.fixture
async def ftth_get_info(hass: HomeAssistant) -> AsyncGenerator[FtthInfo]:
    """Fixture for SFRBox.ftth_get_info."""
    info = FtthInfo(
        **(await async_load_json_object_fixture(hass, "ftth_getInfo.json", DOMAIN))
    )
    with patch(
        "homeassistant.components.sfr_box.coordinator.SFRBox.ftth_get_info",
        return_value=info,
    ):
        yield info


@pytest.fixture
async def system_get_info(hass: HomeAssistant) -> AsyncGenerator[SystemInfo]:
    """Fixture for SFRBox.system_get_info."""
    info = SystemInfo(
        **(await async_load_json_object_fixture(hass, "system_getInfo.json", DOMAIN))
    )
    with patch(
        "homeassistant.components.sfr_box.coordinator.SFRBox.system_get_info",
        return_value=info,
    ):
        yield info


@pytest.fixture
async def voip_get_call_history_list(
    hass: HomeAssistant,
) -> AsyncGenerator[VoipCallHistoryList]:
    """Fixture for SFRBox.voip_get_call_history_list."""
    fixture_data = await async_load_json_object_fixture(
        hass, "voip_get_call_history_list.json", DOMAIN
    )
    fixture_data["calls"] = [
        VoipCallHistoryCall(**call) for call in fixture_data.get("calls", [])
    ]
    info = VoipCallHistoryList(**fixture_data)
    with patch(
        "homeassistant.components.sfr_box.coordinator.SFRBox.voip_get_call_history_list",
        return_value=info,
    ) as mock_patch:
        yield mock_patch


@pytest.fixture
async def voip_get_info(hass: HomeAssistant) -> AsyncGenerator[VoipInfo]:
    """Fixture for SFRBox.voip_get_info."""
    info = VoipInfo(
        **(await async_load_json_object_fixture(hass, "voip_getInfo.json", DOMAIN))
    )
    with patch(
        "homeassistant.components.sfr_box.coordinator.SFRBox.voip_get_info",
        return_value=info,
    ):
        yield info


@pytest.fixture
async def wan_get_info(hass: HomeAssistant) -> AsyncGenerator[WanInfo]:
    """Fixture for SFRBox.wan_get_info."""
    info = WanInfo(
        **(await async_load_json_object_fixture(hass, "wan_getInfo.json", DOMAIN))
    )
    with patch(
        "homeassistant.components.sfr_box.coordinator.SFRBox.wan_get_info",
        return_value=info,
    ):
        yield info
