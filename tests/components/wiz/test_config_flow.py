"""Test the WiZ Platform config flow."""

from typing import Any
from unittest.mock import AsyncMock, patch

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pywizlight.exceptions import WizLightConnectionError, WizLightTimeOutError

from homeassistant import config_entries
from homeassistant.components import wiz
from homeassistant.components.wiz.const import CONF_SIGNING_KEY, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE, CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import (
    FAKE_DIMMABLE_BULB,
    FAKE_EXTENDED_WHITE_RANGE,
    FAKE_IP,
    FAKE_MAC,
    FAKE_RGBW_BULB,
    FAKE_RGBWW_BULB,
    FAKE_SIGNING_KEY,
    FAKE_SOCKET,
    TEST_CONNECTION,
    TEST_SYSTEM_INFO,
    _mocked_wizlight,
    _patch_discovery,
    _patch_wizlight,
    async_setup_integration,
)

DHCP_DISCOVERY = DhcpServiceInfo(
    hostname="wiz_abcabc",
    ip=FAKE_IP,
    macaddress=FAKE_MAC,
)


INTEGRATION_DISCOVERY = {
    "ip_address": FAKE_IP,
    "mac_address": FAKE_MAC,
}

EXPORT_URL = (
    "https://wiz-s3-local-integration-prd-artifacts.s3.eu-west-1.amazonaws.com/"
    "home.json?X-Amz-Expires=900&X-Amz-Signature=abc%2Bdef"
)
EXPORT = {
    "name": "Home",
    "udp_signing_key": FAKE_SIGNING_KEY,
    "devices": [{"mac_address": FAKE_MAC}],
}


async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form."""
    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    # Patch functions
    with (
        _patch_wizlight(device=bulb),
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.wiz.async_setup", return_value=True
        ) as mock_setup,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            TEST_CONNECTION,
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "WiZ Dimmable White ABCABC"
    assert result2["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert result2["result"].unique_id == FAKE_MAC
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    bulb.async_close.assert_awaited_once()


async def test_user_flow_enters_dns_name(hass: HomeAssistant) -> None:
    """Test we reject dns names and want ips."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "ip.only"},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "no_ip"}

    with (
        _patch_wizlight(),
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.wiz.async_setup", return_value=True
        ) as mock_setup,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            TEST_CONNECTION,
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "WiZ Dimmable White ABCABC"
    assert result3["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "error_base"),
    [
        (WizLightTimeOutError, "bulb_time_out"),
        (WizLightConnectionError, "no_wiz_light"),
        (Exception, "unknown"),
        (ConnectionRefusedError, "cannot_connect"),
    ],
)
async def test_user_form_exceptions(
    hass: HomeAssistant, side_effect: type[Exception], error_base: str
) -> None:
    """Test all user exceptions in the flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    bulb.get_bulbtype = AsyncMock(side_effect=side_effect)

    with _patch_wizlight(device=bulb):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            TEST_CONNECTION,
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": error_base}
    bulb.async_close.assert_awaited_once()

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            TEST_CONNECTION,
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_form_updates_unique_id(hass: HomeAssistant) -> None:
    """Test a duplicate id aborts and updates existing entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TEST_SYSTEM_INFO["id"],
        data={CONF_HOST: "dummy"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with _patch_wizlight():
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            TEST_CONNECTION,
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == FAKE_IP


@pytest.mark.parametrize(
    ("source", "data"),
    [
        (config_entries.SOURCE_DHCP, DHCP_DISCOVERY),
        (config_entries.SOURCE_INTEGRATION_DISCOVERY, INTEGRATION_DISCOVERY),
    ],
)
async def test_discovered_by_dhcp_connection_fails(
    hass: HomeAssistant, source, data
) -> None:
    """Test we abort on connection failure."""
    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    bulb.get_bulbtype = AsyncMock(side_effect=WizLightTimeOutError)

    with _patch_wizlight(device=bulb):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    bulb.async_close.assert_awaited_once()


@pytest.mark.parametrize(
    ("source", "data", "bulb_type", "extended_white_range", "name"),
    [
        (
            config_entries.SOURCE_DHCP,
            DHCP_DISCOVERY,
            FAKE_DIMMABLE_BULB,
            FAKE_EXTENDED_WHITE_RANGE,
            "WiZ Dimmable White ABCABC",
        ),
        (
            config_entries.SOURCE_INTEGRATION_DISCOVERY,
            INTEGRATION_DISCOVERY,
            FAKE_DIMMABLE_BULB,
            FAKE_EXTENDED_WHITE_RANGE,
            "WiZ Dimmable White ABCABC",
        ),
        (
            config_entries.SOURCE_DHCP,
            DHCP_DISCOVERY,
            FAKE_RGBW_BULB,
            FAKE_EXTENDED_WHITE_RANGE,
            "WiZ RGBW Tunable ABCABC",
        ),
        (
            config_entries.SOURCE_INTEGRATION_DISCOVERY,
            INTEGRATION_DISCOVERY,
            FAKE_RGBW_BULB,
            FAKE_EXTENDED_WHITE_RANGE,
            "WiZ RGBW Tunable ABCABC",
        ),
        (
            config_entries.SOURCE_DHCP,
            DHCP_DISCOVERY,
            FAKE_RGBWW_BULB,
            FAKE_EXTENDED_WHITE_RANGE,
            "WiZ RGBWW Tunable ABCABC",
        ),
        (
            config_entries.SOURCE_INTEGRATION_DISCOVERY,
            INTEGRATION_DISCOVERY,
            FAKE_RGBWW_BULB,
            FAKE_EXTENDED_WHITE_RANGE,
            "WiZ RGBWW Tunable ABCABC",
        ),
        (
            config_entries.SOURCE_DHCP,
            DHCP_DISCOVERY,
            FAKE_SOCKET,
            None,
            "WiZ Socket ABCABC",
        ),
        (
            config_entries.SOURCE_INTEGRATION_DISCOVERY,
            INTEGRATION_DISCOVERY,
            FAKE_SOCKET,
            None,
            "WiZ Socket ABCABC",
        ),
    ],
)
async def test_discovered_by_dhcp_or_integration_discovery(
    hass: HomeAssistant, source, data, bulb_type, extended_white_range, name
) -> None:
    """Test we can configure when discovered from dhcp or discovery."""
    bulb = _mocked_wizlight(None, extended_white_range, bulb_type)

    with _patch_wizlight(device=bulb):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    bulb.async_close.assert_awaited_once()

    bulb.async_close.reset_mock()

    with (
        _patch_wizlight(device=bulb),
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.wiz.async_setup", return_value=True
        ) as mock_setup,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == name
    assert result2["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert result2["result"].unique_id == FAKE_MAC
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    bulb.async_close.assert_awaited_once()


@pytest.mark.parametrize(
    ("source", "data"),
    [
        (config_entries.SOURCE_DHCP, DHCP_DISCOVERY),
        (config_entries.SOURCE_INTEGRATION_DISCOVERY, INTEGRATION_DISCOVERY),
    ],
)
async def test_discovered_by_dhcp_or_integration_discovery_updates_host(
    hass: HomeAssistant, source, data
) -> None:
    """Test dhcp or discovery updates existing host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TEST_SYSTEM_INFO["id"],
        data={CONF_HOST: "dummy"},
    )
    entry.add_to_hass(hass)

    with _patch_wizlight():
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == FAKE_IP


@pytest.mark.parametrize(
    ("source", "data"),
    [
        (config_entries.SOURCE_DHCP, DHCP_DISCOVERY),
        (config_entries.SOURCE_INTEGRATION_DISCOVERY, INTEGRATION_DISCOVERY),
    ],
)
async def test_discovered_by_dhcp_or_integration_discovery_avoid_waiting_for_retry(
    hass: HomeAssistant, source, data
) -> None:
    """Test dhcp or discovery kicks off setup when in retry."""
    bulb = _mocked_wizlight(None, None, FAKE_SOCKET)
    bulb.getMac = AsyncMock(side_effect=OSError)
    _, entry = await async_setup_integration(hass, wizlight=bulb)
    assert entry.data[CONF_HOST] == FAKE_IP
    assert entry.state is ConfigEntryState.SETUP_RETRY
    bulb.getMac = AsyncMock(return_value=FAKE_MAC)

    with _patch_wizlight():
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_via_discovery(hass: HomeAssistant) -> None:
    """Test setting up via discovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    with _patch_discovery():
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pick_device"
    assert not result2["errors"]

    # test we can try again
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    with _patch_discovery():
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pick_device"
    assert not result2["errors"]

    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)

    with (
        _patch_wizlight(device=bulb),
        patch(
            "homeassistant.components.wiz.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.wiz.async_setup_entry", return_value=None
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_DEVICE: FAKE_MAC},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "WiZ Dimmable White ABCABC"
    assert result3["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert result3["result"].unique_id == FAKE_MAC
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    bulb.async_close.assert_awaited_once()

    # ignore configured devices
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    with _patch_discovery():
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "no_devices_found"


async def test_setup_via_discovery_cannot_connect(hass: HomeAssistant) -> None:
    """Test setting up via discovery and we fail to connect to the discovered device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    with _patch_discovery():
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pick_device"
    assert not result2["errors"]

    with (
        patch(
            "homeassistant.components.wiz.wizlight.getBulbConfig",
            side_effect=WizLightTimeOutError,
        ),
        _patch_discovery(),
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_DEVICE: FAKE_MAC},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "cannot_connect"


async def test_setup_via_discovery_exception_finds_nothing(hass: HomeAssistant) -> None:
    """Test we do not find anything if discovery throws."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    with patch(
        "homeassistant.components.wiz.discovery.find_wizlights",
        side_effect=OSError,
    ):
        result2 = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "no_devices_found"


async def test_discovery_with_firmware_update(hass: HomeAssistant) -> None:
    """Test we recheck the device between discovery and entry creation."""
    with _patch_wizlight(
        device=None,
        extended_white_range=FAKE_EXTENDED_WHITE_RANGE,
        bulb_type=FAKE_RGBW_BULB,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
            data=INTEGRATION_DISCOVERY,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    # In between discovery and when the user clicks to set it up the firmware
    # updates and we now can see its really RGBWW not RGBW since the older
    # firmwares did not tell us how many white channels exist

    with (
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.wiz.async_setup", return_value=True
        ) as mock_setup,
        _patch_wizlight(
            device=None,
            extended_white_range=FAKE_EXTENDED_WHITE_RANGE,
            bulb_type=FAKE_RGBWW_BULB,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "WiZ RGBWW Tunable ABCABC"
    assert result2["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert result2["result"].unique_id == FAKE_MAC
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("source", "data"),
    [
        (config_entries.SOURCE_DHCP, DHCP_DISCOVERY),
        (config_entries.SOURCE_INTEGRATION_DISCOVERY, INTEGRATION_DISCOVERY),
    ],
)
async def test_discovered_during_onboarding(hass: HomeAssistant, source, data) -> None:
    """Test dhcp or discovery during onboarding creates the config entry."""
    with (
        _patch_wizlight(),
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.wiz.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.onboarding.async_is_onboarded", return_value=False
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "WiZ Dimmable White ABCABC"
    assert result["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert result["result"].unique_id == FAKE_MAC
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


async def test_flow_replace_ignored_device(hass: HomeAssistant) -> None:
    """Test we can replace an ignored device via discovery."""
    # Add ignored entry to simulate previously ignored device
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=FAKE_MAC,
        source=config_entries.SOURCE_IGNORE,
    )
    entry.add_to_hass(hass)
    # Patch discovery to find the same ignored device
    with _patch_discovery(), _patch_wizlight():
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"
    # Proceed with selecting the device — previously ignored
    with (
        _patch_wizlight(),
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.wiz.async_setup",
            return_value=True,
        ) as mock_setup,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_DEVICE: FAKE_MAC}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "WiZ Dimmable White ABCABC"
    assert result["data"] == {
        CONF_HOST: "1.1.1.1",
    }
    assert result["result"].unique_id == FAKE_MAC
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reconfigure_flow(hass: HomeAssistant) -> None:
    """Test reconfiguring the bulb IP address."""
    entry = MockConfigEntry(domain=DOMAIN, data=TEST_CONNECTION, unique_id=FAKE_MAC)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.2"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: "1.1.1.2"}


async def test_reconfigure_flow_loaded_entry(hass: HomeAssistant) -> None:
    """Test reconfiguring a loaded entry reloads it once."""
    bulb, entry = await async_setup_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    # The startup discovery would otherwise revert the reconfigured host
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await entry.start_reconfigure_flow(hass)

    with (
        _patch_discovery(),
        _patch_wizlight(device=bulb),
        patch(
            "homeassistant.components.wiz.async_setup_entry",
            wraps=wiz.async_setup_entry,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.2"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: "1.1.1.2"}
    assert entry.state is ConfigEntryState.LOADED
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("host", "side_effect", "error_base"),
    [
        pytest.param("ip.only", None, "no_ip", id="no_ip"),
        pytest.param("1.1.1.2", WizLightTimeOutError, "bulb_time_out", id="timeout"),
        pytest.param(
            "1.1.1.2", WizLightConnectionError, "no_wiz_light", id="no_wiz_light"
        ),
        pytest.param("1.1.1.2", Exception, "unknown", id="unknown"),
        pytest.param(
            "1.1.1.2", ConnectionRefusedError, "cannot_connect", id="cannot_connect"
        ),
    ],
)
async def test_reconfigure_flow_errors(
    hass: HomeAssistant,
    host: str,
    side_effect: type[Exception] | None,
    error_base: str,
) -> None:
    """Test reconfigure flow errors and recovery."""
    entry = MockConfigEntry(domain=DOMAIN, data=TEST_CONNECTION, unique_id=FAKE_MAC)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    bulb.get_bulbtype = AsyncMock(side_effect=side_effect)
    with _patch_wizlight(device=bulb):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error_base}

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.2"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: "1.1.1.2"}


async def test_reconfigure_flow_unique_id_mismatch(hass: HomeAssistant) -> None:
    """Test reconfigure flow aborts when pointed at a different bulb."""
    entry = MockConfigEntry(domain=DOMAIN, data=TEST_CONNECTION, unique_id=FAKE_MAC)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    bulb.getMac = AsyncMock(return_value="defdefdefdef")
    with _patch_wizlight(device=bulb):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.1.1.2"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data == TEST_CONNECTION


async def test_user_flow_with_signing_key(hass: HomeAssistant) -> None:
    """Test the user flow stores the signing key and uses it to connect."""
    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "homeassistant.components.wiz.config_flow.wizlight", return_value=bulb
        ) as mock_wizlight,
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: f" {FAKE_SIGNING_KEY} "},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
    assert result["result"].unique_id == FAKE_MAC
    mock_wizlight.assert_called_once_with(FAKE_IP, signing_key=FAKE_SIGNING_KEY)


async def test_user_flow_invalid_signing_key(hass: HomeAssistant) -> None:
    """Test the user flow rejects a signing key that is not hexadecimal."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: "not hex"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SIGNING_KEY: "invalid_signing_key"}

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}


async def test_pick_device_with_signing_key(hass: HomeAssistant) -> None:
    """Test the signing key entered in the user step is used for the picked device."""
    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with _patch_discovery():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_device"

    with (
        patch(
            "homeassistant.components.wiz.config_flow.wizlight", return_value=bulb
        ) as mock_wizlight,
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: FAKE_MAC}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
    assert result["result"].unique_id == FAKE_MAC
    mock_wizlight.assert_called_once_with(FAKE_IP, signing_key=FAKE_SIGNING_KEY)


@pytest.mark.parametrize(
    ("entry_data", "user_input", "expected_data"),
    [
        pytest.param(
            TEST_CONNECTION,
            {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY},
            {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY},
            id="add_signing_key",
        ),
        pytest.param(
            TEST_CONNECTION,
            {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: EXPORT_URL},
            {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY},
            id="add_signing_key_from_export_link",
        ),
        pytest.param(
            {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY},
            {CONF_HOST: FAKE_IP},
            {CONF_HOST: FAKE_IP},
            id="remove_signing_key",
        ),
    ],
)
async def test_reconfigure_flow_signing_key(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry_data: dict[str, str],
    user_input: dict[str, str],
    expected_data: dict[str, str],
) -> None:
    """Test adding and removing the signing key with the reconfigure flow."""
    aioclient_mock.get(EXPORT_URL, json=EXPORT)
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data, unique_id=FAKE_MAC)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == expected_data


async def test_reconfigure_flow_invalid_signing_key(hass: HomeAssistant) -> None:
    """Test the reconfigure flow rejects a signing key that is not hexadecimal."""
    entry = MockConfigEntry(domain=DOMAIN, data=TEST_CONNECTION, unique_id=FAKE_MAC)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: "not hex"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {CONF_SIGNING_KEY: "invalid_signing_key"}
    assert entry.data == TEST_CONNECTION

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}


async def test_user_flow_with_export_link(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the user flow reads the signing key from the WiZ app export link."""
    aioclient_mock.get(EXPORT_URL, json=EXPORT)
    bulb = _mocked_wizlight(None, None, FAKE_DIMMABLE_BULB)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "homeassistant.components.wiz.config_flow.wizlight", return_value=bulb
        ) as mock_wizlight,
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: EXPORT_URL}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
    assert result["result"].unique_id == FAKE_MAC
    mock_wizlight.assert_called_once_with(FAKE_IP, signing_key=FAKE_SIGNING_KEY)
    assert len(aioclient_mock.mock_calls) == 1


@pytest.mark.parametrize(
    ("url", "response", "error"),
    [
        pytest.param(
            "https://example.com/home.json",
            {"json": EXPORT},
            "invalid_export_url",
            id="other_host",
        ),
        pytest.param(
            EXPORT_URL.replace("https", "http", 1),
            {"json": EXPORT},
            "invalid_export_url",
            id="not_https",
        ),
        pytest.param(EXPORT_URL, {"status": 403}, "cannot_fetch_export", id="expired"),
        pytest.param(
            EXPORT_URL, {"exc": ClientError}, "cannot_fetch_export", id="client_error"
        ),
        pytest.param(
            EXPORT_URL, {"exc": TimeoutError}, "cannot_fetch_export", id="timeout"
        ),
        pytest.param(
            EXPORT_URL, {"text": "not json"}, "cannot_fetch_export", id="not_json"
        ),
        pytest.param(
            EXPORT_URL, {"json": ["not", "a", "dict"]}, "invalid_export", id="not_dict"
        ),
        pytest.param(
            EXPORT_URL, {"json": {"name": "Home"}}, "invalid_export", id="missing_key"
        ),
        pytest.param(
            EXPORT_URL,
            {"json": {"udp_signing_key": "not hex"}},
            "invalid_signing_key",
            id="key_not_hex",
        ),
    ],
)
async def test_user_flow_export_link_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    url: str,
    response: dict[str, Any],
    error: str,
) -> None:
    """Test the user flow errors for a WiZ app export link and recovery."""
    aioclient_mock.get(url, **response)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: url}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SIGNING_KEY: error}

    with (
        _patch_wizlight(),
        patch("homeassistant.components.wiz.async_setup_entry", return_value=None),
        patch("homeassistant.components.wiz.async_setup", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: FAKE_IP, CONF_SIGNING_KEY: FAKE_SIGNING_KEY}
