"""Test the Scrape config flow."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.wake_on_lan.const import (
    CONF_SECUREON_PASSWORD,
    DEFAULT_NAME,
    DOMAIN,
)
from homeassistant.const import CONF_BROADCAST_ADDRESS, CONF_BROADCAST_PORT, CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

from .conftest import DEFAULT_MAC


async def test_form(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MAC: DEFAULT_MAC,
            CONF_SECUREON_PASSWORD: "00:aa:22:bb:33:cc",
            CONF_BROADCAST_ADDRESS: "255.255.255.255",
            CONF_BROADCAST_PORT: 9,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["version"] == 1
    assert result["title"] == f"{DEFAULT_NAME} {DEFAULT_MAC.upper()}"
    assert result["options"] == {
        CONF_MAC: DEFAULT_MAC,
        CONF_SECUREON_PASSWORD: "00:aa:22:bb:33:cc",
        CONF_BROADCAST_ADDRESS: "255.255.255.255",
        CONF_BROADCAST_PORT: 9,
    }

    assert len(mock_setup_entry.mock_calls) == 1


async def test_options_flow(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Test options flow."""

    result = await hass.config_entries.options.async_init(loaded_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_SECUREON_PASSWORD: "ff:ee:dd:cc:bb:aa",
            CONF_BROADCAST_ADDRESS: "192.168.255.255",
            CONF_BROADCAST_PORT: 10,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MAC: DEFAULT_MAC,
        CONF_SECUREON_PASSWORD: "ff:ee:dd:cc:bb:aa",
        CONF_BROADCAST_ADDRESS: "192.168.255.255",
        CONF_BROADCAST_PORT: 10,
    }

    await hass.async_block_till_done()

    assert loaded_entry.options == {
        CONF_MAC: DEFAULT_MAC,
        CONF_SECUREON_PASSWORD: "ff:ee:dd:cc:bb:aa",
        CONF_BROADCAST_ADDRESS: "192.168.255.255",
        CONF_BROADCAST_PORT: 10,
    }

    # Check the entity was updated, no new entity was created
    assert len(hass.states.async_all()) == 1

    state = hass.states.get("button.wake_on_lan_00_01_02_03_04_05")
    assert state is not None


async def test_entry_already_exist(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """Test abort when entry already exist."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_MAC: DEFAULT_MAC,
            CONF_BROADCAST_ADDRESS: "255.255.255.255",
            CONF_BROADCAST_PORT: 9,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    "mac",
    [
        "00:01:02:03:04:05",
        "00-01-02-03-04-05",
        "000102030405",
        "0001.0203.0405",
        "  00:01:02:03:04:05  ",
        "00:01:02:03:04:AB",
    ],
)
async def test_form_mac_normalized(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mac: str
) -> None:
    """Test the MAC address is normalized."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MAC: mac}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_MAC] == dr.format_mac(mac.strip())
    assert result["title"] == f"{DEFAULT_NAME} {result['options'][CONF_MAC].upper()}"


@pytest.mark.parametrize(
    "mac",
    ["not-a-mac", "00:01:02:03:04", "00:01:02:03:04:05:06", "00:01:02:03:04:zz"],
)
async def test_form_invalid_mac(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mac: str
) -> None:
    """Test an invalid MAC address is rejected and the flow can be completed."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MAC: mac}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_mac_address"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MAC: DEFAULT_MAC}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {CONF_MAC: DEFAULT_MAC}


async def test_form_invalid_address(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test an invalid broadcast address is rejected."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MAC: DEFAULT_MAC, CONF_BROADCAST_ADDRESS: "300.1.1.1"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_address"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MAC: DEFAULT_MAC, CONF_BROADCAST_ADDRESS: " 192.168.1.255 "},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_BROADCAST_ADDRESS] == "192.168.1.255"


async def test_options_flow_keeps_hostname(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test an entry with a hostname as broadcast address can save options."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{DEFAULT_NAME} {DEFAULT_MAC}",
        options={CONF_MAC: DEFAULT_MAC, CONF_BROADCAST_ADDRESS: "wol.example.com"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_BROADCAST_ADDRESS: "wol.example.com",
            CONF_BROADCAST_PORT: 7,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_BROADCAST_ADDRESS] == "wol.example.com"
    assert entry.options[CONF_BROADCAST_PORT] == 7


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("192.168.1.255", True),
        ("fe80::1", True),
        ("wol.example.com", True),
        ("wol.example.com.", True),
        ("my-router", True),
        ("300.1.1.1", False),
        ("not an address", False),
        ("-bad.example.com", False),
        ("host_name", False),
    ],
)
async def test_form_destination_validation(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, value: str, valid: bool
) -> None:
    """Test broadcast address accepts IPs and hostnames only."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MAC: DEFAULT_MAC, CONF_BROADCAST_ADDRESS: value}
    )

    if not valid:
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "invalid_address"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_MAC: DEFAULT_MAC}
        )

    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
