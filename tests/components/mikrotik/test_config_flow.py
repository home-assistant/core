"""Test Mikrotik setup process."""

from collections.abc import Callable
from pathlib import Path
import ssl
from unittest.mock import AsyncMock, MagicMock, patch

from librouteros.exceptions import ConnectionClosed, LibRouterosError, TrapError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.mikrotik import coordinator
from homeassistant.components.mikrotik.const import (
    CONF_ARP_PING,
    CONF_DETECTION_TIME,
    CONF_FORCE_DHCP,
    CONF_SSL_CA,
    DOMAIN,
)
from homeassistant.components.mikrotik.errors import InvalidCA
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

from .certs import (
    CertificateAuthority,
    create_certificate_authority,
    exchange,
    issue_certificate,
    issue_ip_certificate,
    serve_tls,
)
from .conftest import MockConfigEntryFactory

TEST_HOST = "router.example.com"
OTHER_TEST_HOST = "other-router.example.com"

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


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
async def test_config_flow_trusts_ca_after_failure(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test a real handshake fails without the CA and succeeds with it."""
    ca = create_certificate_authority(tmp_path, "ca")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)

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
                CONF_HOST: TEST_HOST,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_certificate"}

    def connect_trusted(
        host: str, username: str, password: str, **kwargs: object
    ) -> MagicMock:
        assert exchange(kwargs["ssl_wrapper"], trusted_address) == b"ok"
        return MagicMock()

    with (
        serve_tls(certificate_file) as trusted_address,
        patch("librouteros.connect", side_effect=connect_trusted),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                **DEMO_USER_INPUT,
                CONF_HOST: TEST_HOST,
                CONF_PORT: trusted_address[1],
                CONF_VERIFY_SSL: True,
                CONF_SSL_CA: str(ca.trust_store),
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
@pytest.mark.parametrize(
    ("host", "certificate_ca"),
    [
        pytest.param(TEST_HOST, "environment", id="environment_ca"),
        pytest.param(OTHER_TEST_HOST, "entry", id="entry_ca"),
    ],
)
async def test_config_flow_combines_environment_and_entry_ca(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    certificate_ca: str,
) -> None:
    """Test environment and entry CA bundles both work through MikroTik."""
    environment_ca = create_certificate_authority(tmp_path, "environment")
    entry_ca = create_certificate_authority(tmp_path, "entry")
    certificate_authorities = {
        "environment": environment_ca,
        "entry": entry_ca,
    }
    certificate_file = issue_certificate(
        tmp_path, certificate_ca, certificate_authorities[certificate_ca], host
    )
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(environment_ca.trust_store))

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
                CONF_HOST: host,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
                CONF_SSL_CA: str(entry_ca.trust_store),
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
async def test_config_flow_uses_environment_ca_without_entry_ca(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test REQUESTS_CA_BUNDLE works when no entry CA is configured."""
    ca = create_certificate_authority(tmp_path, "environment")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(ca.trust_store))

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
                CONF_HOST: TEST_HOST,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_SSL_CA not in result["data"]


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
async def test_config_flow_default_trust_store_error(
    hass: HomeAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test a default trust-store failure is not reported on the CA field."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "missing.pem"))
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**DEMO_USER_INPUT, CONF_VERIFY_SSL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "default_trust_store_error"}

    ca = create_certificate_authority(tmp_path, "ca")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(ca.trust_store))

    def connect(host: str, username: str, password: str, **kwargs: object) -> MagicMock:
        assert exchange(kwargs["ssl_wrapper"], address) == b"ok"
        return MagicMock()

    with (
        serve_tls(certificate_file) as address,
        patch("librouteros.connect", side_effect=connect),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                **DEMO_USER_INPUT,
                CONF_HOST: TEST_HOST,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
async def test_config_flow_accepts_ip_certificate(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test IP-SAN acceptance through the config flow."""
    ca = create_certificate_authority(tmp_path, "ca")
    certificate_file = issue_ip_certificate(tmp_path, "router", ca, "127.0.0.1")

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
                CONF_HOST: "127.0.0.1",
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
                CONF_SSL_CA: str(ca.trust_store),
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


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
    issue = issue_ip_certificate if certificate_host == ROUTER_IP else issue_certificate
    certificate_file = issue(tmp_path, "router", ca, certificate_host)
    context = ssl.create_default_context(cafile=str(ca.trust_store))
    monkeypatch.setattr(coordinator, "create_client_context", lambda: context)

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
    monkeypatch.setattr(coordinator, "create_client_context", lambda: context)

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
            LibRouterosError("API error"),
            {"base": "cannot_connect"},
            id="api_error",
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


@pytest.mark.usefixtures("mock_setup_entry")
async def test_connection_with_ca_certificate(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test a CA certificate bundle is validated and stored."""
    ca = create_certificate_authority(tmp_path, "ca")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(ca.trust_store),
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SSL_CA] == str(ca.trust_store)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_connection_with_relative_ca_certificate(
    hass: HomeAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test a CA path relative to the configuration directory is resolved."""
    ca = create_certificate_authority(tmp_path, "ca")
    target = tmp_path / "ca.pem"
    target.write_bytes(ca.trust_store.read_bytes())
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**DEMO_USER_INPUT, CONF_VERIFY_SSL: True, CONF_SSL_CA: "ca.pem"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SSL_CA] == "ca.pem"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_connection_with_unloadable_ca_certificate(
    hass: HomeAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test a CA bundle that fails at connect time is reported on the field."""
    ca = create_certificate_authority(tmp_path, "ca")
    monkeypatch.setattr(
        "homeassistant.components.mikrotik.config_flow.get_api",
        MagicMock(side_effect=InvalidCA),
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(ca.trust_store),
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SSL_CA: "invalid_ca"}

    monkeypatch.undo()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(ca.trust_store),
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_ca_certificate_requires_ssl(hass: HomeAssistant, tmp_path: Path) -> None:
    """Test a CA bundle without SSL is rejected and can be corrected."""
    ca = create_certificate_authority(tmp_path, "ca")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_SSL_CA: str(ca.trust_store),
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SSL_CA: "ssl_ca_requires_ssl"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_SSL_CA: str(ca.trust_store),
            CONF_VERIFY_SSL: True,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    "ca_name", ["missing.pem", "bad\0path"], ids=["missing", "nul"]
)
async def test_connection_with_invalid_ca_certificate(
    hass: HomeAssistant, tmp_path: Path, ca_name: str
) -> None:
    """Test an unreadable CA certificate is reported and can be corrected."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(tmp_path / ca_name),
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SSL_CA: "invalid_ca"}

    ca = create_certificate_authority(tmp_path, "ca")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            **DEMO_USER_INPUT,
            CONF_VERIFY_SSL: True,
            CONF_SSL_CA: str(ca.trust_store),
        },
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


def _restore_ca_file(
    _hass: HomeAssistant,
    _entry: MockConfigEntry,
    ca: CertificateAuthority,
    ca_path: Path,
) -> None:
    """Restore a missing CA file."""
    ca_path.write_bytes(ca.trust_store.read_bytes())


def _enable_ssl(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    _ca: CertificateAuthority,
    _ca_path: Path,
) -> None:
    """Enable SSL while retaining the CA bundle."""
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_VERIFY_SSL: True}
    )


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("verify_ssl", "ca_path_kind", "expected_error", "recovery"),
    [
        pytest.param(True, "missing", "invalid_ca", _restore_ca_file, id="missing_ca"),
        pytest.param(
            False, "present", "ssl_ca_requires_ssl", _enable_ssl, id="ssl_disabled"
        ),
    ],
)
async def test_reauth_with_invalid_ca_configuration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    tmp_path: Path,
    verify_ssl: bool,
    ca_path_kind: str,
    expected_error: str,
    recovery: Callable[
        [HomeAssistant, MockConfigEntry, CertificateAuthority, Path], None
    ],
) -> None:
    """Test reauth reports the CA configuration error and recovers."""
    ca = create_certificate_authority(tmp_path, "ca")
    ca_paths = {"missing": tmp_path / "missing.pem", "present": ca.trust_store}
    ca_path = ca_paths[ca_path_kind]
    entry = mock_config_entry(
        data={
            **DEMO_USER_INPUT,
            CONF_VERIFY_SSL: verify_ssl,
            CONF_SSL_CA: str(ca_path),
        }
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "test-password"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    recovery(hass, entry, ca, ca_path)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "test-password"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


@pytest.mark.parametrize(
    ("mock_api_error", "expected_errors"),
    [
        pytest.param(CONN_ERROR, {"base": "cannot_connect"}, id="cannot_connect"),
        pytest.param(
            LibRouterosError("API error"),
            {"base": "cannot_connect"},
            id="api_error",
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


@pytest.mark.usefixtures("mock_setup_entry", "socket_enabled")
async def test_reauth_with_default_trust_store_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test reauth reports a default trust-store error and recovers."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "missing.pem"))
    entry = mock_config_entry(data={**DEMO_USER_INPUT, CONF_VERIFY_SSL: True})
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "test-password"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "default_trust_store_error"}

    ca = create_certificate_authority(tmp_path, "ca")
    certificate_file = issue_certificate(tmp_path, "router", ca, TEST_HOST)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(ca.trust_store))

    def connect(host: str, username: str, password: str, **kwargs: object) -> MagicMock:
        assert exchange(kwargs["ssl_wrapper"], address) == b"ok"
        return MagicMock()

    with (
        serve_tls(certificate_file) as address,
        patch("librouteros.connect", side_effect=connect),
    ):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_HOST: TEST_HOST,
                CONF_PORT: address[1],
                CONF_VERIFY_SSL: True,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "test-password"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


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


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_updates_ca_certificate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    tmp_path: Path,
) -> None:
    """Test reconfiguring stores the newly selected CA bundle."""
    first_ca = create_certificate_authority(tmp_path, "first")
    second_ca = create_certificate_authority(tmp_path, "second")
    entry = mock_config_entry(
        data={**DEMO_CONFIG_ENTRY, CONF_SSL_CA: str(first_ca.trust_store)}
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**RECONFIGURE_INPUT, CONF_SSL_CA: str(second_ca.trust_store)},
    )

    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_SSL_CA] == str(second_ca.trust_store)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_clears_ca_certificate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    tmp_path: Path,
) -> None:
    """Test clearing the CA field removes the stored bundle."""
    ca = create_certificate_authority(tmp_path, "ca")
    entry = mock_config_entry(
        data={**DEMO_CONFIG_ENTRY, CONF_SSL_CA: str(ca.trust_store)}
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=RECONFIGURE_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert CONF_SSL_CA not in entry.data


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_with_unloadable_ca_certificate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a CA bundle that fails at connect time is reported on reconfigure."""
    ca = create_certificate_authority(tmp_path, "ca")
    entry = mock_config_entry(
        data={**DEMO_CONFIG_ENTRY, CONF_SSL_CA: str(ca.trust_store)}
    )
    entry.add_to_hass(hass)
    monkeypatch.setattr(
        "homeassistant.components.mikrotik.config_flow.get_api",
        MagicMock(side_effect=InvalidCA),
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**RECONFIGURE_INPUT, CONF_SSL_CA: str(ca.trust_store)},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SSL_CA: "invalid_ca"}

    monkeypatch.undo()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**RECONFIGURE_INPUT, CONF_SSL_CA: str(ca.trust_store)},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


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
            LibRouterosError("API error"),
            {"base": "cannot_connect"},
            id="api_error",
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
