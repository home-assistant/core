"""Test repairs for MQTT."""

from collections.abc import Awaitable, Callable, Coroutine
from copy import deepcopy
import dataclasses
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from cryptography.x509.oid import NameOID
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.components.mqtt.common import (
    MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
    async_fire_mqtt_message,
)
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.plugins import ClientSessionGenerator
from pytest_homeassistant.typing import MqttMockHAClientGenerator, MqttMockPahoClient

from homeassistant.components.hassio import AddonError
from homeassistant.components.mqtt import MqttService
from homeassistant.components.mqtt.const import (
    CONF_BROKER,
    CONF_CERTIFICATE,
    CONF_CERTIFICATE_FILE,
    CONF_CLIENT_CERT,
    CONF_CLIENT_CERT_FILE,
    CONF_CLIENT_KEY,
    CONF_CLIENT_KEY_FILE,
    DOMAIN,
)
from homeassistant.components.mqtt.repairs import CLIENT_CERTIFICATE_ISSUES
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import parse_yaml


async def help_setup_yaml(hass: HomeAssistant, config: dict[str, str]) -> None:
    """Help to set up an exported MQTT device via YAML."""
    with patch(
        "homeassistant.config.load_yaml_config_file",
        return_value=parse_yaml(config["yaml"]),
    ):
        await hass.services.async_call(
            DOMAIN,
            MqttService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()


async def help_setup_discovery(hass: HomeAssistant, config: dict[str, str]) -> None:
    """Help to set up an exported MQTT device via YAML."""
    async_fire_mqtt_message(
        hass, config["discovery_topic"], config["discovery_payload"]
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def help_export_config(
    hass: HomeAssistant, flow_id: str, flow_step: str
) -> dict[str, str]:
    """Help to export an MQTT device from an open subentry reconfigure flow."""
    result = await hass.config_entries.subentries.async_configure(
        flow_id,
        {"next_step_id": "export"},
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "export"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": flow_step},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == flow_step
    assert result["description_placeholders"] == {
        "url": "https://www.home-assistant.io/integrations/mqtt/"
    }

    # Copy the exported config suggested values for an export
    return {
        field: field.description["suggested_value"]
        for field in result["data_schema"].schema
    }


@pytest.mark.parametrize(
    "mqtt_config_subentries_data",
    [
        (
            ConfigSubentryData(
                data=MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
                subentry_type="device",
                title="Mock subentry",
            ),
        )
    ],
)
@pytest.mark.parametrize(
    ("flow_step", "setup_helper", "translation_key"),
    [
        ("export_yaml", help_setup_yaml, "subentry_migration_yaml"),
        ("export_discovery", help_setup_discovery, "subentry_migration_discovery"),
    ],
)
async def test_subentry_reconfigure_export_settings(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
    flow_step: str,
    setup_helper: Coroutine[Any, Any, None],
    translation_key: str,
) -> None:
    """Test the subentry ConfigFlow YAML export with migration to YAML."""
    await mqtt_mock_entry()
    config_entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    subentry_id: str
    subentry: ConfigSubentry
    subentry_id, subentry = next(iter(config_entry.subentries.items()))
    result = await config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # assert we have a device for the subentry
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry_id), config_entry.entry_id
    )
    assert device.config_subentry_id == subentry_id
    assert device is not None

    # assert we entity for all subentry components
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 2

    # assert menu options, we have the option to export
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "delete_entity",
        "device",
        "availability",
        "export",
    ]

    suggested_values_from_schema = await help_export_config(
        hass, result["flow_id"], flow_step
    )
    #  Try to set up the exported config with a changed device name
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)
    await setup_helper(hass, suggested_values_from_schema)

    # Assert the subentry device was not effected by the exported configs
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry_id), config_entry.entry_id
    )
    assert device.config_subentry_id == subentry_id
    assert device is not None

    # Assert a repair flow was created
    # This happens when the exported device identifier was detected
    # The subentry ID is used as device identifier
    assert len(events) == 1
    issue_id = events[0].data["issue_id"]
    repair_issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert repair_issue.translation_key == translation_key
    assert repair_issue.config_entry_id == config_entry.entry_id
    assert repair_issue.config_subentry_id == subentry_id

    client = await hass_client()

    data = await start_repair_fix_flow(client, DOMAIN, issue_id)

    flow_id = data["flow_id"]
    assert data["description_placeholders"] == {"name": "Milk notifier"}
    assert data["step_id"] == "confirm"

    data = await process_repair_fix_flow(client, flow_id)
    assert data["type"] == "create_entry"

    # Assert the subentry is removed and no other entity has linked the device
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry_id), config_entry.entry_id
    )
    assert device is None

    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(config_entry.subentries) == 0
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    #  Try to set up the exported config again
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)
    await setup_helper(hass, suggested_values_from_schema)
    assert len(events) == 0

    # The MQTT device was now set up from the new source
    await hass.async_block_till_done(wait_background_tasks=True)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, subentry_id), config_entry.entry_id
    )
    assert device.config_subentry_id is None
    assert device is not None


def _generate_certificate(
    not_valid_after: datetime, not_valid_before: datetime | None = None
) -> tuple[bytes, bytes]:
    """Generate a self signed PEM encoded certificate and private key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mqtt-client")])
    if not_valid_before is None:
        not_valid_before = min(dt_util.utcnow(), not_valid_after - timedelta(days=90))
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_valid_before)
        .not_valid_after(not_valid_after)
        .sign(key, hashes.SHA256())
    )
    return (
        certificate.public_bytes(Encoding.PEM),
        key.private_bytes(
            Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()
        ),
    )


# cryptography caches the datetime class it sees first. Generate a certificate
# before a test freezes the time, as the frozen time replaces the datetime class.
_generate_certificate(dt_util.utcnow() + timedelta(days=1))


def _install_certificate(
    cert_dir: Path, not_valid_after: datetime, not_valid_before: datetime | None = None
) -> tuple[bytes, bytes]:
    """Install a client certificate and private key file."""
    certificate, key = _generate_certificate(not_valid_after, not_valid_before)
    (cert_dir / "client.crt").write_bytes(certificate)
    (cert_dir / "client.key").write_bytes(key)
    return certificate, key


def _certificate_file_data(cert_dir: Path) -> dict[str, Any]:
    """Return the entry data to load the client certificate from files."""
    return {
        CONF_CERTIFICATE: "auto",
        CONF_CLIENT_CERT_FILE: str(cert_dir / "client.crt"),
        CONF_CLIENT_KEY_FILE: str(cert_dir / "client.key"),
    }


async def _async_setup_entry(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    data: dict[str, Any],
) -> MockConfigEntry:
    """Set up the MQTT entry with the client certificate settings."""
    entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        entry, data={CONF_BROKER: "mock-broker"} | data
    )
    await mqtt_mock_entry()
    return entry


async def _async_advance_one_day(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Advance the time to trigger the daily certificate check."""
    freezer.tick(timedelta(days=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _client_certificate_issues(issue_registry: ir.IssueRegistry) -> list[ir.IssueEntry]:
    """Return the client certificate issues."""
    return [
        issue
        for issue_id in CLIENT_CERTIFICATE_ISSUES
        if (issue := issue_registry.async_get_issue(DOMAIN, issue_id)) is not None
    ]


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({CONF_CERTIFICATE: "auto"}, id="no_client_certificate"),
        pytest.param(
            {
                CONF_CERTIFICATE: "auto",
                CONF_CLIENT_CERT: "invalid",
                CONF_CLIENT_KEY: "invalid",
            },
            id="invalid_uploaded_certificate",
        ),
        pytest.param(
            {
                CONF_CERTIFICATE: "auto",
                CONF_CLIENT_CERT_FILE: "/ssl/mqtt/client.crt",
                CONF_CLIENT_KEY_FILE: "/ssl/mqtt/client.key",
            },
            id="missing_certificate_file",
        ),
    ],
)
async def test_no_loaded_client_certificate(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    data: dict[str, Any],
) -> None:
    """Test a stale issue is removed when no client certificate is loaded."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "client_certificate_expiring",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="client_certificate_expiring",
        translation_placeholders={"broker": "mock-broker", "expiry": "2026-11-04"},
    )
    await _async_setup_entry(hass, mqtt_mock_entry, data)
    assert not _client_certificate_issues(issue_registry)


async def test_client_certificate_tls_disabled(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    tmp_path: Path,
) -> None:
    """Test no issue is created for a client certificate that is not used."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "client_certificate_expiring",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="client_certificate_expiring",
        translation_placeholders={"broker": "mock-broker", "expiry": "2026-11-04"},
    )
    expiry = dt_util.utcnow() + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    # Without a CA certificate TLS is disabled, so the client certificate is not used
    data = _certificate_file_data(tmp_path)
    data.pop(CONF_CERTIFICATE)
    await _async_setup_entry(hass, mqtt_mock_entry, data)
    assert not _client_certificate_issues(issue_registry)


@pytest.mark.parametrize(
    ("valid_days", "issue_id", "severity"),
    [
        pytest.param(
            10,
            "client_certificate_expiring",
            ir.IssueSeverity.WARNING,
            id="expires_soon",
        ),
        pytest.param(
            -1, "client_certificate_expired", ir.IssueSeverity.ERROR, id="expired"
        ),
    ],
)
async def test_uploaded_client_certificate_expiring(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    valid_days: int,
    issue_id: str,
    severity: ir.IssueSeverity,
) -> None:
    """Test an issue is created when an uploaded client certificate expires soon."""
    expiry = dt_util.utcnow() + timedelta(days=valid_days)
    certificate, key = _generate_certificate(expiry)
    entry = await _async_setup_entry(
        hass,
        mqtt_mock_entry,
        {
            CONF_CERTIFICATE: "auto",
            CONF_CLIENT_CERT: certificate.decode(),
            CONF_CLIENT_KEY: key.decode(),
        },
    )

    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == issue_id
    assert issue.translation_key == issue_id
    assert issue.is_fixable is False
    assert issue.severity is severity
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_placeholders == {
        "broker": "mock-broker",
        "expiry": expiry.date().isoformat(),
    }

    # The issue is removed when the entry is unloaded
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not _client_certificate_issues(issue_registry)


@pytest.mark.parametrize(
    ("valid_days_before", "valid_days_after", "issue_created"),
    [
        # A certificate valid for 9 days gets a warning in the last 3 days
        pytest.param(1, 8, False, id="short_lived_not_expiring"),
        pytest.param(7, 2, True, id="short_lived_expiring"),
    ],
)
async def test_short_lived_client_certificate_expiring(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    valid_days_before: int,
    valid_days_after: int,
    issue_created: bool,
) -> None:
    """Test the warning window is shorter for short-lived certificates."""
    now = dt_util.utcnow()
    certificate, key = _generate_certificate(
        now + timedelta(days=valid_days_after), now - timedelta(days=valid_days_before)
    )
    await _async_setup_entry(
        hass,
        mqtt_mock_entry,
        {
            CONF_CERTIFICATE: "auto",
            CONF_CLIENT_CERT: certificate.decode(),
            CONF_CLIENT_KEY: key.decode(),
        },
    )
    assert bool(_client_certificate_issues(issue_registry)) is issue_created


async def test_client_certificate_file_expiring(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Test the daily check creates an issue when the certificate expires soon."""
    expiry = dt_util.utcnow() + timedelta(days=31, hours=12)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    await _async_setup_entry(hass, mqtt_mock_entry, _certificate_file_data(tmp_path))
    assert not _client_certificate_issues(issue_registry)

    await _async_advance_one_day(hass, freezer)
    assert not _client_certificate_issues(issue_registry)

    # The certificate expires within 30 days, but was not renewed
    await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_file_expiring"
    assert issue.is_fixable is False
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {
        "broker": "mock-broker",
        "expiry": expiry.date().isoformat(),
        "client_cert_file": str(tmp_path / "client.crt"),
    }


def _install_invalid_certificate(cert_dir: Path) -> None:
    """Install an invalid client certificate file."""
    (cert_dir / "client.crt").write_text("invalid")


def _install_invalid_key(cert_dir: Path) -> None:
    """Install an invalid private key file."""
    (cert_dir / "client.key").write_text("invalid")


def _install_mismatching_key(cert_dir: Path) -> None:
    """Install a private key that does not match the client certificate."""
    _, key = _generate_certificate(dt_util.utcnow() + timedelta(days=90))
    (cert_dir / "client.key").write_bytes(key)


def _install_invalid_ca_certificate(cert_dir: Path) -> None:
    """Install an invalid CA certificate file."""
    (cert_dir / "ca.crt").write_text("invalid")


@pytest.mark.parametrize(
    ("install_invalid_files", "translation_key", "file_placeholders"),
    [
        pytest.param(
            _install_invalid_certificate,
            "client_certificate_file_invalid",
            {},
            id="invalid_certificate",
        ),
        pytest.param(
            _install_invalid_key,
            "client_key_file_invalid",
            {"client_key_file": "client.key"},
            id="invalid_key",
        ),
        pytest.param(
            _install_mismatching_key,
            "client_certificate_key_mismatch",
            {"client_key_file": "client.key"},
            id="mismatching_key",
        ),
        pytest.param(
            _install_invalid_ca_certificate,
            "ca_certificate_file_invalid",
            {"ca_cert_file": "ca.crt"},
            id="invalid_ca_certificate",
        ),
    ],
)
async def test_installed_certificate_files_invalid(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
    install_invalid_files: Callable[[Path], None],
    translation_key: str,
    file_placeholders: dict[str, str],
) -> None:
    """Test an issue is created when invalid certificate files are installed."""
    expiry = dt_util.utcnow() + timedelta(days=10)
    certificate, _ = await hass.async_add_executor_job(
        _install_certificate, tmp_path, expiry
    )
    # Use the client certificate as a valid CA certificate
    await hass.async_add_executor_job((tmp_path / "ca.crt").write_bytes, certificate)
    await _async_setup_entry(
        hass,
        mqtt_mock_entry,
        _certificate_file_data(tmp_path)
        | {CONF_CERTIFICATE_FILE: str(tmp_path / "ca.crt")},
    )
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_file_expiring"

    await hass.async_add_executor_job(install_invalid_files, tmp_path)
    await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == translation_key
    assert issue.translation_key == translation_key
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {
        "broker": "mock-broker",
        "expiry": expiry.date().isoformat(),
        "client_cert_file": str(tmp_path / "client.crt"),
    } | {key: str(tmp_path / file) for key, file in file_placeholders.items()}


@pytest.mark.parametrize(
    ("patch_target", "patch_kwargs", "translation_key", "file_placeholders"),
    [
        pytest.param(
            "homeassistant.components.mqtt.repairs.load_pem_private_key",
            {"side_effect": UnsupportedAlgorithm("Unsupported key algorithm")},
            "client_key_file_invalid",
            {"client_key_file": "client.key"},
            id="unsupported_key_algorithm",
        ),
        pytest.param(
            "homeassistant.components.mqtt.repairs.SSLContext",
            {
                "return_value.load_cert_chain.side_effect": FileNotFoundError(
                    2, "No such file"
                )
            },
            "client_certificate_file_invalid",
            {},
            id="file_replaced_while_checking",
        ),
    ],
)
async def test_installed_certificate_files_check_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
    patch_target: str,
    patch_kwargs: dict[str, Exception],
    translation_key: str,
    file_placeholders: dict[str, str],
) -> None:
    """Test errors while checking the installed certificate files create an issue."""
    expiry = dt_util.utcnow() + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    await _async_setup_entry(hass, mqtt_mock_entry, _certificate_file_data(tmp_path))

    with patch(patch_target, **patch_kwargs):
        await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == translation_key
    assert issue.translation_placeholders == {
        "broker": "mock-broker",
        "expiry": expiry.date().isoformat(),
        "client_cert_file": str(tmp_path / "client.crt"),
    } | {key: str(tmp_path / file) for key, file in file_placeholders.items()}


async def test_client_certificate_renewed_during_setup(
    hass: HomeAssistant,
    mqtt_client_mock: MqttMockPahoClient,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    tmp_path: Path,
) -> None:
    """Test the check tracks the certificate that was loaded for TLS."""
    expiry = dt_util.utcnow() + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    # Renew the certificate right after it was loaded for TLS
    mqtt_client_mock.tls_set.side_effect = lambda *args, **kwargs: _install_certificate(
        tmp_path, expiry + timedelta(days=90)
    )
    await _async_setup_entry(hass, mqtt_mock_entry, _certificate_file_data(tmp_path))

    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_renewed"
    assert issue.translation_placeholders == {
        "broker": "mock-broker",
        "expiry": expiry.date().isoformat(),
        "client_cert_file": str(tmp_path / "client.crt"),
    }


async def test_renewed_client_certificate_not_yet_valid(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Test no reload is offered for a renewed certificate that is not valid yet."""
    start = dt_util.utcnow()
    expiry = start + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    await _async_setup_entry(hass, mqtt_mock_entry, _certificate_file_data(tmp_path))

    await hass.async_add_executor_job(
        _install_certificate,
        tmp_path,
        expiry + timedelta(days=90),
        start + timedelta(days=5),
    )
    await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_file_expiring"
    assert issue.is_fixable is False


def _keep_certificate(cert_dir: Path, expiry: datetime) -> None:
    """Keep the installed certificate files."""


def _install_renewed_certificate(cert_dir: Path, expiry: datetime) -> None:
    """Install a renewed client certificate and private key file."""
    _install_certificate(cert_dir, expiry + timedelta(days=90))


def _install_same_expiry_certificate(cert_dir: Path, expiry: datetime) -> None:
    """Install a client certificate that expires with the loaded certificate."""
    _install_certificate(cert_dir, expiry)


def _install_invalid_key_file(cert_dir: Path, expiry: datetime) -> None:
    """Install an invalid private key file."""
    _install_invalid_key(cert_dir)


def _install_soon_expired_replacement(cert_dir: Path, expiry: datetime) -> None:
    """Install a replacement certificate that expires 5 days after the loaded one."""
    _install_certificate(cert_dir, expiry + timedelta(days=5))


@pytest.mark.parametrize(
    ("first_change", "first_issue_id", "second_change", "days", "second_issue_id"),
    [
        pytest.param(
            _keep_certificate,
            "client_certificate_file_expiring",
            _install_renewed_certificate,
            1,
            "client_certificate_renewed",
            id="expiring_to_renewed",
        ),
        pytest.param(
            _keep_certificate,
            "client_certificate_file_expiring",
            _keep_certificate,
            10,
            "client_certificate_expired",
            id="expiring_to_expired",
        ),
        pytest.param(
            _install_renewed_certificate,
            "client_certificate_renewed",
            _install_same_expiry_certificate,
            1,
            "client_certificate_file_expiring",
            id="renewed_to_expiring",
        ),
        pytest.param(
            _install_invalid_key_file,
            "client_key_file_invalid",
            _install_same_expiry_certificate,
            1,
            "client_certificate_file_expiring",
            id="invalid_to_expiring",
        ),
        pytest.param(
            _install_invalid_key_file,
            "client_key_file_invalid",
            _keep_certificate,
            10,
            "client_certificate_expired",
            id="invalid_to_expired",
        ),
        pytest.param(
            _keep_certificate,
            "client_certificate_file_expiring",
            _install_soon_expired_replacement,
            20,
            "client_certificate_expired",
            id="expiring_to_expired_with_expired_replacement",
        ),
    ],
)
async def test_ignored_issue_does_not_hide_other_problem(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
    first_change: Callable[[Path, datetime], None],
    first_issue_id: str,
    second_change: Callable[[Path, datetime], None],
    days: int,
    second_issue_id: str,
) -> None:
    """Test ignoring a certificate issue does not hide a different problem."""
    expiry = dt_util.utcnow() + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    await _async_setup_entry(hass, mqtt_mock_entry, _certificate_file_data(tmp_path))

    await hass.async_add_executor_job(first_change, tmp_path, expiry)
    await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == first_issue_id
    issue_registry.async_ignore(DOMAIN, first_issue_id, True)

    await hass.async_add_executor_job(second_change, tmp_path, expiry)
    freezer.tick(timedelta(days=days))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == second_issue_id
    assert issue.dismissed_version is None


async def test_ignored_issue_stays_ignored(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Test an ignored issue stays ignored while the problem lasts."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "client_certificate_file_expiring",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="client_certificate_file_expiring",
        translation_placeholders={
            "broker": "mock-broker",
            "expiry": "2026-11-04",
            "client_cert_file": str(tmp_path / "client.crt"),
        },
    )
    issue_registry.async_ignore(DOMAIN, "client_certificate_file_expiring", True)
    # An ignored issue is restored as an inactive issue after a restart
    issue = issue_registry.async_get_issue(DOMAIN, "client_certificate_file_expiring")
    assert issue is not None
    issue_registry.issues[(DOMAIN, "client_certificate_file_expiring")] = (
        dataclasses.replace(issue, active=False, severity=None, translation_key=None)
    )

    expiry = dt_util.utcnow() + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    await _async_setup_entry(hass, mqtt_mock_entry, _certificate_file_data(tmp_path))
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_file_expiring"
    assert issue.active
    assert issue.dismissed_version is not None

    await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_file_expiring"
    assert issue.dismissed_version is not None


async def test_renewed_client_certificate_reload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Test the repair flow reloads MQTT when a renewed certificate is installed."""
    assert await async_setup_component(hass, "repairs", {})
    start = dt_util.utcnow()
    expiry = start + timedelta(days=10)
    await hass.async_add_executor_job(_install_certificate, tmp_path, expiry)
    entry = await _async_setup_entry(
        hass, mqtt_mock_entry, _certificate_file_data(tmp_path)
    )

    await hass.async_add_executor_job(
        _install_certificate, tmp_path, expiry + timedelta(days=90)
    )
    await _async_advance_one_day(hass, freezer)
    [issue] = _client_certificate_issues(issue_registry)
    assert issue.issue_id == "client_certificate_renewed"
    assert issue.is_fixable is True
    assert issue.severity is ir.IssueSeverity.WARNING

    # Move back in time, so the access token of the test client is still valid
    freezer.move_to(start)
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "client_certificate_renewed")
    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {
        "broker": "mock-broker",
        "expiry": expiry.date().isoformat(),
        "client_cert_file": str(tmp_path / "client.crt"),
    }

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as mock_reload:
        data = await process_repair_fix_flow(client, data["flow_id"])
        assert data["type"] == "create_entry"
        await hass.async_block_till_done(wait_background_tasks=True)
    mock_reload.assert_called_once_with(entry.entry_id)

    # The renewed certificate is loaded after the reload
    assert entry.state is ConfigEntryState.LOADED
    assert not _client_certificate_issues(issue_registry)


async def _remove_subentry(
    hass: HomeAssistant, config_entry: MockConfigEntry, subentry_id: str
) -> None:
    assert hass.config_entries.async_remove_subentry(config_entry, subentry_id)


async def _remove_config_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, subentry_id: str
) -> None:
    await hass.config_entries.async_remove(config_entry.entry_id)


@pytest.mark.parametrize(
    "mqtt_config_subentries_data",
    [
        (
            ConfigSubentryData(
                data=MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
                subentry_type="device",
                title="Mock subentry",
            ),
        )
    ],
)
@pytest.mark.parametrize(
    ("flow_step", "setup_helper"),
    [
        pytest.param("export_yaml", help_setup_yaml, id="yaml"),
        pytest.param("export_discovery", help_setup_discovery, id="discovery"),
    ],
)
@pytest.mark.parametrize(
    "remove",
    [
        pytest.param(_remove_subentry, id="remove_subentry"),
        pytest.param(_remove_config_entry, id="remove_config_entry"),
    ],
)
async def test_subentry_migration_issue_removed(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    flow_step: str,
    setup_helper: Callable[[HomeAssistant, dict[str, str]], Awaitable[None]],
    remove: Callable[[HomeAssistant, MockConfigEntry, str], Awaitable[None]],
) -> None:
    """Test the migration issue is removed with its subentry or config entry."""
    await mqtt_mock_entry()
    config_entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    subentry_id = next(iter(config_entry.subentries))
    result = await config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    suggested_values_from_schema = await help_export_config(
        hass, result["flow_id"], flow_step
    )
    await setup_helper(hass, suggested_values_from_schema)

    # The subentry ID is used as issue ID
    assert (issue := issue_registry.async_get_issue(DOMAIN, subentry_id))
    assert issue.config_entry_id == config_entry.entry_id
    assert issue.config_subentry_id == subentry_id

    await remove(hass, config_entry, subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, subentry_id) is None


ADDON_DISCOVERY = {
    "host": "core-mosquitto",
    "port": 1884,
    "username": "mock-user",
    "password": "mock-pass",
}
SOCKET_ENTRY_DATA = {
    CONF_BROKER: "core-mosquitto",
    "port": 1883,
    "username": "old-user",
    "password": "old-pass",
    "socket": "/share/core-mosquitto/mosquitto.sock",
    "use_unix_socket": True,
}


@pytest.mark.parametrize(
    ("discovery", "addon_error", "expected_type", "expected_data"),
    [
        pytest.param(
            ADDON_DISCOVERY,
            None,
            "create_entry",
            {
                CONF_BROKER: "core-mosquitto",
                "port": 1884,
                "username": "mock-user",
                "password": "mock-pass",
                "socket": "/share/core-mosquitto/mosquitto.sock",
                "use_unix_socket": False,
            },
            id="switch_to_network",
        ),
        pytest.param(
            ADDON_DISCOVERY,
            AddonError,
            "abort",
            SOCKET_ENTRY_DATA,
            id="discovery_unavailable",
        ),
        pytest.param(
            ADDON_DISCOVERY | {"host": "other-broker"},
            None,
            "abort",
            SOCKET_ENTRY_DATA,
            id="broker_changed",
        ),
        pytest.param(
            {k: v for k, v in ADDON_DISCOVERY.items() if k != "password"},
            None,
            "abort",
            SOCKET_ENTRY_DATA,
            id="credentials_missing",
        ),
    ],
)
async def test_unix_socket_unavailable_fix_flow(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
    discovery: dict[str, Any],
    addon_error: type[Exception] | None,
    expected_type: str,
    expected_data: dict[str, Any],
) -> None:
    """Test the repair flow switches the MQTT connection back to the network."""
    assert await async_setup_component(hass, "repairs", {})
    entry = await _async_setup_entry(hass, mqtt_mock_entry, SOCKET_ENTRY_DATA)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "unix_socket_unavailable",
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        data={"entry_id": entry.entry_id, "host": "core-mosquitto"},
        translation_key="unix_socket_unavailable",
        translation_placeholders={"broker": "core-mosquitto"},
    )
    addon_manager = MagicMock()
    addon_manager.async_get_addon_discovery_info = AsyncMock(
        return_value=discovery, side_effect=addon_error
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "unix_socket_unavailable")
    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {"broker": "core-mosquitto"}

    with patch(
        "homeassistant.components.mqtt.repairs.get_addon_manager",
        return_value=addon_manager,
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert data["type"] == expected_type
    assert dict(entry.data) == expected_data


SOCKET_PATH = "/share/core-mosquitto/mosquitto.sock"
NETWORK_ENTRY_DATA = {
    CONF_BROKER: "core-mosquitto",
    "port": 1884,
    "username": "mock-user",
    "password": "mock-pass",
}
SOCKET_DISCOVERY = ADDON_DISCOVERY | {"socket": SOCKET_PATH}
SWITCHED_TO_SOCKET_DATA = NETWORK_ENTRY_DATA | {
    "socket": SOCKET_PATH,
    "use_unix_socket": True,
}


def _addon_manager(
    discovery: dict[str, Any], addon_error: type[Exception] | None
) -> MagicMock:
    """Return a mocked add-on manager."""
    addon_manager = MagicMock()
    addon_manager.async_get_addon_discovery_info = AsyncMock(
        return_value=discovery, side_effect=addon_error
    )
    return addon_manager


@pytest.mark.parametrize(
    (
        "entry_data",
        "discovery",
        "addon_error",
        "socket_exists",
        "hassio",
        "issue_created",
    ),
    [
        pytest.param(
            NETWORK_ENTRY_DATA, SOCKET_DISCOVERY, None, True, True, True, id="offered"
        ),
        pytest.param(
            NETWORK_ENTRY_DATA, ADDON_DISCOVERY, None, True, True, False, id="no_socket"
        ),
        pytest.param(
            NETWORK_ENTRY_DATA,
            SOCKET_DISCOVERY,
            None,
            False,
            True,
            False,
            id="socket_not_reachable",
        ),
        pytest.param(
            NETWORK_ENTRY_DATA,
            SOCKET_DISCOVERY | {"host": "other-broker"},
            None,
            True,
            True,
            False,
            id="other_broker",
        ),
        pytest.param(
            NETWORK_ENTRY_DATA,
            SOCKET_DISCOVERY | {"port": 1885},
            None,
            True,
            True,
            False,
            id="other_port",
        ),
        pytest.param(
            NETWORK_ENTRY_DATA,
            SOCKET_DISCOVERY | {"username": "other-user"},
            None,
            True,
            True,
            False,
            id="other_user",
        ),
        pytest.param(
            NETWORK_ENTRY_DATA,
            SOCKET_DISCOVERY,
            AddonError,
            True,
            True,
            False,
            id="no_discovery",
        ),
        pytest.param(
            NETWORK_ENTRY_DATA,
            SOCKET_DISCOVERY,
            None,
            True,
            False,
            False,
            id="not_hassio",
        ),
        pytest.param(
            NETWORK_ENTRY_DATA | {"socket": SOCKET_PATH, "use_unix_socket": True},
            SOCKET_DISCOVERY,
            None,
            True,
            True,
            False,
            id="already_using_socket",
        ),
    ],
)
async def test_unix_socket_available_issue(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    entry_data: dict[str, Any],
    discovery: dict[str, Any],
    addon_error: type[Exception] | None,
    socket_exists: bool,
    hassio: bool,
    issue_created: bool,
) -> None:
    """Test the issue is created when the app offers a socket the entry does not use."""
    with (
        patch("homeassistant.components.mqtt.repairs.is_hassio", return_value=hassio),
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(discovery, addon_error),
        ),
        patch("pathlib.Path.is_socket", return_value=socket_exists),
    ):
        await _async_setup_entry(hass, mqtt_mock_entry, entry_data)
        await hass.async_block_till_done(wait_background_tasks=True)

    issue = issue_registry.async_get_issue(DOMAIN, "unix_socket_available")
    assert (issue is not None) is issue_created


async def test_unix_socket_available_issue_removed(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue is removed when the entry uses the unix socket."""
    with (
        patch("homeassistant.components.mqtt.repairs.is_hassio", return_value=True),
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(SOCKET_DISCOVERY, None),
        ),
        patch("pathlib.Path.is_socket", return_value=True),
    ):
        entry = await _async_setup_entry(hass, mqtt_mock_entry, NETWORK_ENTRY_DATA)
        await hass.async_block_till_done(wait_background_tasks=True)
        issue = issue_registry.async_get_issue(DOMAIN, "unix_socket_available")
        assert issue is not None
        assert issue.config_entry_id == entry.entry_id

        hass.config_entries.async_update_entry(
            entry,
            data=entry.data | {"socket": SOCKET_PATH, "use_unix_socket": True},
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, "unix_socket_available") is None


@pytest.mark.parametrize(
    (
        "discovery",
        "addon_error",
        "socket_exists",
        "connect_result",
        "expected_type",
        "expected_data",
    ),
    [
        pytest.param(
            SOCKET_DISCOVERY,
            None,
            True,
            True,
            "create_entry",
            SWITCHED_TO_SOCKET_DATA,
            id="switch_to_socket",
        ),
        pytest.param(
            SOCKET_DISCOVERY,
            None,
            True,
            False,
            "abort",
            NETWORK_ENTRY_DATA,
            id="socket_refuses_connection",
        ),
        pytest.param(
            SOCKET_DISCOVERY,
            None,
            True,
            FileNotFoundError("no certificate"),
            "abort",
            NETWORK_ENTRY_DATA,
            id="connection_test_fails",
        ),
        pytest.param(
            SOCKET_DISCOVERY,
            AddonError,
            True,
            True,
            "abort",
            NETWORK_ENTRY_DATA,
            id="discovery_unavailable",
        ),
        pytest.param(
            SOCKET_DISCOVERY | {"host": "other-broker"},
            None,
            True,
            True,
            "abort",
            NETWORK_ENTRY_DATA,
            id="broker_changed",
        ),
        pytest.param(
            ADDON_DISCOVERY,
            None,
            True,
            True,
            "abort",
            NETWORK_ENTRY_DATA,
            id="socket_not_advertised",
        ),
        pytest.param(
            SOCKET_DISCOVERY,
            None,
            False,
            True,
            "abort",
            NETWORK_ENTRY_DATA,
            id="socket_not_reachable",
        ),
    ],
)
async def test_unix_socket_available_fix_flow(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
    hass_client: ClientSessionGenerator,
    discovery: dict[str, Any],
    addon_error: type[Exception] | None,
    socket_exists: bool,
    connect_result: bool | Exception,
    expected_type: str,
    expected_data: dict[str, Any],
) -> None:
    """Test the repair flow switches the MQTT connection to the unix socket."""
    assert await async_setup_component(hass, "repairs", {})
    entry = await _async_setup_entry(hass, mqtt_mock_entry, NETWORK_ENTRY_DATA)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "unix_socket_available",
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        data={"entry_id": entry.entry_id, "host": "core-mosquitto"},
        translation_key="unix_socket_available",
        translation_placeholders={"broker": "core-mosquitto"},
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "unix_socket_available")
    assert data["step_id"] == "confirm"
    assert data["description_placeholders"] == {"broker": "core-mosquitto"}

    with (
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(discovery, addon_error),
        ),
        patch("pathlib.Path.is_socket", return_value=socket_exists),
        patch(
            "homeassistant.components.mqtt.client.try_connection",
            side_effect=[connect_result],
        ),
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert data["type"] == expected_type
    assert dict(entry.data) == expected_data


async def test_unix_socket_available_fix_flow_probe_without_client_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the socket probe does not use the client ID of the live connection."""
    assert await async_setup_component(hass, "repairs", {})
    entry_data = NETWORK_ENTRY_DATA | {"client_id": "my-client"}
    entry = await _async_setup_entry(hass, mqtt_mock_entry, entry_data)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "unix_socket_available",
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        data={"entry_id": entry.entry_id, "host": "core-mosquitto"},
        translation_key="unix_socket_available",
    )

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "unix_socket_available")
    with (
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(SOCKET_DISCOVERY, None),
        ),
        patch("pathlib.Path.is_socket", return_value=True),
        patch(
            "homeassistant.components.mqtt.client.try_connection",
            return_value=True,
        ) as mock_try_connection,
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert data["type"] == "create_entry"
    assert "client_id" not in mock_try_connection.call_args.args[0]
    assert entry.data["client_id"] == "my-client"


async def test_unix_socket_unavailable_fix_flow_entry_reconfigured(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the repair does not overwrite a broker selected while it was open."""
    assert await async_setup_component(hass, "repairs", {})
    entry = await _async_setup_entry(hass, mqtt_mock_entry, SOCKET_ENTRY_DATA)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "unix_socket_unavailable",
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        data={"entry_id": entry.entry_id, "host": "core-mosquitto"},
        translation_key="unix_socket_unavailable",
        translation_placeholders={"broker": "core-mosquitto"},
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "unix_socket_unavailable")
    reconfigured_data = SOCKET_ENTRY_DATA | {CONF_BROKER: "other-broker"}
    hass.config_entries.async_update_entry(entry, data=reconfigured_data)

    with patch(
        "homeassistant.components.mqtt.repairs.get_addon_manager",
        return_value=_addon_manager(ADDON_DISCOVERY, None),
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert data["type"] == "abort"
    assert data["reason"] == "entry_changed"
    assert dict(entry.data) == reconfigured_data


async def test_unix_socket_available_fix_flow_entry_reconfigured(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the repair does not overwrite a broker selected while it was open."""
    assert await async_setup_component(hass, "repairs", {})
    entry = await _async_setup_entry(hass, mqtt_mock_entry, NETWORK_ENTRY_DATA)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "unix_socket_available",
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        data={"entry_id": entry.entry_id, "host": "core-mosquitto"},
        translation_key="unix_socket_available",
    )
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "unix_socket_available")
    reconfigured_data = NETWORK_ENTRY_DATA | {CONF_BROKER: "other-broker"}
    hass.config_entries.async_update_entry(entry, data=reconfigured_data)

    with (
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(SOCKET_DISCOVERY, None),
        ),
        patch("pathlib.Path.is_socket", return_value=True),
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert data["type"] == "abort"
    assert data["reason"] == "entry_changed"
    assert dict(entry.data) == reconfigured_data


async def test_unix_socket_available_fix_flow_entry_changed_during_probe(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the repair does not overwrite settings changed during the probe."""
    assert await async_setup_component(hass, "repairs", {})
    entry = await _async_setup_entry(hass, mqtt_mock_entry, NETWORK_ENTRY_DATA)
    ir.async_create_issue(
        hass,
        DOMAIN,
        "unix_socket_available",
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        data={"entry_id": entry.entry_id, "host": "core-mosquitto"},
        translation_key="unix_socket_available",
    )
    changed_data = NETWORK_ENTRY_DATA | {"password": "new-pass"}

    executor_job = hass.async_add_executor_job
    mock_try_connection = MagicMock(return_value=True)

    async def _async_executor_job(func: Callable[..., Any], *args: Any) -> Any:
        if func is not mock_try_connection:
            return await executor_job(func, *args)
        hass.config_entries.async_update_entry(entry, data=changed_data)
        return func(*args)

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, "unix_socket_available")
    with (
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(SOCKET_DISCOVERY, None),
        ),
        patch("pathlib.Path.is_socket", return_value=True),
        patch(
            "homeassistant.components.mqtt.client.try_connection",
            mock_try_connection,
        ),
        patch.object(hass, "async_add_executor_job", _async_executor_job),
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert data["type"] == "abort"
    assert data["reason"] == "entry_changed"
    assert dict(entry.data) == changed_data


async def test_unix_socket_available_issue_kept_without_discovery(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue is kept when the discovery is temporarily unavailable."""
    with (
        patch("homeassistant.components.mqtt.repairs.is_hassio", return_value=True),
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(SOCKET_DISCOVERY, None),
        ),
        patch("pathlib.Path.is_socket", return_value=True),
    ):
        entry = await _async_setup_entry(hass, mqtt_mock_entry, NETWORK_ENTRY_DATA)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert issue_registry.async_get_issue(DOMAIN, "unix_socket_available")

    with (
        patch("homeassistant.components.mqtt.repairs.is_hassio", return_value=True),
        patch(
            "homeassistant.components.mqtt.repairs.get_addon_manager",
            return_value=_addon_manager(SOCKET_DISCOVERY, AddonError),
        ),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, "unix_socket_available")
