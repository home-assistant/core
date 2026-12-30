"""Tests for the EARN-E P1 Meter config flow."""

from dataclasses import replace
from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from earn_e_p1 import EarnEP1Device
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.earn_e_p1.const import CONF_SERIAL
from homeassistant.const import CONF_HOST, CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .conftest import (
    DHCP_DISCOVERY,
    DOMAIN,
    MOCK_FORMATTED_MAC,
    MOCK_HOST,
    MOCK_HOSTNAME,
    MOCK_MAC,
    MOCK_NEW_HOST,
    MOCK_SERIAL,
    ZEROCONF_DISCOVERY,
)

DISCOVER_PATH = "homeassistant.components.earn_e_p1.config_flow.discover"
VALIDATE_PATH = "homeassistant.components.earn_e_p1.config_flow.validate"


def _mock_device(
    host: str = MOCK_HOST, serial: str | None = MOCK_SERIAL
) -> EarnEP1Device:
    """Create a mock EarnEP1Device."""
    return EarnEP1Device(host=host, serial=serial)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_discovery_succeeds(hass: HomeAssistant) -> None:
    """Test user flow when auto-discovery finds a device with serial."""
    with patch(DISCOVER_PATH, return_value=[_mock_device()]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"EARN-E P1 ({MOCK_HOST})"
    assert result["data"] == {CONF_HOST: MOCK_HOST, CONF_SERIAL: MOCK_SERIAL}
    assert result["result"].unique_id == MOCK_SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_discovery_no_serial_validates(hass: HomeAssistant) -> None:
    """Test discovery without serial triggers validation on confirm."""
    with patch(DISCOVER_PATH, return_value=[_mock_device(serial=None)]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SERIAL] == MOCK_SERIAL
    assert result["result"].unique_id == MOCK_SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_discovery_no_serial_validate_fails(
    hass: HomeAssistant,
) -> None:
    """Test discovery without serial aborts when validation also fails."""
    with patch(DISCOVER_PATH, return_value=[_mock_device(serial=None)]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    with patch(VALIDATE_PATH, return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_discovery_no_serial_oserror(hass: HomeAssistant) -> None:
    """Test discovery without serial aborts on OSError during validation."""
    with patch(DISCOVER_PATH, return_value=[_mock_device(serial=None)]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    with patch(VALIDATE_PATH, side_effect=OSError("Address in use")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_discovery_no_serial_unexpected_error(
    hass: HomeAssistant,
) -> None:
    """Test discovery without serial aborts on unexpected error during validation."""
    with patch(DISCOVER_PATH, return_value=[_mock_device(serial=None)]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    with patch(VALIDATE_PATH, side_effect=RuntimeError("boom")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_discovery_timeout_shows_manual_form(
    hass: HomeAssistant,
) -> None:
    """Test user flow falls back to manual form when discovery times out.

    Then recovers.
    """
    with patch(DISCOVER_PATH, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"EARN-E P1 ({MOCK_HOST})"
    assert result["data"] == {CONF_HOST: MOCK_HOST, CONF_SERIAL: MOCK_SERIAL}
    assert result["result"].unique_id == MOCK_SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_manual_entry_validation_timeout_then_retry(hass: HomeAssistant) -> None:
    """Test manual entry: validation timeout shows error, retry succeeds."""
    with patch(DISCOVER_PATH, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    with patch(VALIDATE_PATH, return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (OSError("Address in use"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_manual_entry_validation_errors(
    hass: HomeAssistant, side_effect: Exception, error: str
) -> None:
    """Test manual entry errors show correct error, retry succeeds."""
    with patch(DISCOVER_PATH, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    with patch(VALIDATE_PATH, side_effect=side_effect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_manual_entry_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test manual entry aborts when device is already configured."""
    with patch(DISCOVER_PATH, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_confirm_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test discovery confirm aborts when device is already configured."""
    with patch(DISCOVER_PATH, return_value=[_mock_device()]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_discover_uses_shared_listener(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_listener: MagicMock,
) -> None:
    """Test _async_discover uses shared listener when available."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_listener.discover = AsyncMock(
        return_value=[_mock_device(host="192.168.1.200", serial="E9999999999999999")]
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    mock_listener.discover.assert_called_once()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_discover_without_shared_listener(hass: HomeAssistant) -> None:
    """Test _async_discover uses library discover when no shared listener."""
    with patch(DISCOVER_PATH, return_value=[_mock_device()]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_discover_without_shared_listener_oserror(hass: HomeAssistant) -> None:
    """Test _async_discover falls back to manual form on OSError, then succeeds."""
    with patch(DISCOVER_PATH, side_effect=OSError("Address in use")):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_validate_uses_shared_listener(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_listener: MagicMock,
) -> None:
    """Test _async_validate_host uses shared listener when available."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    other_host = "192.168.1.200"
    other_serial = "E9999999999999999"
    mock_listener.discover = AsyncMock(return_value=[])
    mock_listener.validate = AsyncMock(
        return_value=_mock_device(host=other_host, serial=other_serial)
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: other_host}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == other_serial
    mock_listener.validate.assert_called_once()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_validate_without_shared_listener(hass: HomeAssistant) -> None:
    """Test _async_validate_host uses library validate when no shared listener."""
    with patch(DISCOVER_PATH, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["step_id"] == "user"

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: MOCK_HOST}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_dhcp_discovery_new_device(hass: HomeAssistant) -> None:
    """Test DHCP discovers a new device and creates a config entry."""
    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: MOCK_HOST,
        CONF_SERIAL: MOCK_SERIAL,
        CONF_MAC: MOCK_FORMATTED_MAC,
    }
    assert result["result"].unique_id == MOCK_SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_dhcp_discovery_updates_ip_by_serial(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test DHCP updates IP and merges MAC for entry matched by serial."""
    dhcp_info = DhcpServiceInfo(
        ip=MOCK_NEW_HOST,
        hostname=MOCK_HOSTNAME,
        macaddress=MOCK_MAC,
    )

    with patch(VALIDATE_PATH, return_value=_mock_device(host=MOCK_NEW_HOST)):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=dhcp_info,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == MOCK_NEW_HOST
    assert mock_config_entry.data[CONF_MAC] == MOCK_FORMATTED_MAC
    assert mock_config_entry.title == f"EARN-E P1 ({MOCK_NEW_HOST})"


@pytest.mark.parametrize(
    ("validate_mock", "reason"),
    [
        ({"return_value": None}, "cannot_connect"),
        ({"side_effect": OSError("no socket")}, "cannot_connect"),
        ({"side_effect": RuntimeError("boom")}, "unknown"),
    ],
    ids=["timeout", "oserror", "unexpected_error"],
)
async def test_dhcp_discovery_validate_failures(
    hass: HomeAssistant, validate_mock: dict[str, Any], reason: str
) -> None:
    """Test DHCP validation failures abort with the expected reason."""
    with patch(VALIDATE_PATH, **validate_mock):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=DHCP_DISCOVERY,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize("mock_config_entry", [{CONF_MAC: MOCK_MAC}], indirect=True)
async def test_dhcp_discovery_updates_ip_by_mac(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test DHCP fast path: MAC-known entry updates IP without calling validate."""
    dhcp_info = DhcpServiceInfo(
        ip=MOCK_NEW_HOST,
        hostname=MOCK_HOSTNAME,
        macaddress=MOCK_MAC,
    )

    with patch(VALIDATE_PATH) as mock_validate:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_DHCP},
            data=dhcp_info,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == MOCK_NEW_HOST
    assert mock_config_entry.data[CONF_MAC] == MOCK_FORMATTED_MAC
    assert mock_config_entry.title == f"EARN-E P1 ({MOCK_NEW_HOST})"
    mock_validate.assert_not_called()


@pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        pytest.param(config_entries.SOURCE_DHCP, DHCP_DISCOVERY, id="dhcp"),
        pytest.param(config_entries.SOURCE_ZEROCONF, ZEROCONF_DISCOVERY, id="zeroconf"),
    ],
)
async def test_discovery_aborts_for_ignored_entry(
    hass: HomeAssistant,
    source: str,
    discovery_info: DhcpServiceInfo | ZeroconfServiceInfo,
) -> None:
    """Test discovery does not re-offer a device the user ignored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        unique_id=MOCK_SERIAL,
        data={},
    )
    entry.add_to_hass(hass)

    with patch(VALIDATE_PATH, return_value=_mock_device()):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=discovery_info
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_zeroconf_discovery_new_device(hass: HomeAssistant) -> None:
    """Test zeroconf validates the host and creates an entry from the TXT serial."""
    with patch(VALIDATE_PATH, return_value=_mock_device()) as mock_validate:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=ZEROCONF_DISCOVERY,
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "discovery_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"EARN-E P1 ({MOCK_HOST})"
    assert result["data"] == {
        CONF_HOST: MOCK_HOST,
        CONF_SERIAL: MOCK_SERIAL,
        CONF_MAC: MOCK_FORMATTED_MAC,
    }
    assert result["result"].unique_id == MOCK_SERIAL
    mock_validate.assert_called_once()
    assert mock_validate.call_args.args[0] == MOCK_HOST


@pytest.mark.parametrize(
    ("validate_mock", "reason"),
    [
        ({"return_value": None}, "cannot_connect"),
        ({"side_effect": OSError("no socket")}, "cannot_connect"),
        ({"side_effect": RuntimeError("boom")}, "unknown"),
    ],
    ids=["timeout", "oserror", "unexpected_error"],
)
async def test_zeroconf_discovery_validate_failures(
    hass: HomeAssistant, validate_mock: dict[str, Any], reason: str
) -> None:
    """Test zeroconf validation failures abort with the expected reason."""
    with patch(VALIDATE_PATH, **validate_mock):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=ZEROCONF_DISCOVERY,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_setup_entry")
async def test_zeroconf_discovery_dual_stack(hass: HomeAssistant) -> None:
    """Test zeroconf uses the IPv4 address when IPv6 is reported first."""
    ipv6 = ip_address("2001:db8::1")
    with patch(VALIDATE_PATH, return_value=_mock_device()) as mock_validate:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=replace(
                ZEROCONF_DISCOVERY,
                ip_address=ipv6,
                ip_addresses=[ipv6, ip_address(MOCK_HOST)],
            ),
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "discovery_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == MOCK_HOST
    assert result["result"].unique_id == MOCK_SERIAL
    assert mock_validate.call_args.args[0] == MOCK_HOST


async def test_zeroconf_discovery_updates_host(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test zeroconf updates host, MAC and title of the entry matched by serial."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=replace(
            ZEROCONF_DISCOVERY,
            ip_address=ip_address(MOCK_NEW_HOST),
            ip_addresses=[ip_address(MOCK_NEW_HOST)],
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == MOCK_NEW_HOST
    assert mock_config_entry.data[CONF_MAC] == MOCK_FORMATTED_MAC
    assert mock_config_entry.title == f"EARN-E P1 ({MOCK_NEW_HOST})"


async def test_zeroconf_discovery_ipv6(hass: HomeAssistant) -> None:
    """Test zeroconf aborts when only IPv6 addresses are announced."""
    ipv6 = ip_address("2001:db8::1")
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=replace(ZEROCONF_DISCOVERY, ip_address=ipv6, ip_addresses=[ipv6]),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ipv4_address"


@pytest.mark.parametrize(
    "mock_config_entry", [{CONF_MAC: MOCK_FORMATTED_MAC}], indirect=True
)
@pytest.mark.parametrize(
    "title",
    [
        pytest.param(f"EARN-E P1 ({MOCK_HOST})", id="default_title"),
        pytest.param("Meter cupboard", id="renamed"),
    ],
)
@pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        pytest.param(config_entries.SOURCE_DHCP, DHCP_DISCOVERY, id="dhcp"),
        pytest.param(config_entries.SOURCE_ZEROCONF, ZEROCONF_DISCOVERY, id="zeroconf"),
    ],
)
async def test_rediscovery_leaves_entry_unchanged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    title: str,
    source: str,
    discovery_info: DhcpServiceInfo | ZeroconfServiceInfo,
) -> None:
    """Test rediscovery on the same host neither changes nor reloads the entry.

    The entry holds the MAC as DHCP discovery stores it, which zeroconf must
    match although the TXT serial is uppercase without colons.
    """
    hass.config_entries.async_update_entry(mock_config_entry, title=title)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=discovery_info
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.title == title
    mock_reload.assert_not_called()
