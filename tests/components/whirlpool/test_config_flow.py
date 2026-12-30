"""Test the Whirlpool Sixth Sense config flow."""

from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from whirlpool.auth import AccountLockedError
from whirlpool.backendselector import Brand, Region

from homeassistant import config_entries
from homeassistant.components.whirlpool.const import CONF_BRAND, DOMAIN
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_REGION, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

CONFIG_INPUT = {
    CONF_USERNAME: "test-username",
    CONF_PASSWORD: "test-password",
}

DHCP_DISCOVERY = DhcpServiceInfo(
    ip="192.168.1.100",
    hostname="oven_88_e7_12_1f_53_fc",
    macaddress="88e7121f53fc",
)


def assert_successful_user_flow(
    mock_whirlpool_setup_entry: MagicMock,
    result: ConfigFlowResult,
    region: str,
    brand: str,
) -> None:
    """Assert that the flow was successful."""
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test-username"
    assert result["data"] == {
        CONF_USERNAME: CONFIG_INPUT[CONF_USERNAME],
        CONF_PASSWORD: CONFIG_INPUT[CONF_PASSWORD],
        CONF_REGION: region,
        CONF_BRAND: brand,
    }
    assert result["result"].unique_id == CONFIG_INPUT[CONF_USERNAME]
    assert len(mock_whirlpool_setup_entry.mock_calls) == 1


def assert_user_form_keeps_input(
    result: ConfigFlowResult, region: str, brand: str
) -> None:
    """Assert that the user form suggests the submitted values, except the password."""
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_USERNAME) == "test-username"
    assert get_schema_suggested_value(schema, CONF_PASSWORD) is None
    assert get_schema_suggested_value(schema, CONF_REGION) == region
    assert get_schema_suggested_value(schema, CONF_BRAND) == brand


def assert_successful_reauth_flow(
    mock_entry: MockConfigEntry,
    result: ConfigFlowResult,
    region: str,
    brand: str,
) -> None:
    """Assert that the reauth flow was successful."""
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_entry.data == {
        CONF_USERNAME: CONFIG_INPUT[CONF_USERNAME],
        CONF_PASSWORD: "new-password",
        CONF_REGION: region[0],
        CONF_BRAND: brand[0],
    }


@pytest.fixture(name="mock_whirlpool_setup_entry")
def fixture_mock_whirlpool_setup_entry():
    """Set up async_setup_entry fixture."""
    with patch(
        "homeassistant.components.whirlpool.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


async def test_user_flow(
    hass: HomeAssistant,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_appliances_manager_api: MagicMock,
    mock_backend_selector_api: MagicMock,
    mock_whirlpool_setup_entry: MagicMock,
) -> None:
    """Test successful flow initialized by the user."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == config_entries.SOURCE_USER

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert_successful_user_flow(mock_whirlpool_setup_entry, result, region[0], brand[0])
    mock_appliances_manager_api.return_value.connect.assert_awaited_once()
    mock_appliances_manager_api.return_value.disconnect.assert_awaited_once()
    mock_backend_selector_api.assert_called_once_with(brand[1], region[1])


async def test_user_flow_invalid_auth(
    hass: HomeAssistant,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_auth_api: MagicMock,
    mock_whirlpool_setup_entry: MagicMock,
) -> None:
    """Test invalid authentication in the flow initialized by the user."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_auth_api.return_value.is_access_token_valid.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert_user_form_keeps_input(result, region[0], brand[0])

    mock_auth_api.return_value.is_access_token_valid.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )
    assert_successful_user_flow(mock_whirlpool_setup_entry, result, region[0], brand[0])


@pytest.mark.parametrize(
    ("exception", "expected_error"),
    [
        (AccountLockedError, "account_locked"),
        (aiohttp.ClientConnectionError, "cannot_connect"),
        (TimeoutError, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_user_flow_auth_error(
    hass: HomeAssistant,
    exception: Exception,
    expected_error: str,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_auth_api: MagicMock,
    mock_whirlpool_setup_entry: MagicMock,
) -> None:
    """Test authentication exceptions in the flow initialized by the user."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_auth_api.return_value.do_auth.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        CONFIG_INPUT
        | {
            CONF_REGION: region[0],
            CONF_BRAND: brand[0],
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}
    assert_user_form_keeps_input(result, region[0], brand[0])

    # Test that it succeeds after the error is cleared
    mock_auth_api.return_value.do_auth.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert_successful_user_flow(mock_whirlpool_setup_entry, result, region[0], brand[0])


async def test_user_flow_connect_error(
    hass: HomeAssistant,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_appliances_manager_api: MagicMock,
    mock_whirlpool_setup_entry: MagicMock,
) -> None:
    """Test a failed connection in the flow initialized by the user."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_appliances_manager_api.return_value.connect.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert_user_form_keeps_input(result, region[0], brand[0])

    # Test that it succeeds if the connection is successful
    mock_appliances_manager_api.return_value.connect.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert_successful_user_flow(mock_whirlpool_setup_entry, result, region[0], brand[0])


async def test_already_configured(
    hass: HomeAssistant, region: tuple[str, Region], brand: tuple[str, Brand]
) -> None:
    """Test that configuring the integration twice with the same data fails."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]},
        unique_id="test-username",
    )
    mock_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == config_entries.SOURCE_USER

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    "appliance_type",
    [
        "aircons",
        "washers",
        "dryers",
        "ovens",
        "microwaves",
        "refrigerators",
        "unsupported_appliances",
    ],
)
async def test_no_appliances_flow(
    hass: HomeAssistant,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_appliances_manager_api: MagicMock,
    mock_whirlpool_setup_entry: MagicMock,
    appliance_type: str,
) -> None:
    """Test we get an error with no appliances."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == config_entries.SOURCE_USER

    original_appliances = getattr(
        mock_appliances_manager_api.return_value, appliance_type
    )
    mock_appliances_manager_api.return_value.aircons = []
    mock_appliances_manager_api.return_value.washers = []
    mock_appliances_manager_api.return_value.dryers = []
    mock_appliances_manager_api.return_value.ovens = []
    mock_appliances_manager_api.return_value.microwaves = []
    mock_appliances_manager_api.return_value.refrigerators = []
    mock_appliances_manager_api.return_value.unsupported_appliances = []
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_appliances"}
    assert_user_form_keeps_input(result, region[0], brand[0])

    # Test that it succeeds if appliances are found
    setattr(
        mock_appliances_manager_api.return_value, appliance_type, original_appliances
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert_successful_user_flow(mock_whirlpool_setup_entry, result, region[0], brand[0])


async def test_dhcp_flow(
    hass: HomeAssistant,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_whirlpool_setup_entry: MagicMock,
) -> None:
    """Test that DHCP discovery leads to the user step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=DHCP_DISCOVERY
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == config_entries.SOURCE_USER

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]}
    )

    assert_successful_user_flow(mock_whirlpool_setup_entry, result, region[0], brand[0])


async def test_dhcp_already_configured(hass: HomeAssistant) -> None:
    """Test that DHCP discovery aborts when an account is already configured."""
    MockConfigEntry(
        domain=DOMAIN, data=CONFIG_INPUT, unique_id="test-username"
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=DHCP_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_dhcp_already_in_progress(hass: HomeAssistant) -> None:
    """Test that discovering multiple appliances results in a single flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=DHCP_DISCOVERY
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DhcpServiceInfo(
            ip="192.168.1.101",
            hostname="washer_88_e7_12_aa_bb_cc",
            macaddress="88e712aabbcc",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.usefixtures("mock_whirlpool_setup_entry")
async def test_reauth_flow(
    hass: HomeAssistant, region: tuple[str, Region], brand: tuple[str, Brand]
) -> None:
    """Test a successful reauth flow."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]},
        unique_id="test-username",
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password", CONF_BRAND: brand[0]}
    )

    assert_successful_reauth_flow(mock_entry, result, region, brand)


@pytest.mark.usefixtures("mock_whirlpool_setup_entry")
async def test_reauth_flow_invalid_auth(
    hass: HomeAssistant,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_auth_api: MagicMock,
) -> None:
    """Test an authorization error reauth flow."""

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]},
        unique_id="test-username",
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    mock_auth_api.return_value.is_access_token_valid.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PASSWORD: "new-password", CONF_BRAND: brand[0]},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_BRAND) == brand[0]
    assert get_schema_suggested_value(schema, CONF_PASSWORD) is None

    # Test that it succeeds if the credentials are valid
    mock_auth_api.return_value.is_access_token_valid.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password", CONF_BRAND: brand[0]}
    )

    assert_successful_reauth_flow(mock_entry, result, region, brand)


@pytest.mark.usefixtures("mock_whirlpool_setup_entry")
@pytest.mark.parametrize(
    ("exception", "expected_error"),
    [
        (AccountLockedError, "account_locked"),
        (aiohttp.ClientConnectionError, "cannot_connect"),
        (TimeoutError, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_reauth_flow_auth_error(
    hass: HomeAssistant,
    exception: Exception,
    expected_error: str,
    region: tuple[str, Region],
    brand: tuple[str, Brand],
    mock_auth_api: MagicMock,
) -> None:
    """Test a connection error reauth flow."""

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_INPUT | {CONF_REGION: region[0], CONF_BRAND: brand[0]},
        unique_id="test-username",
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    mock_auth_api.return_value.do_auth.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password", CONF_BRAND: brand[0]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_BRAND) == brand[0]
    assert get_schema_suggested_value(schema, CONF_PASSWORD) is None

    # Test that it succeeds if the exception is cleared
    mock_auth_api.return_value.do_auth.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password", CONF_BRAND: brand[0]}
    )

    assert_successful_reauth_flow(mock_entry, result, region, brand)
