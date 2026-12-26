"""Test Mikrotik setup process."""

from pathlib import Path
import ssl
from unittest.mock import AsyncMock, MagicMock, patch

from librouteros.exceptions import ConnectionClosed, LibRouterosError, TrapError
import pytest

from homeassistant import config_entries
from homeassistant.components.mikrotik import coordinator
from homeassistant.components.mikrotik.const import (
    CONF_ARP_PING,
    CONF_DETECTION_TIME,
    CONF_FORCE_DHCP,
    DOMAIN,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import MockConfigEntryFactory
from .tls import create_certificate_authority, exchange, issue_certificate, serve_tls

DEMO_USER_INPUT = {
    CONF_HOST: "0.0.0.0",
    CONF_USERNAME: "username",
    CONF_PASSWORD: "password",
    CONF_PORT: 8278,
    CONF_VERIFY_SSL: False,
}

DEMO_CONFIG_ENTRY = {
    CONF_HOST: "0.0.0.0",
    CONF_USERNAME: "username",
    CONF_PASSWORD: "password",
    CONF_PORT: 8278,
    CONF_VERIFY_SSL: False,
    CONF_FORCE_DHCP: False,
    CONF_ARP_PING: False,
    CONF_DETECTION_TIME: 30,
}

TEST_HOST = "router.example.com"
ROUTER_IP = "192.0.2.1"
OTHER_HOST = "other.example.com"

AUTH_ERROR = TrapError("invalid user name or password")
CONN_ERROR = ConnectionClosed()


async def test_flow_works(hass: HomeAssistant) -> None:
    """Test config flow."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Mikrotik (0.0.0.0)"
    assert result["data"][CONF_HOST] == "0.0.0.0"
    assert result["data"][CONF_USERNAME] == "username"
    assert result["data"][CONF_PASSWORD] == "password"
    assert result["data"][CONF_PORT] == 8278


async def test_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test updating options."""
    entry = mock_config_entry(data=DEMO_CONFIG_ENTRY)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device_tracker"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_DETECTION_TIME: 30,
            CONF_ARP_PING: True,
            CONF_FORCE_DHCP: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_DETECTION_TIME: 30,
        CONF_ARP_PING: True,
        CONF_FORCE_DHCP: False,
    }


@pytest.mark.parametrize("mock_api_error", [AUTH_ERROR], indirect=True)
@pytest.mark.usefixtures("mock_api_error")
async def test_host_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test host already configured."""

    entry = mock_config_entry(data=DEMO_CONFIG_ENTRY)
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
@pytest.mark.parametrize(
    ("entry_host", "certificate_host"),
    [
        pytest.param(TEST_HOST, TEST_HOST, id="dns_name"),
        pytest.param(ROUTER_IP, ROUTER_IP, id="ip_address"),
    ],
)
async def test_config_flow_accepts_trusted_certificate(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_host: str,
    certificate_host: str,
) -> None:
    """Test a real TLS handshake through the config flow creates the entry."""
    ca = create_certificate_authority(tmp_path, "ca")
    certificate_file = issue_certificate(tmp_path, "router", ca, certificate_host)
    context = ssl.create_default_context(cafile=str(ca.trust_store))
    monkeypatch.setattr(coordinator, "client_context", lambda: context)

    def connect(host: str, username: str, password: str, **kwargs: object) -> MagicMock:
        assert exchange(kwargs["ssl_wrapper"], address) == b"ok"
        return MagicMock()

    with (
        serve_tls(certificate_file) as address,
        patch("librouteros.connect", side_effect=connect),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                **DEMO_USER_INPUT,
                CONF_HOST: entry_host,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
@pytest.mark.parametrize(
    ("entry_host", "certificate_host", "certificate_ca"),
    [
        pytest.param(TEST_HOST, OTHER_HOST, "trusted", id="hostname_mismatch"),
        pytest.param(TEST_HOST, TEST_HOST, "untrusted", id="untrusted_ca"),
        pytest.param(ROUTER_IP, TEST_HOST, "trusted", id="ip_mismatch"),
    ],
)
async def test_config_flow_shows_certificate_error(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_host: str,
    certificate_host: str,
    certificate_ca: str,
) -> None:
    """Test real TLS failures surface as the certificate error in the form."""
    trusted_ca = create_certificate_authority(tmp_path, "trusted")
    untrusted_ca = create_certificate_authority(tmp_path, "untrusted")
    issuer = {"trusted": trusted_ca, "untrusted": untrusted_ca}[certificate_ca]
    certificate_file = issue_certificate(tmp_path, "router", issuer, certificate_host)
    context = ssl.create_default_context(cafile=str(trusted_ca.trust_store))
    monkeypatch.setattr(coordinator, "client_context", lambda: context)

    def connect(host: str, username: str, password: str, **kwargs: object) -> MagicMock:
        exchange(kwargs["ssl_wrapper"], address)
        return MagicMock()

    with (
        serve_tls(certificate_file) as address,
        patch("librouteros.connect", side_effect=connect),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                **DEMO_USER_INPUT,
                CONF_HOST: entry_host,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_certificate"}

    trusted_file = issue_certificate(tmp_path, "router-ok", trusted_ca, TEST_HOST)

    def connect_trusted(
        host: str, username: str, password: str, **kwargs: object
    ) -> MagicMock:
        assert exchange(kwargs["ssl_wrapper"], trusted_address) == b"ok"
        return MagicMock()

    with (
        serve_tls(trusted_file) as trusted_address,
        patch("librouteros.connect", side_effect=connect_trusted),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                **DEMO_USER_INPUT,
                CONF_HOST: TEST_HOST,
                CONF_PORT: trusted_address[1],
                CONF_VERIFY_SSL: True,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("mock_api_error", "expected_errors"),
    [
        pytest.param(CONN_ERROR, {"base": "cannot_connect"}, id="cannot_connect"),
        pytest.param(
            LibRouterosError("API error: connection refused"),
            {"base": "cannot_connect"},
            id="api_error_with_transport_marker",
        ),
        pytest.param(
            ssl.SSLCertVerificationError(),
            {"base": "invalid_certificate"},
            id="invalid_certificate",
        ),
    ],
    indirect=["mock_api_error"],
)
@pytest.mark.usefixtures("mock_api_error", "mock_setup_entry")
async def test_connection_error(
    hass: HomeAssistant, expected_errors: dict[str, str]
) -> None:
    """Test error when connection is unsuccessful."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == expected_errors

    with patch("librouteros.connect"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=DEMO_USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("mock_api_error", [AUTH_ERROR], indirect=True)
@pytest.mark.usefixtures("mock_api_error", "mock_setup_entry")
async def test_wrong_credentials(hass: HomeAssistant) -> None:
    """Test error when credentials are wrong."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_USERNAME: "invalid_auth",
        CONF_PASSWORD: "invalid_auth",
    }

    with patch("librouteros.connect"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=DEMO_USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reauth_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test we can reauth."""
    entry = mock_config_entry(data=DEMO_USER_INPUT)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"] == {
        CONF_NAME: "Mock Title",
        CONF_USERNAME: "username",
    }

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PASSWORD: "test-password",
        },
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reauth_successful"

    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("mock_api_error", [AUTH_ERROR], indirect=True)
@pytest.mark.usefixtures("mock_api_error", "mock_setup_entry")
async def test_reauth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test reauth fails due to wrong password."""
    entry = mock_config_entry(data=DEMO_USER_INPUT)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PASSWORD: "test-wrong-password",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {
        CONF_PASSWORD: "invalid_auth",
    }

    with patch("librouteros.connect"):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_PASSWORD: "test-password",
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reauth_successful"


@pytest.mark.parametrize(
    ("mock_api_error", "expected_errors"),
    [
        pytest.param(CONN_ERROR, {"base": "cannot_connect"}, id="cannot_connect"),
        pytest.param(
            LibRouterosError("API error: connection refused"),
            {"base": "cannot_connect"},
            id="api_error_with_transport_marker",
        ),
        pytest.param(
            ssl.SSLCertVerificationError(),
            {"base": "invalid_certificate"},
            id="invalid_certificate",
        ),
    ],
    indirect=["mock_api_error"],
)
@pytest.mark.usefixtures("mock_api_error", "mock_setup_entry")
async def test_reauth_failed_conn_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    expected_errors: dict[str, str],
) -> None:
    """Test reauth failed due to connection error."""
    entry = mock_config_entry(data=DEMO_USER_INPUT)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PASSWORD: "test-wrong-password",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == expected_errors

    with patch("librouteros.connect"):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_PASSWORD: "test-password",
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reauth_successful"


RECONFIGURE_INPUT = {
    CONF_HOST: "1.1.1.1",
    CONF_USERNAME: "new-username",
    CONF_PASSWORD: "new-password",
    CONF_PORT: 8729,
    CONF_VERIFY_SSL: True,
}


async def test_reconfigure_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfiguring the integration updates the config entry."""
    entry = mock_config_entry(data=DEMO_USER_INPUT)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=RECONFIGURE_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == RECONFIGURE_INPUT

    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reconfigure_host_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test reconfigure aborts when the new host belongs to another entry."""
    entry = mock_config_entry(data=DEMO_USER_INPUT)
    entry.add_to_hass(hass)
    other_entry = mock_config_entry(data={**DEMO_USER_INPUT, CONF_HOST: "1.1.1.1"})
    other_entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=RECONFIGURE_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == DEMO_USER_INPUT


@pytest.mark.parametrize(
    ("side_effect", "expected_errors"),
    [
        pytest.param(CONN_ERROR, {"base": "cannot_connect"}, id="cannot_connect"),
        pytest.param(
            LibRouterosError("API error: connection refused"),
            {"base": "cannot_connect"},
            id="api_error_with_transport_marker",
        ),
        pytest.param(
            ssl.SSLCertVerificationError(),
            {"base": "invalid_certificate"},
            id="invalid_certificate",
        ),
        pytest.param(
            AUTH_ERROR,
            {CONF_USERNAME: "invalid_auth", CONF_PASSWORD: "invalid_auth"},
            id="invalid_auth",
        ),
    ],
)
async def test_reconfigure_error_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    expected_errors: dict[str, str],
) -> None:
    """Test reconfigure shows an error and then recovers on valid input."""
    entry = mock_config_entry(data=DEMO_USER_INPUT)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with patch("librouteros.connect", side_effect=side_effect):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == expected_errors

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=RECONFIGURE_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == RECONFIGURE_INPUT

    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1
