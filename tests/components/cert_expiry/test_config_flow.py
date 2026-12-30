"""Tests for the Cert Expiry config flow."""

import asyncio
from collections.abc import AsyncGenerator
import socket
import ssl
import threading
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.cert_expiry.const import CONF_CA_CERTIFICATES, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import HOST, PORT
from .helpers import mock_tls_transport

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


@pytest.fixture
async def verify_pem_parsing_off_loop() -> AsyncGenerator[None]:
    """Require real PEM parsing to run outside the event-loop thread."""
    loop_thread_id = threading.get_ident()

    def load_certificates(data: bytes) -> list[x509.Certificate]:
        assert threading.get_ident() != loop_thread_id
        return x509.load_pem_x509_certificates(data)

    with patch(
        "homeassistant.components.cert_expiry.helper.load_pem_x509_certificates",
        side_effect=load_certificates,
    ):
        yield


@pytest.fixture(
    params=[
        pytest.param("invalid-base64", id="invalid-base64"),
        pytest.param("unsupported-version", id="unsupported-version"),
        pytest.param("non-ascii", id="non-ascii"),
        pytest.param("incomplete", id="incomplete"),
        pytest.param("trailing-text", id="trailing-text"),
        pytest.param("partial-certificate", id="partial-certificate"),
        pytest.param("private-key", id="private-key"),
    ]
)
def invalid_ca_certificates(
    request: pytest.FixtureRequest,
    certificate_pem: str,
    unsupported_certificate_pem: str,
) -> str:
    """Provide malformed CA bundles for each config flow."""
    return {
        "invalid-base64": "-----BEGIN CERTIFICATE-----\nZmFrZQ==\n-----END CERTIFICATE-----",
        "unsupported-version": unsupported_certificate_pem,
        "non-ascii": "\u00e9",
        "incomplete": "-----BEGIN CERTIFICATE-----\n",
        "trailing-text": f"{certificate_pem}not a certificate",
        "partial-certificate": f"{certificate_pem}-----BEGIN CERTIFICATE-----\n",
        "private-key": (
            f"{certificate_pem}-----BEGIN PRIVATE KEY-----\n"
            "ZmFrZQ==\n-----END PRIVATE KEY-----\n"
        ),
    }[request.param]


@pytest.mark.parametrize(
    ("tls_options", "verify_mode"),
    [
        pytest.param({}, ssl.CERT_REQUIRED, id="default"),
        pytest.param({CONF_VERIFY_SSL: True}, ssl.CERT_REQUIRED, id="verified"),
        pytest.param({CONF_VERIFY_SSL: False}, ssl.CERT_NONE, id="unverified"),
    ],
)
async def test_user(
    hass: HomeAssistant,
    certificate_der: bytes,
    tls_options: dict[str, bool],
    verify_mode: ssl.VerifyMode,
) -> None:
    """Test user config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    transport = mock_tls_transport(certificate_der)
    with patch.object(
        hass.loop, "create_connection", return_value=(transport, asyncio.Protocol())
    ) as create_connection:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: HOST, CONF_PORT: PORT, **tls_options},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"][CONF_HOST] == HOST
    assert result["data"][CONF_PORT] == PORT
    assert result["data"][CONF_VERIFY_SSL] is (verify_mode == ssl.CERT_REQUIRED)
    assert result["data"][CONF_CA_CERTIFICATES] == ""
    assert result["result"].unique_id == f"{HOST}:{PORT}"
    create_connection.assert_awaited_once()
    context = create_connection.await_args.kwargs["ssl"]
    assert context.verify_mode == verify_mode
    assert context.check_hostname is (verify_mode == ssl.CERT_REQUIRED)


@pytest.mark.parametrize(
    "bundle_kind",
    [
        pytest.param("single", id="single-certificate"),
        pytest.param("multiple", id="multiple-certificates-with-whitespace"),
        pytest.param("legacy", id="legacy-and-standard-certificates"),
    ],
)
@pytest.mark.usefixtures("verify_pem_parsing_off_loop")
async def test_user_with_ca_certificates(
    hass: HomeAssistant,
    certificate_der: bytes,
    ca_certificate: x509.Certificate,
    unrelated_ca_certificate: x509.Certificate,
    bundle_kind: str,
) -> None:
    """Use the submitted CA certificates for the probe and store standard PEM."""
    ca_pem = ca_certificate.public_bytes(Encoding.PEM).decode("ascii")
    second_ca_pem = unrelated_ca_certificate.public_bytes(Encoding.PEM).decode("ascii")
    legacy_pem = ca_pem.replace(" CERTIFICATE-----", " X509 CERTIFICATE-----")
    ca_der = ca_certificate.public_bytes(Encoding.DER)
    both_roots = {ca_der, unrelated_ca_certificate.public_bytes(Encoding.DER)}
    submitted_bundle, expected_bundle, expected_roots = {
        "single": (ca_pem, ca_pem, {ca_der}),
        "multiple": (
            f" \n{ca_pem}{second_ca_pem}\n\t ",
            ca_pem + second_ca_pem,
            both_roots,
        ),
        "legacy": (legacy_pem + second_ca_pem, ca_pem + second_ca_pem, both_roots),
    }[bundle_kind]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    transport = mock_tls_transport(certificate_der)
    with patch.object(
        hass.loop, "create_connection", return_value=(transport, asyncio.Protocol())
    ) as create_connection:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_CA_CERTIFICATES: submitted_bundle,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CA_CERTIFICATES] == expected_bundle
    assert result["result"].unique_id == f"{HOST}:{PORT}"
    create_connection.assert_awaited_once()
    context = create_connection.await_args.kwargs["ssl"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert expected_roots <= set(context.get_ca_certs(binary_form=True))


@pytest.mark.parametrize(
    "verify_ssl",
    [pytest.param(True, id="verified"), pytest.param(False, id="unverified")],
)
@pytest.mark.usefixtures("verify_pem_parsing_off_loop")
async def test_invalid_ca_certificates_recovers(
    hass: HomeAssistant,
    certificate_der: bytes,
    certificate_pem: str,
    invalid_ca_certificates: str,
    verify_ssl: bool,
) -> None:
    """Show a field error for invalid CA input and allow correcting it."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    transport = mock_tls_transport(certificate_der)
    with patch.object(
        hass.loop, "create_connection", return_value=(transport, asyncio.Protocol())
    ) as create_connection:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_VERIFY_SSL: verify_ssl,
                CONF_CA_CERTIFICATES: invalid_ca_certificates,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_CA_CERTIFICATES: "invalid_ca_certificates"}
        create_connection.assert_not_awaited()

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_VERIFY_SSL: verify_ssl,
                CONF_CA_CERTIFICATES: certificate_pem,
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CA_CERTIFICATES] == certificate_pem
    assert result["data"][CONF_VERIFY_SSL] is verify_ssl

    assert result["result"].unique_id == f"{HOST}:{PORT}"


async def test_user_closes_transport_on_certificate_error(hass: HomeAssistant) -> None:
    """Close the connection even if the peer certificate can't be read."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    transport = mock_tls_transport(None)
    transport.get_extra_info.return_value.getpeercert.side_effect = ssl.SSLError(
        "certificate unavailable"
    )

    with patch.object(
        hass.loop, "create_connection", return_value=(transport, asyncio.Protocol())
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST, CONF_PORT: PORT}
        )

    transport.close.assert_called_once_with()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"][CONF_HOST] == HOST
    assert result["data"][CONF_PORT] == PORT
    assert result["result"].unique_id == f"{HOST}:{PORT}"


async def test_abort_if_already_setup(hass: HomeAssistant) -> None:
    """Test we abort if the cert is already setup."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: HOST, CONF_PORT: PORT},
        unique_id=f"{HOST}:{PORT}",
    ).add_to_hass(hass)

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


async def test_abort_on_socket_failed(hass: HomeAssistant) -> None:
    """Test we abort of we have errors during socket creation."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.cert_expiry.helper.async_get_cert",
        side_effect=socket.gaierror(),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "resolve_failed"}

    with patch(
        "homeassistant.components.cert_expiry.helper.async_get_cert",
        side_effect=ConnectionRefusedError,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "connection_refused"}

    with patch(
        "homeassistant.components.cert_expiry.helper.async_get_cert",
        side_effect=ConnectionResetError,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "connection_reset"}

    with patch(
        "homeassistant.components.cert_expiry.config_flow.get_cert_expiry_timestamp"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_connection_timeout_cancels_handshake(
    hass: HomeAssistant, certificate_der: bytes
) -> None:
    """Cancel a stalled handshake and allow a retry after a timeout."""
    cancelled = asyncio.Event()

    async def stalled_connection(*_args: object, **_kwargs: object) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with (
        patch.object(hass.loop, "create_connection", side_effect=stalled_connection),
        patch("homeassistant.components.cert_expiry.helper.TIMEOUT", 0),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "connection_timeout"}
    assert cancelled.is_set()

    transport = mock_tls_transport(certificate_der)
    with patch.object(
        hass.loop, "create_connection", return_value=(transport, asyncio.Protocol())
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: HOST}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure_successful(hass: HomeAssistant) -> None:
    """Test reconfiguration of an existing entry updates its data and unique_id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: HOST, CONF_PORT: PORT},
        unique_id=f"{HOST}:{PORT}",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new_host = "new.example.com"
    new_port = 8443
    with patch(
        "homeassistant.components.cert_expiry.config_flow.get_cert_expiry_timestamp"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_HOST: new_host, CONF_PORT: new_port}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == new_host
    assert entry.data[CONF_PORT] == new_port
    assert entry.unique_id == f"{new_host}:{new_port}"


@pytest.mark.parametrize(
    ("initial_options", "verify_ssl"),
    [
        pytest.param({}, False, id="legacy-entry"),
        pytest.param({CONF_VERIFY_SSL: True}, False, id="disable-verification"),
        pytest.param({CONF_VERIFY_SSL: False}, True, id="enable-verification"),
    ],
)
async def test_reconfigure_verification(
    hass: HomeAssistant, initial_options: dict[str, bool], verify_ssl: bool
) -> None:
    """Allow changing verification without replacing the config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: HOST, CONF_PORT: PORT, **initial_options},
        unique_id=f"{HOST}:{PORT}",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    with patch(
        "homeassistant.components.cert_expiry.config_flow.get_cert_expiry_timestamp"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_VERIFY_SSL: verify_ssl,
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_VERIFY_SSL] is verify_ssl
    assert entry.unique_id == f"{HOST}:{PORT}"


@pytest.mark.parametrize(
    "verify_ssl",
    [pytest.param(True, id="verified"), pytest.param(False, id="unverified")],
)
@pytest.mark.parametrize(
    "invalid_ca_certificates", ["invalid-base64", "unsupported-version"], indirect=True
)
@pytest.mark.usefixtures("verify_pem_parsing_off_loop")
async def test_reconfigure_invalid_ca_certificates_recovers(
    hass: HomeAssistant,
    certificate_der: bytes,
    certificate_pem: str,
    ca_certificate: x509.Certificate,
    invalid_ca_certificates: str,
    verify_ssl: bool,
) -> None:
    """Preserve the entry on invalid CA input and apply a corrected bundle."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_VERIFY_SSL: not verify_ssl,
            CONF_CA_CERTIFICATES: ca_certificate.public_bytes(Encoding.PEM).decode(
                "ascii"
            ),
        },
        unique_id=f"{HOST}:{PORT}",
    )
    entry.add_to_hass(hass)
    entry_id = entry.entry_id
    initial_data = dict(entry.data)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new_host = "new.example.com"
    new_port = 8443
    transport = mock_tls_transport(certificate_der)
    with patch.object(
        hass.loop, "create_connection", return_value=(transport, asyncio.Protocol())
    ) as create_connection:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: new_host,
                CONF_PORT: new_port,
                CONF_VERIFY_SSL: verify_ssl,
                CONF_CA_CERTIFICATES: invalid_ca_certificates,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {CONF_CA_CERTIFICATES: "invalid_ca_certificates"}
        assert entry.data == initial_data
        assert entry.unique_id == f"{HOST}:{PORT}"
        create_connection.assert_not_awaited()

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: new_host,
                CONF_PORT: new_port,
                CONF_VERIFY_SSL: verify_ssl,
                CONF_CA_CERTIFICATES: f" \n{certificate_pem}\n\t ",
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        CONF_HOST: new_host,
        CONF_PORT: new_port,
        CONF_VERIFY_SSL: verify_ssl,
        CONF_CA_CERTIFICATES: certificate_pem,
    }
    assert entry.unique_id == f"{new_host}:{new_port}"
    assert hass.config_entries.async_get_entry(entry_id) is entry
    create_connection.assert_awaited_once()


@pytest.mark.parametrize(
    ("initial_bundle", "new_bundle", "expected_bundle"),
    [
        pytest.param("empty", "first", "first", id="add"),
        pytest.param("first", "second", "second", id="replace"),
        pytest.param("first", "empty", "empty", id="clear"),
        pytest.param("first", "whitespace", "empty", id="clear-with-whitespace"),
    ],
)
@pytest.mark.usefixtures("verify_pem_parsing_off_loop")
async def test_reconfigure_ca_certificates(
    hass: HomeAssistant,
    certificate_pem: str,
    ca_certificate: x509.Certificate,
    initial_bundle: str,
    new_bundle: str,
    expected_bundle: str,
) -> None:
    """Allow adding, replacing, and clearing trusted certificates on an entry."""
    bundles = {
        "empty": "",
        "first": certificate_pem,
        "second": ca_certificate.public_bytes(Encoding.PEM).decode("ascii"),
        "whitespace": " \n\t ",
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_VERIFY_SSL: True,
            CONF_CA_CERTIFICATES: bundles[initial_bundle],
        },
        unique_id=f"{HOST}:{PORT}",
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    with patch(
        "homeassistant.components.cert_expiry.config_flow.get_cert_expiry_timestamp"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_VERIFY_SSL: True,
                CONF_CA_CERTIFICATES: bundles[new_bundle],
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_CA_CERTIFICATES] == bundles[expected_bundle]
    assert entry.unique_id == f"{HOST}:{PORT}"


@pytest.mark.parametrize(
    ("side_effect", "error_key"),
    [
        (socket.gaierror(), "resolve_failed"),
        (TimeoutError, "connection_timeout"),
        (ConnectionRefusedError, "connection_refused"),
        (ConnectionResetError, "connection_reset"),
    ],
)
async def test_reconfigure_validation_failure_recovers(
    hass: HomeAssistant, side_effect: Exception, error_key: str
) -> None:
    """Test the reconfigure form re-shows on failure then recovers on retry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: HOST, CONF_PORT: PORT},
        unique_id=f"{HOST}:{PORT}",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new_host = "new.example.com"
    new_port = 8443

    with patch(
        "homeassistant.components.cert_expiry.helper.async_get_cert",
        side_effect=side_effect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: new_host, CONF_PORT: new_port},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {CONF_HOST: error_key}
    assert entry.data[CONF_HOST] == HOST
    assert entry.data[CONF_PORT] == PORT

    with patch(
        "homeassistant.components.cert_expiry.config_flow.get_cert_expiry_timestamp"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: new_host, CONF_PORT: new_port},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == new_host
    assert entry.data[CONF_PORT] == new_port
    assert entry.unique_id == f"{new_host}:{new_port}"


async def test_reconfigure_already_exists(hass: HomeAssistant) -> None:
    """Test reconfiguration aborts when target host:port matches another entry."""
    other_host = "other.example.com"
    other_port = 8443
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: other_host, CONF_PORT: other_port},
        unique_id=f"{other_host}:{other_port}",
    ).add_to_hass(hass)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: HOST, CONF_PORT: PORT},
        unique_id=f"{HOST}:{PORT}",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: other_host, CONF_PORT: other_port},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
    assert entry.data[CONF_PORT] == PORT
