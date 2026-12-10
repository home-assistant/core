"""Tests for emulated_roku config flow."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.emulated_roku import DOMAIN, config_flow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.emulated_roku.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


async def test_flow_works(hass: HomeAssistant) -> None:
    """Test that config flow works."""
    result = await hass.config_entries.flow.async_init(
        config_flow.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"listen_port": 8060},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home Assistant"
    assert result["data"] == {"name": "Home Assistant", "listen_port": 8060}


async def test_flow_second_entry(hass: HomeAssistant) -> None:
    """Test that a second entry gets the next default name."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant",
        data={"name": "Home Assistant", "listen_port": 8060},
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        config_flow.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"listen_port": 8062},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home Assistant 2"
    assert result["data"] == {"name": "Home Assistant 2", "listen_port": 8062}


async def test_flow_skips_used_default_names(hass: HomeAssistant) -> None:
    """Test that an occupied default-name suffix is skipped."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant",
        data={"name": "Home Assistant", "listen_port": 8060},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant 2",
        data={"name": "Home Assistant 2", "listen_port": 8061},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"listen_port": 8062}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home Assistant 3"
    assert result["data"] == {"name": "Home Assistant 3", "listen_port": 8062}


async def test_flow_uses_first_unused_name_after_deletion(hass: HomeAssistant) -> None:
    """Test that a removed first entry name can be reused."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant 2",
        data={"name": "Home Assistant 2", "listen_port": 8062},
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"listen_port": 8060}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home Assistant"


async def test_flow_renamed_entry_name_remains_reserved(hass: HomeAssistant) -> None:
    """Test a renamed entry keeps its original server name reserved."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"listen_port": 8060}
    )
    entry = result["result"]
    hass.config_entries.async_update_entry(entry, title="Renamed")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"listen_port": 8061}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home Assistant 2"
    assert result["data"] == {"name": "Home Assistant 2", "listen_port": 8061}


async def test_flow_import_keeps_name(hass: HomeAssistant) -> None:
    """Test that a name from YAML import is retained."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={"name": "YAML Roku", "listen_port": 8060},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "YAML Roku"
    assert result["data"] == {"name": "YAML Roku", "listen_port": 8060}


async def test_flow_import_aborts_duplicate_name(hass: HomeAssistant) -> None:
    """Test that a duplicate YAML-imported name is rejected."""
    MockConfigEntry(
        domain=DOMAIN,
        title="YAML Roku",
        data={"name": "YAML Roku", "listen_port": 8060},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={"name": "YAML Roku", "listen_port": 8061},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_flow_import_keeps_empty_name_and_aborts_duplicate(
    hass: HomeAssistant,
) -> None:
    """Test that an explicitly empty YAML name is retained and deduplicated."""
    import_data = {"name": "", "listen_port": 8060}
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data=import_data,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ""
    assert result["data"] == import_data

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data=import_data,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
