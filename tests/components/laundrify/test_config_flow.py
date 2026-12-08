"""Test the laundrify config flow."""

from laundrify_aio import LaundrifyAPI, exceptions
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.laundrify.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_CODE, CONF_SOURCE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import VALID_ACCESS_TOKEN, VALID_AUTH_CODE, VALID_USER_INPUT


async def _assert_recovers(
    hass: HomeAssistant, laundrify_api_mock: LaundrifyAPI, flow_id: str
) -> None:
    """Clear the error and assert the flow creates an entry."""
    laundrify_api_mock.exchange_auth_code.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        flow_id, user_input=VALID_USER_INPUT
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=VALID_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == DOMAIN
    assert result["data"] == {
        CONF_ACCESS_TOKEN: VALID_ACCESS_TOKEN,
    }
    assert result["result"].unique_id == "1234"


async def test_form_invalid_format(
    hass: HomeAssistant, laundrify_api_mock: LaundrifyAPI
) -> None:
    """Test we handle invalid format."""
    laundrify_api_mock.exchange_auth_code.side_effect = exceptions.InvalidFormat

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data={CONF_CODE: "invalidFormat"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CODE: "invalid_format"}

    await _assert_recovers(hass, laundrify_api_mock, result["flow_id"])


async def test_form_invalid_auth(
    hass: HomeAssistant, laundrify_api_mock: LaundrifyAPI
) -> None:
    """Test we handle invalid auth."""
    laundrify_api_mock.exchange_auth_code.side_effect = exceptions.UnknownAuthCode
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data=VALID_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CODE: "invalid_auth"}

    await _assert_recovers(hass, laundrify_api_mock, result["flow_id"])


async def test_form_cannot_connect(
    hass: HomeAssistant, laundrify_api_mock: LaundrifyAPI
) -> None:
    """Test we handle cannot connect error."""
    laundrify_api_mock.exchange_auth_code.side_effect = (
        exceptions.ApiConnectionException
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data=VALID_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    await _assert_recovers(hass, laundrify_api_mock, result["flow_id"])


async def test_form_unkown_exception(
    hass: HomeAssistant, laundrify_api_mock: LaundrifyAPI
) -> None:
    """Test we handle all other errors."""
    laundrify_api_mock.exchange_auth_code.side_effect = Exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={CONF_SOURCE: SOURCE_USER},
        data=VALID_USER_INPUT,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}

    await _assert_recovers(hass, laundrify_api_mock, result["flow_id"])


async def test_step_reauth(
    hass: HomeAssistant,
    laundrify_config_entry: MockConfigEntry,
    laundrify_api_mock: LaundrifyAPI,
) -> None:
    """Test reauth stores the new access token."""
    laundrify_api_mock.exchange_auth_code.return_value = "newAccessToken"
    result = await laundrify_config_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=VALID_USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert laundrify_config_entry.data == {CONF_ACCESS_TOKEN: "newAccessToken"}


async def test_step_reauth_different_account(
    hass: HomeAssistant,
    laundrify_config_entry: MockConfigEntry,
    laundrify_api_mock: LaundrifyAPI,
) -> None:
    """Test reauth with an Auth Code of another account asks for another code."""
    laundrify_api_mock.exchange_auth_code.return_value = "otherAccessToken"
    laundrify_api_mock.get_account_id.return_value = 5678
    result = await laundrify_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=VALID_USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CODE: "wrong_account"}
    assert laundrify_config_entry.data == {CONF_ACCESS_TOKEN: VALID_ACCESS_TOKEN}

    laundrify_api_mock.exchange_auth_code.return_value = "newAccessToken"
    laundrify_api_mock.get_account_id.return_value = 1234
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=VALID_USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert laundrify_config_entry.data == {CONF_ACCESS_TOKEN: "newAccessToken"}


async def test_integration_already_exists(
    hass: HomeAssistant, laundrify_config_entry: MockConfigEntry
) -> None:
    """Test we only allow a single config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={CONF_SOURCE: SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_CODE: VALID_AUTH_CODE,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
