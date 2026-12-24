"""Test the Fronius config flow."""

from unittest.mock import Mock, patch

from fronius_solarapi import FroniusError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant import config_entries
from homeassistant.components.fronius.const import DOMAIN
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import mock_responses


@pytest.fixture(autouse=True)
def no_setup():
    """Disable setting up the whole integration in config_flow tests."""
    with patch(
        "homeassistant.components.fronius.async_setup_entry",
        return_value=None,
    ):
        yield


LOGGER_UID = "123.4567"
# only the fields the config flow reads
INVERTER_INFO_RETURN_VALUE = Mock(data={"1": Mock(unique_id="1234567")})
LOGGER_INFO_RETURN_VALUE = Mock(data=Mock(unique_id=LOGGER_UID))
MOCK_DHCP_DATA = DhcpServiceInfo(
    hostname="fronius",
    ip="10.2.3.4",
    macaddress="0003ac112233",
)


async def assert_finish_flow_with_logger(hass: HomeAssistant, flow_id: str) -> None:
    """Assert finishing the flow with a logger device."""
    with patch(
        "fronius_solarapi.FroniusSolarApi.logger_info",
        return_value=LOGGER_INFO_RETURN_VALUE,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow_id,
            {
                "host": "10.9.8.1",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SolarNet Datalogger at 10.9.8.1"
    assert result["data"] == {
        "host": "10.9.8.1",
        "is_logger": True,
        "modbus_port": 502,
        "auto_revert_power_limit": False,
    }
    assert result["result"].unique_id == "123.4567"


async def assert_abort_flow_with_logger(
    hass: HomeAssistant, flow_id: str, reason: str
) -> config_entries.ConfigFlowResult:
    """Assert the flow was aborted when a logger device responded."""
    with patch(
        "fronius_solarapi.FroniusSolarApi.logger_info",
        return_value=LOGGER_INFO_RETURN_VALUE,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow_id,
            {
                "host": "10.9.8.1",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    return result


async def test_form_with_logger(hass: HomeAssistant) -> None:
    """Test the basic flow with a logger device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]
    await assert_finish_flow_with_logger(hass, result["flow_id"])


async def test_form_with_inverter(hass: HomeAssistant) -> None:
    """Test the basic flow with a Gen24 device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    with (
        patch(
            "fronius_solarapi.FroniusSolarApi.logger_info",
            side_effect=FroniusError,
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.inverter_info",
            return_value=INVERTER_INFO_RETURN_VALUE,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "10.9.1.1",
                "modbus_port": 1502,
                "auto_revert_power_limit": True,
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "SolarNet Inverter at 10.9.1.1"
    assert result2["data"] == {
        "host": "10.9.1.1",
        "is_logger": False,
        "modbus_port": 1502,
        "auto_revert_power_limit": True,
    }
    assert result2["result"].unique_id == "1234567"


@pytest.mark.parametrize(
    "inverter_side_effect",
    [
        FroniusError,
        None,  # raises StopIteration through INVERTER_INFO_NONE
    ],
)
async def test_form_cannot_connect(
    hass: HomeAssistant, inverter_side_effect: type[FroniusError] | None
) -> None:
    """Test we handle cannot connect error."""
    INVERTER_INFO_NONE = Mock(data={})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with (
        patch(
            "fronius_solarapi.FroniusSolarApi.logger_info",
            side_effect=FroniusError,
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.inverter_info",
            side_effect=inverter_side_effect,
            return_value=INVERTER_INFO_NONE,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}
    await assert_finish_flow_with_logger(hass, result2["flow_id"])


async def test_form_unexpected(hass: HomeAssistant) -> None:
    """Test we handle unexpected error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "fronius_solarapi.FroniusSolarApi.logger_info",
        side_effect=KeyError,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}
    await assert_finish_flow_with_logger(hass, result2["flow_id"])


async def test_form_already_existing(hass: HomeAssistant) -> None:
    """Test existing entry."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=LOGGER_UID,
        data={CONF_HOST: "10.9.8.1", "is_logger": True},
    ).add_to_hass(hass)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await assert_abort_flow_with_logger(
        hass, result["flow_id"], reason="already_configured"
    )


async def test_config_flow_already_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test existing entry doesn't get updated by config flow."""
    old_host = "http://10.1.0.1"
    new_host = "http://10.1.0.2"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123.4567890",  # has to match mocked logger unique_id
        data={
            CONF_HOST: old_host,
            "is_logger": True,
        },
    )
    entry.add_to_hass(hass)
    mock_responses(aioclient_mock, host=old_host)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_responses(aioclient_mock, host=new_host)
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": new_host,
        },
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {
        "host": old_host,  # not updated from config flow - only from reconfigure flow
        "is_logger": True,
        "modbus_port": 502,  # added by migration
        "auto_revert_power_limit": False,  # added by migration
    }


async def test_dhcp(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test starting a flow from discovery."""
    with (
        patch("homeassistant.components.fronius.config_flow.DHCP_REQUEST_DELAY", 0),
        patch(
            "fronius_solarapi.FroniusSolarApi.logger_info",
            return_value=LOGGER_INFO_RETURN_VALUE,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=MOCK_DHCP_DATA
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_discovery"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"SolarNet Datalogger at {MOCK_DHCP_DATA.ip}"
    assert result["data"] == {
        "host": MOCK_DHCP_DATA.ip,
        "is_logger": True,
        "modbus_port": 502,
        "auto_revert_power_limit": False,
    }
    assert result["result"].unique_id == "123.4567"


@pytest.mark.parametrize(
    ("configured_host", "discovery_info"),
    [
        pytest.param(MOCK_DHCP_DATA.ip, MOCK_DHCP_DATA, id="bare_ip"),
        pytest.param(f"http://{MOCK_DHCP_DATA.ip}", MOCK_DHCP_DATA, id="http_url"),
        pytest.param(f"https://{MOCK_DHCP_DATA.ip}", MOCK_DHCP_DATA, id="https_url"),
        pytest.param(
            f"HTTP://{MOCK_DHCP_DATA.ip}", MOCK_DHCP_DATA, id="uppercase_scheme"
        ),
        pytest.param(f"{MOCK_DHCP_DATA.ip}:80", MOCK_DHCP_DATA, id="host_with_port"),
        pytest.param(
            f"http://{MOCK_DHCP_DATA.ip}:80/", MOCK_DHCP_DATA, id="url_with_port"
        ),
        pytest.param("http://fronius/solar_api/", MOCK_DHCP_DATA, id="url_with_path"),
        pytest.param(
            "FRONIUS-symo",
            DhcpServiceInfo(
                hostname="Fronius-Symo", ip="10.2.3.5", macaddress="0003ac112233"
            ),
            id="hostname_different_case",
        ),
    ],
)
async def test_dhcp_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    configured_host: str,
    discovery_info: DhcpServiceInfo,
) -> None:
    """Test discovery of an already configured device aborts before probing it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123.4567890",
        data={
            CONF_HOST: configured_host,
            "is_logger": True,
        },
    )
    entry.add_to_hass(hass)

    # a missed match would also hit the 60 s DHCP_REQUEST_DELAY before validate_host
    with patch(
        "homeassistant.components.fronius.config_flow.validate_host"
    ) as mock_validate_host:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=discovery_info
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_validate_host.assert_not_called()
    assert aioclient_mock.call_count == 0


async def test_dhcp_invalid(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test starting a flow from discovery."""
    with (
        patch("homeassistant.components.fronius.config_flow.DHCP_REQUEST_DELAY", 0),
        patch(
            "fronius_solarapi.FroniusSolarApi.logger_info",
            side_effect=FroniusError,
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.inverter_info",
            side_effect=FroniusError,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=MOCK_DHCP_DATA
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_host"


async def test_reconfigure(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry."""
    old_host = "http://10.1.0.1"
    new_host = "http://10.1.0.2"
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=3,
        unique_id="1234567",
        data={
            CONF_HOST: old_host,
            "is_logger": True,
            "modbus_port": 502,
            "auto_revert_power_limit": False,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with (
        patch(
            "fronius_solarapi.FroniusSolarApi.logger_info",
            side_effect=FroniusError,
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.inverter_info",
            return_value=INVERTER_INFO_RETURN_VALUE,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                "host": new_host,
                "modbus_port": 1502,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        "host": new_host,
        "is_logger": False,
        "modbus_port": 1502,
        "auto_revert_power_limit": False,
    }


async def test_reconfigure_cannot_connect(hass: HomeAssistant) -> None:
    """Test we handle cannot connect error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=3,
        unique_id=LOGGER_UID,
        data={
            CONF_HOST: "10.1.2.3",
            "is_logger": True,
            "modbus_port": 502,
            "auto_revert_power_limit": False,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with (
        patch(
            "fronius_solarapi.FroniusSolarApi.logger_info",
            side_effect=FroniusError,
        ),
        patch(
            "fronius_solarapi.FroniusSolarApi.inverter_info",
            side_effect=FroniusError,
        ),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    await assert_abort_flow_with_logger(
        hass, result2["flow_id"], reason="reconfigure_successful"
    )


async def test_reconfigure_unexpected(hass: HomeAssistant) -> None:
    """Test we handle unexpected error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=3,
        unique_id=LOGGER_UID,
        data={
            CONF_HOST: "10.1.2.3",
            "is_logger": True,
            "modbus_port": 502,
            "auto_revert_power_limit": False,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with patch(
        "fronius_solarapi.FroniusSolarApi.logger_info",
        side_effect=KeyError,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": "1.1.1.1",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    await assert_abort_flow_with_logger(
        hass, result2["flow_id"], reason="reconfigure_successful"
    )


async def test_reconfigure_to_different_device(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry to a different device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=3,
        unique_id="999.9999999",
        data={
            CONF_HOST: "10.1.2.3",
            "is_logger": True,
            "modbus_port": 502,
            "auto_revert_power_limit": False,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    await assert_abort_flow_with_logger(
        hass, result["flow_id"], reason="unique_id_mismatch"
    )
