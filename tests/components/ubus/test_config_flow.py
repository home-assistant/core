"""Tests for the OpenWrt (ubus) config flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aioubus import (
    Capabilities,
    CapabilityReason,
    UbusAuthenticationError,
    UbusConnectionError,
    UbusError,
    UbusResponseError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ubus.const import CONF_SCOPE, DOMAIN, Scope
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER, ConfigFlowResult
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import MOCK_CONFIG, MOCK_HOST, capabilities

USER_INPUT = {
    CONF_HOST: MOCK_HOST,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "password",
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
}


async def test_user_flow_success(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """Test the user flow creates an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["step_id"] == "scope"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.WIFI}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST
    assert result["data"] == MOCK_CONFIG


@pytest.mark.parametrize(
    ("ssl", "verify_ssl", "expected_scheme", "expected_verify_ssl"),
    [
        pytest.param(False, False, "http", False, id="http"),
        pytest.param(True, False, "https", False, id="https"),
        pytest.param(True, True, "https", True, id="https_verified"),
    ],
)
async def test_user_flow_ssl_options(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    ssl: bool,
    verify_ssl: bool,
    expected_scheme: str,
    expected_verify_ssl: bool,
) -> None:
    """Test the user flow stores the selected SSL options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**USER_INPUT, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl},
    )

    assert result["step_id"] == "scope"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.WIFI}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SSL] is ssl
    assert result["data"][CONF_VERIFY_SSL] is verify_ssl
    assert mock_ubus_client.call_args.args == (MOCK_HOST, "root", "password")
    assert mock_ubus_client.call_args.kwargs["scheme"] == expected_scheme
    assert mock_ubus_client.call_args.kwargs["verify_ssl"] is expected_verify_ssl


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """Test the user flow recovers after a connection error."""
    mock_ubus_client.return_value.check_capabilities.side_effect = UbusConnectionError(
        "boom"
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_ubus_client.return_value.check_capabilities.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["step_id"] == "scope"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.WIFI}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_invalid_host(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """Test the user flow reports a host that isn't a valid address."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={**USER_INPUT, CONF_HOST: "router.lan:abc"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    mock_ubus_client.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["step_id"] == "scope"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.WIFI}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_invalid_auth(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """Test the user flow reports invalid credentials and then recovers."""
    mock_ubus_client.return_value.check_capabilities.side_effect = (
        UbusAuthenticationError("login rejected")
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    mock_ubus_client.return_value.check_capabilities.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["step_id"] == "scope"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.WIFI}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the user flow aborts when the host is already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("arp", "steps"),
    [
        pytest.param(CapabilityReason.OK, [{CONF_SCOPE: Scope.LAN}], id="scope"),
        pytest.param(
            CapabilityReason.NOT_INSTALLED,
            [{CONF_SCOPE: Scope.LAN}, {}],
            id="no_arp_scan",
        ),
    ],
)
async def test_user_flow_configured_by_other_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    arp: CapabilityReason,
    steps: list[dict[str, Any]],
) -> None:
    """Test a flow aborts if another one added the host after the user step."""
    mock_ubus_client.return_value.check_capabilities.return_value = capabilities(
        arp=arp
    )
    flow_ids = []
    for _ in range(2):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        flow_ids.append(result["flow_id"])
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
        assert result["step_id"] == "scope"

    results = []
    for user_input in steps:
        results = [
            await hass.config_entries.flow.async_configure(
                flow_id, user_input=user_input
            )
            for flow_id in flow_ids
        ]

    assert results[0]["type"] is FlowResultType.CREATE_ENTRY
    assert results[1]["type"] is FlowResultType.ABORT
    assert results[1]["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def _async_start_scope_step(hass: HomeAssistant) -> ConfigFlowResult:
    """Submit the credentials and return the scope step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scope"
    return result


@pytest.mark.parametrize(
    ("available", "suggested"),
    [
        pytest.param(capabilities(), Scope.LAN, id="all"),
        pytest.param(
            capabilities(wifi=CapabilityReason.NOT_APPLICABLE), Scope.LAN, id="no_wifi"
        ),
        pytest.param(
            capabilities(arp=CapabilityReason.NOT_INSTALLED),
            Scope.LAN,
            id="no_arp_scan",
        ),
        pytest.param(
            capabilities(neighbor=CapabilityReason.ACL_DENIED),
            Scope.WIFI,
            id="old_acl",
        ),
    ],
)
async def test_scope_suggestion(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    available: Capabilities,
    suggested: Scope,
) -> None:
    """Test the whole network is suggested if the account can read it."""
    mock_ubus_client.return_value.check_capabilities.return_value = available
    result = await _async_start_scope_step(hass)
    assert result["data_schema"]({}) == {CONF_SCOPE: suggested}


async def test_lan_scope(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """Test an entry which tracks the whole network."""
    result = await _async_start_scope_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.LAN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_SCOPE: Scope.LAN}


@pytest.mark.parametrize(
    "reason",
    [
        pytest.param(CapabilityReason.NOT_INSTALLED, id="not_installed"),
        pytest.param(CapabilityReason.ACL_DENIED, id="acl_denied"),
    ],
)
async def test_lan_scope_without_arp_scan(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    reason: CapabilityReason,
) -> None:
    """Test tracking the whole network without arp-scan must be confirmed."""
    mock_ubus_client.return_value.check_capabilities.return_value = capabilities(
        arp=reason
    )
    result = await _async_start_scope_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: Scope.LAN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "no_arp_scan"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_SCOPE: Scope.LAN}


@pytest.mark.parametrize(
    ("scope", "behavior", "error"),
    [
        pytest.param(
            Scope.WIFI,
            {"return_value": capabilities(wifi=CapabilityReason.NOT_APPLICABLE)},
            "no_access_points",
            id="wifi_no_access_points",
        ),
        pytest.param(
            Scope.WIFI,
            {"return_value": capabilities(wifi=CapabilityReason.ACL_DENIED)},
            "wifi_acl_denied",
            id="wifi_acl_denied",
        ),
        pytest.param(
            Scope.WIFI,
            {"return_value": capabilities(wifi=CapabilityReason.NOT_INSTALLED)},
            "wifi_not_installed",
            id="wifi_not_installed",
        ),
        pytest.param(
            Scope.LAN,
            {"return_value": capabilities(neighbor=CapabilityReason.ACL_DENIED)},
            "lan_acl_denied",
            id="lan_acl_denied",
        ),
        pytest.param(
            Scope.LAN,
            {
                "return_value": capabilities(
                    neighbor=CapabilityReason.MISSING_DEPENDENCY,
                    network_devices=CapabilityReason.NOT_INSTALLED,
                )
            },
            "lan_not_installed",
            id="lan_missing_dependency",
        ),
        pytest.param(
            Scope.LAN,
            {"return_value": capabilities(neighbor=CapabilityReason.ERROR)},
            "lan_error",
            id="lan_error",
        ),
        pytest.param(
            Scope.LAN,
            {"side_effect": UbusConnectionError("boom")},
            "cannot_connect",
            id="cannot_connect",
        ),
    ],
)
async def test_scope_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    scope: Scope,
    behavior: dict[str, Any],
    error: str,
) -> None:
    """Test an unusable scope is explained and works once the router is fixed."""
    result = await _async_start_scope_step(hass)
    check_capabilities = mock_ubus_client.return_value.check_capabilities
    check_capabilities.configure_mock(**behavior)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: scope}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scope"
    assert result["errors"] == {"base": error}

    check_capabilities.configure_mock(side_effect=None, return_value=capabilities())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SCOPE: scope}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**USER_INPUT, CONF_SCOPE: scope}


async def test_import_flow(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, mock_ubus_client: MagicMock
) -> None:
    """Test importing a YAML configuration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOST
    assert result["data"] == MOCK_CONFIG


async def test_import_flow_already_configured(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the import flow aborts when the host is already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("ssl", "verify_ssl", "expected_scheme", "expected_verify_ssl"),
    [
        pytest.param(False, False, "http", False, id="http"),
        pytest.param(True, False, "https", False, id="https"),
        pytest.param(True, True, "https", True, id="https_verified"),
    ],
)
async def test_import_flow_preserves_ssl_options(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    ssl: bool,
    verify_ssl: bool,
    expected_scheme: str,
    expected_verify_ssl: bool,
) -> None:
    """Test the SSL options survive the import."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**USER_INPUT, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SSL] is ssl
    assert result["data"][CONF_VERIFY_SSL] is verify_ssl
    mock_ubus_client.assert_called_once()
    assert mock_ubus_client.call_args.args == (MOCK_HOST, "root", "password")
    assert mock_ubus_client.call_args.kwargs["scheme"] == expected_scheme
    assert mock_ubus_client.call_args.kwargs["verify_ssl"] is expected_verify_ssl


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        pytest.param(UbusConnectionError, "cannot_connect", id="cannot_connect"),
        pytest.param(UbusResponseError, "cannot_connect", id="unexpected_response"),
        pytest.param(UbusAuthenticationError, "invalid_auth", id="invalid_auth"),
    ],
)
async def test_import_flow_errors(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_ubus_client: MagicMock,
    side_effect: type[UbusError],
    reason: str,
) -> None:
    """Test the import flow aborts when the router can't be logged in to."""
    mock_ubus_client.return_value.login.side_effect = side_effect("boom")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
