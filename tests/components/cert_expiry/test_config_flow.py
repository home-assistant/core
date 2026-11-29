"""Tests for the Cert Expiry config flow."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.cert_expiry.const import DOMAIN
from homeassistant.components.cert_expiry.errors import (
    ConnectionRefused,
    ConnectionReset,
    ConnectionTimeout,
    HandshakeFailed,
    ResolveFailed,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import HOST, PORT

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def test_user(hass: HomeAssistant) -> None:
    """Test user config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch("homeassistant.components.cert_expiry.config_flow.async_get_cert"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST, CONF_PORT: PORT}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"][CONF_HOST] == HOST
    assert result["data"][CONF_PORT] == PORT
    assert result["result"].unique_id == f"{HOST}:{PORT}"


async def test_user_with_bad_cert(hass: HomeAssistant) -> None:
    """Test user config with bad certificate."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.cert_expiry.config_flow.async_get_cert",
        side_effect=HandshakeFailed(HOST, PORT, "some error"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST, CONF_PORT: PORT}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"][CONF_HOST] == HOST
    assert result["data"][CONF_PORT] == PORT
    assert result["result"].unique_id == f"{HOST}:{PORT}"


async def test_abort_if_already_setup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test we abort if the cert is already setup."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: HOST, CONF_PORT: PORT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("side_effect", "error_key"),
    [
        pytest.param(ResolveFailed(HOST, PORT), "resolve_failed", id="resolve_failed"),
        pytest.param(
            ConnectionTimeout(HOST, PORT),
            "connection_timeout",
            id="connection_timeout",
        ),
        pytest.param(
            ConnectionRefused(HOST, PORT), "connection_refused", id="connection_refused"
        ),
        pytest.param(
            ConnectionReset(HOST, PORT), "connection_reset", id="connection_reset"
        ),
    ],
)
async def test_abort_on_socket_failed(
    hass: HomeAssistant, side_effect: Exception, error_key: str
) -> None:
    """Test the form re-shows on socket failure, then recovers on retry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.cert_expiry.config_flow.async_get_cert",
        side_effect=side_effect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: error_key}

    with patch("homeassistant.components.cert_expiry.config_flow.async_get_cert"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"][CONF_HOST] == HOST
    assert result["data"][CONF_PORT] == PORT
    assert result["result"].unique_id == f"{HOST}:{PORT}"


@pytest.mark.usefixtures("malformed_host_resolution")
async def test_user_malformed_host(hass: HomeAssistant) -> None:
    """Test a host that cannot be resolved is rejected instead of creating an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "example..com"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "resolve_failed"}

    with patch("homeassistant.components.cert_expiry.config_flow.async_get_cert"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure_successful(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguration of an existing entry updates its data and unique_id."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new_host = "new.example.com"
    new_port = 8443
    with patch("homeassistant.components.cert_expiry.config_flow.async_get_cert"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: new_host, CONF_PORT: new_port}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == new_host
    assert mock_config_entry.data[CONF_PORT] == new_port
    assert mock_config_entry.unique_id == f"{new_host}:{new_port}"


@pytest.mark.parametrize(
    ("side_effect", "error_key"),
    [
        (ResolveFailed(HOST, PORT), "resolve_failed"),
        (ConnectionTimeout(HOST, PORT), "connection_timeout"),
        (ConnectionRefused(HOST, PORT), "connection_refused"),
        (ConnectionReset(HOST, PORT), "connection_reset"),
    ],
)
async def test_reconfigure_validation_failure_recovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    error_key: str,
) -> None:
    """Test the reconfigure form re-shows on failure then recovers on retry."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new_host = "new.example.com"
    new_port = 8443

    with patch(
        "homeassistant.components.cert_expiry.config_flow.async_get_cert",
        side_effect=side_effect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: new_host, CONF_PORT: new_port},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {CONF_HOST: error_key}
    assert mock_config_entry.data[CONF_HOST] == HOST
    assert mock_config_entry.data[CONF_PORT] == PORT

    with patch("homeassistant.components.cert_expiry.config_flow.async_get_cert"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: new_host, CONF_PORT: new_port},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == new_host
    assert mock_config_entry.data[CONF_PORT] == new_port
    assert mock_config_entry.unique_id == f"{new_host}:{new_port}"


async def test_reconfigure_already_exists(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguration aborts when target host:port matches another entry."""
    other_host = "other.example.com"
    other_port = 8443
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: other_host, CONF_PORT: other_port},
        unique_id=f"{other_host}:{other_port}",
    ).add_to_hass(hass)

    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: other_host, CONF_PORT: other_port},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == HOST
    assert mock_config_entry.data[CONF_PORT] == PORT
