"""Test config flow."""

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from ssl import PROTOCOL_TLS_CLIENT, SSLError
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch
from uuid import uuid4

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import Discovery
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from cryptography.x509.oid import NameOID
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockMqttReasonCode,
    get_schema_suggested_value,
)
from pytest_homeassistant.components.mqtt.common import (
    MOCK_ALARM_CONTROL_PANEL_LOCAL_CODE_SUBENTRY_DATA,
    MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_SUBENTRY_DATA,
    MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_TEXT_SUBENTRY_DATA,
    MOCK_BINARY_SENSOR_SUBENTRY_DATA,
    MOCK_BUTTON_SUBENTRY_DATA,
    MOCK_CLIMATE_HIGH_LOW_SUBENTRY_DATA,
    MOCK_CLIMATE_NO_TARGET_TEMP_SUBENTRY_DATA,
    MOCK_CLIMATE_SUBENTRY_DATA,
    MOCK_COVER_SUBENTRY_DATA,
    MOCK_DATE_SUBENTRY_DATA,
    MOCK_DATETIME_SUBENTRY_DATA,
    MOCK_FAN_SUBENTRY_DATA,
    MOCK_IMAGE_SUBENTRY_DATA_IMAGE_DATA,
    MOCK_IMAGE_SUBENTRY_DATA_IMAGE_URL,
    MOCK_LIGHT_BASIC_KELVIN_SUBENTRY_DATA,
    MOCK_LIGHT_JSON_SUBENTRY_DATA,
    MOCK_LOCK_SUBENTRY_DATA,
    MOCK_NOTIFY_SUBENTRY_DATA,
    MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
    MOCK_NOTIFY_SUBENTRY_DATA_NO_NAME,
    MOCK_NUMBER_SUBENTRY_DATA_AQI_UNIT_NONE,
    MOCK_NUMBER_SUBENTRY_DATA_CUSTOM_UNIT,
    MOCK_NUMBER_SUBENTRY_DATA_DEVICE_CLASS_UNIT,
    MOCK_NUMBER_SUBENTRY_DATA_NO_UNIT,
    MOCK_NUMBER_SUBENTRY_DATA_NONE_UNIT,
    MOCK_SELECT_SUBENTRY_DATA,
    MOCK_SENSOR_SUBENTRY_DATA,
    MOCK_SENSOR_SUBENTRY_DATA_AQI_UNIT_NONE,
    MOCK_SENSOR_SUBENTRY_DATA_LAST_RESET_TEMPLATE,
    MOCK_SENSOR_SUBENTRY_DATA_STATE_CLASS,
    MOCK_SENSOR_SUBENTRY_DATA_UOM_NONE,
    MOCK_SIREN_SUBENTRY_DATA,
    MOCK_SWITCH_SUBENTRY_DATA,
    MOCK_TEXT_SUBENTRY_DATA,
    MOCK_TIME_SUBENTRY_DATA,
    MOCK_VALVE_SUBENTRY_DATA_POSITION,
    MOCK_VALVE_SUBENTRY_DATA_STATE,
    MOCK_WATER_HEATER_SUBENTRY_DATA,
)
from pytest_homeassistant.typing import MqttMockHAClientGenerator, MqttMockPahoClient

from homeassistant import config_entries
from homeassistant.components import mqtt
from homeassistant.components.hassio import AddonError
from homeassistant.components.mqtt.config_flow import (
    CONF_CLIENT_KEY_PASSWORD,
    OTHER_SETTINGS,
    PWD_NOT_CHANGED,
    SET_CA_CERT,
    SET_CLIENT_CERT,
    TRANSLATION_DESCRIPTION_PLACEHOLDERS,
)
from homeassistant.components.mqtt.const import (
    CONF_CERTIFICATE_FILE,
    CONF_CLIENT_CERT_FILE,
    CONF_CLIENT_KEY_FILE,
    CONF_DISCOVERY_QOS,
    CONF_SOCKET,
    CONF_USE_UNIX_SOCKET,
    DOMAIN,
)
from homeassistant.components.mqtt.models import DATA_MQTT
from homeassistant.components.mqtt.util import learn_more_url
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.const import CONF_CLIENT_ID, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    selector,
)
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.util import dt as dt_util

ADD_ON_DISCOVERY_INFO = {
    "addon": "Mosquitto Mqtt Broker",
    "host": "core-mosquitto",
    "port": 1883,
    "username": "mock-user",
    "password": "mock-pass",
    "protocol": "3.1.1",
    "ssl": False,
}
SOCKET_PATH = "/path/to/core-mosquitto/mosquitto.sock"
ADD_ON_SOCKET_DISCOVERY_INFO = ADD_ON_DISCOVERY_INFO | {"socket": SOCKET_PATH}
ADD_ON_TCP_ENTRY_DATA = {
    "broker": "core-mosquitto",
    "port": 1883,
    "username": "mock-user",
    "password": "mock-pass",
}
ADD_ON_TCP_SOCKET_ENTRY_DATA = ADD_ON_TCP_ENTRY_DATA | {"socket": SOCKET_PATH}
ADD_ON_SOCKET_ENTRY_DATA = ADD_ON_TCP_SOCKET_ENTRY_DATA | {"use_unix_socket": True}

MOCK_BROKER_FORM_DATA = {
    mqtt.CONF_BROKER: "127.0.0.1",
    CONF_PORT: "1883",
    OTHER_SETTINGS: {
        mqtt.CONF_TRANSPORT: "tcp",
        SET_CLIENT_CERT: False,
        SET_CA_CERT: "off",
    },
}
MOCK_BROKER_ENTRY_DATA = {
    "broker": "127.0.0.1",
    "port": 1883,
    "transport": "tcp",
}

MOCK_CA_CERT = (
    b"-----BEGIN CERTIFICATE-----\n"
    b"## mock CA certificate file ##"
    b"\n-----END CERTIFICATE-----\n"
)
MOCK_GENERIC_CERT = (
    b"-----BEGIN CERTIFICATE-----\n"
    b"## mock generic certificate file ##"
    b"\n-----END CERTIFICATE-----\n"
)
MOCK_CA_CERT_DER = b"## mock DER formatted CA certificate file ##\n"
MOCK_CLIENT_CERT = (
    b"-----BEGIN CERTIFICATE-----\n"
    b"## mock client certificate file ##"
    b"\n-----END CERTIFICATE-----\n"
)
MOCK_CLIENT_CERT_DER = b"## mock DER formatted client certificate file ##\n"
MOCK_CLIENT_KEY = (
    b"-----BEGIN PRIVATE KEY-----\n"
    b"## mock client key file ##"
    b"\n-----END PRIVATE KEY-----"
)
MOCK_EC_CLIENT_KEY = (
    b"-----BEGIN EC PRIVATE KEY-----\n"
    b"## mock client key file ##"
    b"\n-----END EC PRIVATE KEY-----"
)
MOCK_RSA_CLIENT_KEY = (
    b"-----BEGIN RSA PRIVATE KEY-----\n"
    b"## mock client key file ##"
    b"\n-----END RSA PRIVATE KEY-----"
)
MOCK_ENCRYPTED_CLIENT_KEY = (
    b"-----BEGIN ENCRYPTED PRIVATE KEY-----\n"
    b"## mock client key file ##\n"
    b"-----END ENCRYPTED PRIVATE KEY-----"
)
MOCK_CLIENT_KEY_DER = b"## mock DER formatted key file ##\n"
MOCK_ENCRYPTED_CLIENT_KEY_DER = b"## mock DER formatted encrypted key file ##\n"


MOCK_ENTRY_OPTIONS = {
    mqtt.CONF_DISCOVERY: True,
    mqtt.CONF_BIRTH_MESSAGE: {
        mqtt.ATTR_TOPIC: "ha_state/online",
        mqtt.ATTR_PAYLOAD: "online",
        mqtt.ATTR_QOS: 1,
        mqtt.ATTR_RETAIN: True,
    },
    mqtt.CONF_WILL_MESSAGE: {
        mqtt.ATTR_TOPIC: "ha_state/offline",
        mqtt.ATTR_PAYLOAD: "offline",
        mqtt.ATTR_QOS: 2,
        mqtt.ATTR_RETAIN: False,
    },
}


@pytest.fixture(autouse=True)
def mock_finish_setup() -> Generator[MagicMock]:
    """Mock out the finish setup method."""
    with patch(
        "homeassistant.components.mqtt.MQTT.async_connect", return_value=True
    ) as mock_finish:
        yield mock_finish


async def async_start_broker_flow(
    hass: HomeAssistant, connection: str = "broker"
) -> ConfigFlowResult:
    """Start the user flow and choose how to connect."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "connection"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": connection}
    )


async def async_start_reconfigure_broker_flow(
    hass: HomeAssistant, entry: MockConfigEntry, connection: str = "broker"
) -> ConfigFlowResult:
    """Start the reconfigure flow and choose how to connect."""
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": connection}
    )


@pytest.fixture
def mock_client_cert_check_fail() -> Generator[MagicMock]:
    """Mock the client certificate check."""
    with patch(
        "homeassistant.components.mqtt.config_flow.load_pem_x509_certificate",
        side_effect=ValueError,
    ) as mock_cert_check:
        yield mock_cert_check


@pytest.fixture
def mock_client_key_check_fail() -> Generator[MagicMock]:
    """Mock the client key file check."""
    with patch(
        "homeassistant.components.mqtt.config_flow.load_pem_private_key",
        side_effect=ValueError,
    ) as mock_key_check:
        yield mock_key_check


@pytest.fixture
def mock_context_client_key() -> bytes:
    """Mock the client key in the moched ssl context."""
    return MOCK_CLIENT_KEY


@pytest.fixture
def mock_ssl_context(mock_context_client_key: bytes) -> Generator[dict[str, MagicMock]]:
    """Mock the SSL context used to load the cert chain and to load verify locations."""
    with (
        patch("homeassistant.components.mqtt.config_flow.SSLContext") as mock_context,
        patch(
            "homeassistant.components.mqtt.config_flow.load_pem_private_key"
        ) as mock_pem_key_check,
        patch(
            "homeassistant.components.mqtt.config_flow.load_der_private_key"
        ) as mock_der_key_check,
        patch(
            "homeassistant.components.mqtt.config_flow.load_pem_x509_certificate"
        ) as mock_pem_cert_check,
        patch(
            "homeassistant.components.mqtt.config_flow.load_der_x509_certificate"
        ) as mock_der_cert_check,
    ):
        mock_pem_key_check().private_bytes.return_value = mock_context_client_key
        mock_pem_cert_check().public_bytes.return_value = MOCK_GENERIC_CERT
        mock_der_key_check().private_bytes.return_value = mock_context_client_key
        mock_der_cert_check().public_bytes.return_value = MOCK_GENERIC_CERT
        yield {
            "context": mock_context,
            "load_der_private_key": mock_der_key_check,
            "load_der_x509_certificate": mock_der_cert_check,
            "load_pem_private_key": mock_pem_key_check,
            "load_pem_x509_certificate": mock_pem_cert_check,
        }


@pytest.fixture
def mock_reload_after_entry_update() -> Generator[MagicMock]:
    """Mock out the reload after updating the entry."""
    with patch(
        "homeassistant.components.mqtt._async_config_entry_updated"
    ) as mock_reload:
        yield mock_reload


@pytest.fixture
def mock_try_connection() -> Generator[MagicMock]:
    """Mock the try connection method."""
    with patch("homeassistant.components.mqtt.config_flow.try_connection") as mock_try:
        yield mock_try


@pytest.fixture
def mock_try_connection_success() -> Generator[MqttMockPahoClient]:
    """Mock the try connection method with success."""

    _mid = 1

    def get_mid():
        nonlocal _mid
        _mid += 1
        return _mid

    def loop_start():
        """Simulate connect on loop start."""
        mock_client().on_connect(mock_client, None, None, MockMqttReasonCode(), None)

    def _subscribe(topic, qos=0):
        mid = get_mid()
        mock_client().on_subscribe(mock_client, 0, mid, [MockMqttReasonCode()], None)
        return (0, mid)

    def _unsubscribe(topic):
        mid = get_mid()
        mock_client().on_unsubscribe(mock_client, 0, mid, [MockMqttReasonCode()], None)
        return (0, mid)

    with patch("homeassistant.components.mqtt.client.AsyncMQTTClient") as mock_client:
        mock_client().loop_start = loop_start
        mock_client().subscribe = _subscribe
        mock_client().unsubscribe = _unsubscribe

        yield mock_client()


@pytest.fixture
def mock_try_connection_time_out() -> Generator[MagicMock]:
    """Mock the try connection method with a time out."""

    # Patch prevent waiting 5 sec for a timeout
    with (
        patch("homeassistant.components.mqtt.client.AsyncMQTTClient") as mock_client,
        patch("homeassistant.components.mqtt.client.MQTT_TIMEOUT", 0),
    ):
        mock_client().loop_start = lambda *args: 1
        yield mock_client()


def _connect_on_loop_start(mock_client: MagicMock) -> None:
    """Let a timed out mock client connect when its loop starts."""
    mock_client.loop_start = lambda: mock_client.on_connect(
        mock_client, None, None, MockMqttReasonCode(), None
    )


@pytest.fixture
def mock_ca_cert() -> bytes:
    """Mock the CA certificate."""
    return MOCK_CA_CERT


@pytest.fixture
def mock_client_cert() -> bytes:
    """Mock the client certificate."""
    return MOCK_CLIENT_CERT


@pytest.fixture
def mock_client_key() -> bytes:
    """Mock the client key."""
    return MOCK_CLIENT_KEY


@pytest.fixture
def mock_process_uploaded_file(
    tmp_path: Path,
    mock_ca_cert: bytes,
    mock_client_cert: bytes,
    mock_client_key: bytes,
    mock_temp_dir: str,
) -> Generator[MagicMock]:
    """Mock upload certificate files."""
    file_id_ca = str(uuid4())
    file_id_cert = str(uuid4())
    file_id_key = str(uuid4())

    @contextmanager
    def _mock_process_uploaded_file(
        hass: HomeAssistant, file_id: str
    ) -> Iterator[Path | None]:
        if file_id == file_id_ca:
            with open(tmp_path / "ca.crt", "wb") as cafile:
                cafile.write(mock_ca_cert)
            yield tmp_path / "ca.crt"
        elif file_id == file_id_cert:
            with open(tmp_path / "client.crt", "wb") as certfile:
                certfile.write(mock_client_cert)
            yield tmp_path / "client.crt"
        elif file_id == file_id_key:
            with open(tmp_path / "client.key", "wb") as keyfile:
                keyfile.write(mock_client_key)
            yield tmp_path / "client.key"
        else:
            pytest.fail(f"Unexpected file_id: {file_id}")

    with patch(
        "homeassistant.components.mqtt.config_flow.process_uploaded_file",
        side_effect=_mock_process_uploaded_file,
    ) as mock_upload:
        mock_upload.file_id = {
            mqtt.CONF_CERTIFICATE: file_id_ca,
            mqtt.CONF_CLIENT_CERT: file_id_cert,
            mqtt.CONF_CLIENT_KEY: file_id_key,
        }
        yield mock_upload


@pytest.fixture
def mock_certificate_files(tmp_path: Path) -> dict[str, str]:
    """Write the certificate files to load from a file path."""
    file_paths: dict[str, str] = {}
    for key, file_name, data in (
        (CONF_CERTIFICATE_FILE, "ca.pem", MOCK_CA_CERT),
        (CONF_CLIENT_CERT_FILE, "client.pem", MOCK_CLIENT_CERT),
        (CONF_CLIENT_KEY_FILE, "client_key.pem", MOCK_CLIENT_KEY),
    ):
        file_path = tmp_path / file_name
        file_path.write_bytes(data)
        file_paths[key] = str(file_path)
    return file_paths


@pytest.fixture(name="supervisor")
def supervisor_fixture() -> Generator[MagicMock]:
    """Mock Supervisor."""
    with patch(
        "homeassistant.components.mqtt.config_flow.is_hassio", return_value=True
    ) as is_hassio:
        yield is_hassio


@pytest.fixture(name="addon_setup_time", autouse=True)
def addon_setup_time_fixture() -> Generator[int]:
    """Mock add-on setup sleep time."""
    with patch(
        "homeassistant.components.mqtt.config_flow.ADDON_SETUP_TIMEOUT", new=0
    ) as addon_setup_time:
        yield addon_setup_time


@pytest.fixture(autouse=True)
def mock_get_addon_discovery_info(get_addon_discovery_info: AsyncMock) -> None:
    """Mock get add-on discovery info."""


@pytest.mark.usefixtures("mqtt_client_mock")
async def test_user_connection_works(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test we can finish a config flow."""
    mock_try_connection.return_value = True

    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_BROKER_FORM_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == MOCK_BROKER_ENTRY_DATA
    # Check we have the latest Config Entry version
    assert result["result"].version == 2
    assert result["result"].minor_version == 1
    # Check we tried the connection
    assert len(mock_try_connection.mock_calls) == 1
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures("mqtt_client_mock", "supervisor", "supervisor_client")
async def test_user_connection_works_with_supervisor(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test we can finish a config flow with a supervised install."""
    mock_try_connection.return_value = True

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "connection"},
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["broker", "socket"]
    assert result["step_id"] == "connection"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "broker"},
    )

    # Assert a manual setup flow
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_BROKER_FORM_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == MOCK_BROKER_ENTRY_DATA
    # Check we tried the connection
    assert len(mock_try_connection.mock_calls) == 1
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("mqtt_client_mock")
async def test_user_v5_connection_works(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test we can finish a config flow."""
    mock_try_connection.return_value = True

    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_BROKER_FORM_DATA,
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == MOCK_BROKER_ENTRY_DATA
    # Check we tried the connection
    assert len(mock_try_connection.mock_calls) == 1
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1


async def test_user_connection_fails(
    hass: HomeAssistant,
    mock_try_connection_time_out: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test if connection cannot be made."""
    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_BROKER_FORM_DATA
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "cannot_connect"

    # Check we tried the connection
    mock_try_connection_time_out.connect_async.assert_called_once_with(
        "127.0.0.1", 1883
    )
    # Check config entry did not setup
    assert len(mock_finish_setup.mock_calls) == 0

    _connect_on_loop_start(mock_try_connection_time_out)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_BROKER_FORM_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("hass_config", [{"mqtt": {"sensor": {"state_topic": "test"}}}])
async def test_manual_config_set(
    hass: HomeAssistant,
    mock_try_connection: MqttMockPahoClient,
    mock_finish_setup: MagicMock,
) -> None:
    """Test manual config does not create an entry, and entry can be set up late."""
    assert len(mock_finish_setup.mock_calls) == 0

    mock_try_connection.return_value = True

    # Start config flow
    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM

    # Submit form data
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_BROKER_FORM_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == MOCK_BROKER_ENTRY_DATA

    # Check we tried the connection, with precedence for config entry settings
    mock_try_connection.assert_called_once_with(MOCK_BROKER_ENTRY_DATA)
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert config_entry.title == MOCK_BROKER_ENTRY_DATA["broker"]


async def test_user_single_instance(hass: HomeAssistant) -> None:
    """Test we only allow a single config flow."""
    MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_hassio_already_configured(hass: HomeAssistant) -> None:
    """Test we only allow a single config flow."""
    MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_hassio_ignored(hass: HomeAssistant) -> None:
    """Test we supervisor discovered instance can be ignored."""
    MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IGNORE,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=HassioServiceInfo(
            config={
                "addon": "Mosquitto",
                "host": "mock-mosquitto",
                "port": "1883",
                "protocol": "3.1.1",
            },
            name="Mosquitto",
            slug="mosquitto",
            uuid="1234",
        ),
        context={"source": config_entries.SOURCE_HASSIO},
    )
    assert result
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "single_instance_allowed"


async def test_hassio_confirm(
    hass: HomeAssistant,
    mock_try_connection_success: MqttMockPahoClient,
    mock_finish_setup: MagicMock,
) -> None:
    """Test we can finish a config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=HassioServiceInfo(
            config=ADD_ON_DISCOVERY_INFO.copy(),
            name="Mosquitto Mqtt Broker",
            slug="mosquitto",
            uuid="1234",
        ),
        context={"source": config_entries.SOURCE_HASSIO},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["description_placeholders"] == {"addon": "Mosquitto Mqtt Broker"}

    mock_try_connection_success.reset_mock()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {
        "broker": "core-mosquitto",
        "port": 1883,
        "username": "mock-user",
        "password": "mock-pass",
    }
    # Check we tried the connection
    assert len(mock_try_connection_success.mock_calls)
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1


async def test_hassio_cannot_connect(
    hass: HomeAssistant,
    mock_try_connection_time_out: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test a config flow is aborted when a connection was not successful."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=HassioServiceInfo(
            config={
                "addon": "Mock Addon",
                "host": "core-mosquitto",
                "port": 1883,
                "username": "mock-user",
                "password": "mock-pass",
                "protocol": "3.1.1",  # Set by the addon's discovery, ignored by HA
                "ssl": False,  # Set by the addon's discovery, ignored by HA
            },
            name="Mock Addon",
            slug="mosquitto",
            uuid="1234",
        ),
        context={"source": config_entries.SOURCE_HASSIO},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["description_placeholders"] == {"addon": "Mock Addon"}

    mock_try_connection_time_out.reset_mock()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "cannot_connect"
    # Check we tried the connection
    assert len(mock_try_connection_time_out.mock_calls)
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 0

    _connect_on_loop_start(mock_try_connection_time_out)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY


SOCKET_DISCOVERY = [
    Discovery(
        addon="core_mosquitto",
        service="mqtt",
        uuid=uuid4(),
        config=ADD_ON_SOCKET_DISCOVERY_INFO.copy(),
    )
]


def _socket_hassio_discovery() -> HassioServiceInfo:
    return HassioServiceInfo(
        config=ADD_ON_SOCKET_DISCOVERY_INFO.copy(),
        name="Mosquitto Mqtt Broker",
        slug="mosquitto",
        uuid="1234",
    )


@pytest.mark.parametrize(
    ("choice", "expected_data"),
    [
        pytest.param("hassio_socket", ADD_ON_SOCKET_ENTRY_DATA, id="socket"),
        pytest.param("hassio_network", ADD_ON_TCP_SOCKET_ENTRY_DATA, id="network"),
    ],
)
async def test_hassio_discovery_asks_to_use_socket(
    hass: HomeAssistant,
    mock_try_connection_success: MqttMockPahoClient,
    mock_finish_setup: MagicMock,
    choice: str,
    expected_data: dict[str, Any],
) -> None:
    """Test the discovery asks how to connect if the unix socket is reachable."""
    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=_socket_hassio_discovery(),
            context={"source": config_entries.SOURCE_HASSIO},
        )
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "hassio_connection"
        assert result["menu_options"] == ["hassio_socket", "hassio_network"]
        assert result["description_placeholders"] == {"addon": "Mosquitto Mqtt Broker"}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": choice}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == expected_data
    assert len(mock_finish_setup.mock_calls) == 1


async def test_hassio_discovery_socket_not_reachable(
    hass: HomeAssistant,
    mock_try_connection_success: MqttMockPahoClient,
    mock_finish_setup: MagicMock,
) -> None:
    """Test the discovery connects over the network if the socket is not reachable."""
    with patch("pathlib.Path.is_socket", return_value=False):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=_socket_hassio_discovery(),
            context={"source": config_entries.SOURCE_HASSIO},
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == ADD_ON_TCP_SOCKET_ENTRY_DATA
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures("mqtt_client_mock", "mock_finish_setup")
async def test_hassio_discovery_socket_cannot_connect(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test an error is shown and the connection can be retried."""
    mock_try_connection.side_effect = [False, True]
    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            data=_socket_hassio_discovery(),
            context={"source": config_entries.SOURCE_HASSIO},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "hassio_socket"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_socket"
    assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == ADD_ON_SOCKET_ENTRY_DATA


@pytest.mark.usefixtures(
    "mqtt_client_mock", "supervisor", "addon_info", "addon_running"
)
@pytest.mark.parametrize("discovery_info", [SOCKET_DISCOVERY])
@pytest.mark.parametrize(
    ("choice", "expected_data"),
    [
        pytest.param("hassio_socket", ADD_ON_SOCKET_ENTRY_DATA, id="socket"),
        pytest.param("hassio_network", ADD_ON_TCP_SOCKET_ENTRY_DATA, id="network"),
    ],
)
async def test_addon_flow_asks_to_use_socket(
    hass: HomeAssistant,
    mock_try_connection_success: MagicMock,
    mock_finish_setup: MagicMock,
    choice: str,
    expected_data: dict[str, Any],
) -> None:
    """Test the add-on flow asks how to connect if the unix socket is reachable."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"next_step_id": "addon"},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "hassio_connection"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": choice}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == expected_data
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures(
    "mqtt_client_mock", "supervisor", "addon_info", "addon_running"
)
@pytest.mark.parametrize("discovery_info", [SOCKET_DISCOVERY])
async def test_addon_flow_socket_not_reachable(
    hass: HomeAssistant,
    mock_try_connection_success: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test the add-on flow connects over the network if the socket is not reachable."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch("pathlib.Path.is_socket", return_value=False):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"next_step_id": "addon"},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == ADD_ON_TCP_SOCKET_ENTRY_DATA
    assert len(mock_finish_setup.mock_calls) == 1
    mock_try_connection_success.connect_async.assert_called_once()


@pytest.mark.usefixtures(
    "mqtt_client_mock", "supervisor", "addon_info", "addon_running"
)
@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
async def test_addon_flow_with_supervisor_addon_running(
    hass: HomeAssistant,
    mock_try_connection_success: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on is already installed, and running.
    """
    # show menu
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    # select install via add-on
    mock_try_connection_success.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {
        "broker": "core-mosquitto",
        "port": 1883,
        "username": "mock-user",
        "password": "mock-pass",
    }
    # Check we tried the connection
    assert len(mock_try_connection_success.mock_calls)
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures(
    "mqtt_client_mock", "supervisor", "addon_installed", "start_addon"
)
@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
@pytest.mark.parametrize(
    "addon_state",
    [pytest.param("stopped", id="stopped"), pytest.param("startup", id="startup")],
)
async def test_addon_flow_with_supervisor_addon_installed(
    hass: HomeAssistant,
    addon_info: AsyncMock,
    mock_try_connection_success: MagicMock,
    mock_finish_setup: MagicMock,
    addon_state: str,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on is installed, but not running.
    """
    addon_info.return_value.state = addon_state
    # show menu
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    # select install via add-on
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )

    # add-on installed but not started, so we wait for start-up
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "start_addon"
    assert result["step_id"] == "start_addon"
    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_try_connection_success.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "start_addon"},
    )

    # add-on is running, so entry can be installed
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {
        "broker": "core-mosquitto",
        "port": 1883,
        "username": "mock-user",
        "password": "mock-pass",
    }
    # Check we tried the connection
    assert len(mock_try_connection_success.mock_calls)
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures(
    "mqtt_client_mock", "supervisor", "addon_info", "addon_running"
)
@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
async def test_addon_flow_with_supervisor_addon_running_connection_fails(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on is already installed, and running.
    """
    # show menu
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    # select install via add-on but the connection fails and the flow will be aborted.
    mock_try_connection.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.ABORT


@pytest.mark.usefixtures(
    "mqtt_client_mock",
    "supervisor",
    "addon_info",
    "addon_installed",
)
async def test_addon_not_running_api_error(
    hass: HomeAssistant,
    start_addon: AsyncMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on start fails on a API error.
    """
    start_addon.side_effect = SupervisorError()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )
    # add-on not installed, so we wait for install
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "start_addon"
    assert result["step_id"] == "start_addon"
    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "install_addon"},
    )

    # add-on start-up failed
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"


@pytest.mark.usefixtures(
    "mqtt_client_mock",
    "supervisor",
    "start_addon",
    "addon_installed",
)
async def test_addon_discovery_info_error(
    hass: HomeAssistant,
    addon_info: AsyncMock,
    get_addon_discovery_info: AsyncMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on start on a discovery error.
    """
    get_addon_discovery_info.side_effect = AddonError

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )
    # Addon will retry
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "start_addon"
    assert result["step_id"] == "start_addon"
    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "start_addon"},
    )

    # add-on start-up failed
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_start_failed"


@pytest.mark.usefixtures(
    "mqtt_client_mock",
    "supervisor",
    "start_addon",
    "addon_installed",
)
async def test_addon_info_error(
    hass: HomeAssistant,
    addon_info: AsyncMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on info could not be retrieved.
    """
    addon_info.side_effect = SupervisorError()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )

    # add-on info failed
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_info_failed"


@pytest.mark.usefixtures(
    "mqtt_client_mock",
    "supervisor",
    "addon_info",
    "addon_not_installed",
    "install_addon",
    "start_addon",
)
@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
async def test_addon_flow_with_supervisor_addon_not_installed(
    hass: HomeAssistant,
    mock_try_connection_success: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on is not yet installed nor running.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )
    # add-on not installed, so we wait for install
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "install_addon"
    assert result["step_id"] == "install_addon"
    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "install_addon"},
    )

    # add-on installed but not started, so we wait for start-up
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "start_addon"
    assert result["step_id"] == "start_addon"
    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_try_connection_success.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "start_addon"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {
        "broker": "core-mosquitto",
        "port": 1883,
        "username": "mock-user",
        "password": "mock-pass",
    }
    # Check we tried the connection
    assert len(mock_try_connection_success.mock_calls)
    # Check config entry got setup
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures(
    "mqtt_client_mock",
    "supervisor",
    "addon_info",
    "addon_not_installed",
    "start_addon",
)
async def test_addon_not_installed_failures(
    hass: HomeAssistant,
    install_addon: AsyncMock,
) -> None:
    """Test we perform an auto config flow with a supervised install.

    Case: The Mosquitto add-on install fails.
    """
    install_addon.side_effect = SupervisorError()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["addon", "connection"]
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "addon"},
    )
    # add-on not installed, so we wait for install
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "install_addon"
    assert result["step_id"] == "install_addon"
    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "install_addon"},
    )

    # add-on install failed
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_install_failed"


async def test_option_flow(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test config flow options."""
    with patch(
        "homeassistant.config.async_hass_config_yaml", AsyncMock(return_value={})
    ) as yaml_mock:
        await mqtt_mock_entry()
        config_entry = hass.config_entries.async_entries(DOMAIN)[0]

        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "options"

        await hass.async_block_till_done()

        yaml_mock.reset_mock()

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                mqtt.CONF_DISCOVERY: True,
                "discovery_prefix": "homeassistant",
                "discovery_qos": 2,
                "birth_enable": True,
                "birth_topic": "ha_state/online",
                "birth_payload": "online",
                "birth_qos": 1,
                "birth_retain": True,
                "will_enable": True,
                "will_topic": "ha_state/offline",
                "will_payload": "offline",
                "will_qos": 2,
                "will_retain": True,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.data == {
            mqtt.CONF_BROKER: "mock-broker",
        }
        assert config_entry.options == {
            mqtt.CONF_DISCOVERY: True,
            CONF_DISCOVERY_QOS: 2,
            mqtt.CONF_DISCOVERY_PREFIX: "homeassistant",
            mqtt.CONF_BIRTH_MESSAGE: {
                mqtt.ATTR_TOPIC: "ha_state/online",
                mqtt.ATTR_PAYLOAD: "online",
                mqtt.ATTR_QOS: 1,
                mqtt.ATTR_RETAIN: True,
            },
            mqtt.CONF_WILL_MESSAGE: {
                mqtt.ATTR_TOPIC: "ha_state/offline",
                mqtt.ATTR_PAYLOAD: "offline",
                mqtt.ATTR_QOS: 2,
                mqtt.ATTR_RETAIN: True,
            },
        }

        await hass.async_block_till_done()
        # assert that the entry was reloaded with the new config
    assert yaml_mock.await_count


@pytest.mark.usefixtures("mock_ca_cert", "mock_try_connection")
@pytest.mark.parametrize(
    ("mock_ca_cert", "mock_client_cert", "mock_client_key", "client_key_password"),
    [
        (MOCK_GENERIC_CERT, MOCK_GENERIC_CERT, MOCK_CLIENT_KEY, ""),
        (
            MOCK_GENERIC_CERT,
            MOCK_GENERIC_CERT,
            MOCK_ENCRYPTED_CLIENT_KEY,
            "very*secret",
        ),
        (MOCK_CA_CERT_DER, MOCK_CLIENT_CERT_DER, MOCK_CLIENT_KEY_DER, ""),
        (
            MOCK_CA_CERT_DER,
            MOCK_CLIENT_CERT_DER,
            MOCK_ENCRYPTED_CLIENT_KEY_DER,
            "very*secret",
        ),
    ],
    ids=[
        "pem_certs_private_key_no_password",
        "pem_certs_private_key_with_password",
        "der_certs_private_key_no_password",
        "der_certs_private_key_with_password",
    ],
)
@pytest.mark.parametrize(
    "test_error",
    [
        "bad_certificate",
        "bad_client_cert",
        "client_key_error",
        "bad_client_cert_key",
        "invalid_inclusion",
    ],
)
async def test_bad_certificate_validation(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_ssl_context: dict[str, MagicMock],
    mock_process_uploaded_file: MagicMock,
    test_error: str | None,
    client_key_password: str,
) -> None:
    """Test bad certificate validation in the reconfigure flow."""

    def _side_effect_on_client_cert(data: bytes) -> MagicMock:
        """Raise on client cert only.

        The function is called twice, once for the CA chain
        and once for the client cert. We only want to raise on a client cert.
        """
        if data == MOCK_CLIENT_CERT_DER:
            raise ValueError
        mock_certificate_side_effect = MagicMock()
        mock_certificate_side_effect().public_bytes.return_value = MOCK_GENERIC_CERT
        return mock_certificate_side_effect

    # Mock certificate files
    file_id = mock_process_uploaded_file.file_id
    set_ca_cert = "custom"
    set_client_cert = True
    tls_insecure = False
    test_input = {
        mqtt.CONF_BROKER: "another-broker",
        CONF_PORT: 2345,
        OTHER_SETTINGS: {
            mqtt.CONF_CERTIFICATE: file_id[mqtt.CONF_CERTIFICATE],
            mqtt.CONF_CLIENT_CERT: file_id[mqtt.CONF_CLIENT_CERT],
            mqtt.CONF_CLIENT_KEY: file_id[mqtt.CONF_CLIENT_KEY],
            CONF_CLIENT_KEY_PASSWORD: client_key_password,
            SET_CA_CERT: set_ca_cert,
            SET_CLIENT_CERT: True,
            mqtt.CONF_TRANSPORT: "tcp",
        },
    }
    if test_error == "bad_certificate":
        # CA chain is not loading
        mock_ssl_context["context"]().load_verify_locations.side_effect = SSLError
        # Fail on the CA cert if DER encoded
        mock_ssl_context["load_der_x509_certificate"].side_effect = ValueError
    elif test_error == "bad_client_cert":
        # Client certificate is invalid
        mock_ssl_context["load_pem_x509_certificate"].side_effect = ValueError
        # Fail on the client cert if DER encoded
        mock_ssl_context[
            "load_der_x509_certificate"
        ].side_effect = _side_effect_on_client_cert
    elif test_error == "client_key_error":
        # Client key file is invalid
        mock_ssl_context["load_pem_private_key"].side_effect = ValueError
        mock_ssl_context["load_der_private_key"].side_effect = ValueError
    elif test_error == "bad_client_cert_key":
        # Client key file file and certificate do not pair
        mock_ssl_context["context"]().load_cert_chain.side_effect = SSLError
    elif test_error == "invalid_inclusion":
        # Client key file without client cert, client cert without key file
        test_input[OTHER_SETTINGS].pop(mqtt.CONF_CLIENT_KEY)

    test_input[OTHER_SETTINGS][SET_CLIENT_CERT] = set_client_cert
    test_input[OTHER_SETTINGS][SET_CA_CERT] = set_ca_cert
    test_input[OTHER_SETTINGS]["tls_insecure"] = tls_insecure

    # Test errors in reconfigure flow
    mqtt_mock = await mqtt_mock_entry()
    config_entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(config_entry, data=MOCK_BROKER_ENTRY_DATA)
    await hass.async_block_till_done()

    mqtt_mock.async_connect.reset_mock()

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=test_input,
    )
    assert result["errors"]["base"] == test_error

    mock_ssl_context["context"]().load_verify_locations.side_effect = None
    mock_ssl_context["context"]().load_cert_chain.side_effect = None
    mock_ssl_context["load_der_private_key"].side_effect = None
    mock_ssl_context["load_der_x509_certificate"].side_effect = None
    mock_ssl_context["load_pem_private_key"].side_effect = None
    mock_ssl_context["load_pem_x509_certificate"].side_effect = None
    test_input[OTHER_SETTINGS][mqtt.CONF_CLIENT_KEY] = file_id[mqtt.CONF_CLIENT_KEY]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=test_input,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("input_value", "error"),
    [
        ("", True),
        ("-10", True),
        ("10", True),
        ("15", False),
        ("26", False),
        ("100", False),
    ],
)
@pytest.mark.usefixtures("mock_reload_after_entry_update")
async def test_keepalive_validation(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_try_connection: MagicMock,
    input_value: str,
    error: bool,
) -> None:
    """Test validation of the keep alive option."""

    test_input = deepcopy(MOCK_BROKER_FORM_DATA)
    test_input[OTHER_SETTINGS][mqtt.CONF_KEEPALIVE] = input_value

    mqtt_mock = await mqtt_mock_entry()
    mock_try_connection.return_value = True
    config_entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    mqtt_mock.async_connect.reset_mock()

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"

    if error:
        with pytest.raises(probatio.Invalid):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                user_input=test_input,
            )
        return
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=test_input,
    )
    assert "errors" not in result
    assert result["reason"] == "reconfigure_successful"


async def test_disable_birth_will(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_try_connection: MagicMock,
    mock_reload_after_entry_update: MagicMock,
) -> None:
    """Test disabling birth and will."""
    await mqtt_mock_entry()
    mock_try_connection.return_value = True
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
        },
    )
    await hass.async_block_till_done()
    mock_reload_after_entry_update.reset_mock()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_DISCOVERY: True,
            mqtt.CONF_DISCOVERY_PREFIX: "homeassistant",
            CONF_DISCOVERY_QOS: 0,
            "birth_enable": False,
            "birth_topic": "ha_state/online",
            "birth_payload": "online",
            "birth_qos": 1,
            "birth_retain": True,
            "will_enable": False,
            "will_topic": "ha_state/offline",
            "will_payload": "offline",
            "will_qos": 2,
            "will_retain": True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "birth_message": {},
        "discovery": True,
        "discovery_prefix": "homeassistant",
        "discovery_qos": 0,
        "will_message": {},
    }
    assert config_entry.data == {mqtt.CONF_BROKER: "test-broker", CONF_PORT: 1234}
    assert config_entry.options == {
        mqtt.CONF_DISCOVERY: True,
        CONF_DISCOVERY_QOS: 0,
        mqtt.CONF_DISCOVERY_PREFIX: "homeassistant",
        mqtt.CONF_BIRTH_MESSAGE: {},
        mqtt.CONF_WILL_MESSAGE: {},
    }

    await hass.async_block_till_done()
    # assert that the entry was reloaded with the new config
    assert mock_reload_after_entry_update.call_count == 1


async def test_invalid_discovery_prefix(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_try_connection: MagicMock,
    mock_reload_after_entry_update: MagicMock,
) -> None:
    """Test setting an invalid discovery prefix."""
    mqtt_mock = await mqtt_mock_entry()
    mock_try_connection.return_value = True
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
        },
        options={
            mqtt.CONF_DISCOVERY: True,
            mqtt.CONF_DISCOVERY_PREFIX: "homeassistant",
        },
    )
    await hass.async_block_till_done()
    mock_reload_after_entry_update.reset_mock()
    mqtt_mock.async_connect.reset_mock()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"

    await hass.async_block_till_done()
    assert mqtt_mock.async_connect.call_count == 0

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_DISCOVERY: True,
            mqtt.CONF_DISCOVERY_PREFIX: "homeassistant#invalid",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"
    assert result["errors"]["base"] == "bad_discovery_prefix"
    assert config_entry.data == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 1234,
    }
    assert config_entry.options == {
        mqtt.CONF_DISCOVERY: True,
        mqtt.CONF_DISCOVERY_PREFIX: "homeassistant",
    }

    await hass.async_block_till_done()
    # assert that the entry was not reloaded with the new config
    assert mock_reload_after_entry_update.call_count == 0

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_DISCOVERY: True,
            mqtt.CONF_DISCOVERY_PREFIX: "homeassistant",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


def get_default(schema: probatio.Schema, key: str) -> Any | None:
    """Get default value for key in probatio schema."""
    for schema_key in schema:  # type:ignore[attr-defined]
        if schema_key == key:
            if schema_key.default == probatio.UNDEFINED:
                return None
            return schema_key.default()
    return None


@pytest.mark.usefixtures("mock_reload_after_entry_update")
async def test_option_flow_default_suggested_values(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_try_connection_success: MqttMockPahoClient,
) -> None:
    """Test config flow options has default/suggested values."""
    await mqtt_mock_entry()
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
        options={
            mqtt.CONF_DISCOVERY: True,
            CONF_DISCOVERY_QOS: 1,
            mqtt.CONF_BIRTH_MESSAGE: {
                mqtt.ATTR_TOPIC: "ha_state/online",
                mqtt.ATTR_PAYLOAD: "online",
                mqtt.ATTR_QOS: 1,
                mqtt.ATTR_RETAIN: True,
            },
            mqtt.CONF_WILL_MESSAGE: {
                mqtt.ATTR_TOPIC: "ha_state/offline",
                mqtt.ATTR_PAYLOAD: "offline",
                mqtt.ATTR_QOS: 2,
                mqtt.ATTR_RETAIN: False,
            },
        },
    )
    await hass.async_block_till_done()

    # Test default/suggested values from config
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"
    defaults = {
        "discovery_qos": 1,
        "birth_qos": 1,
        "birth_retain": True,
        "will_qos": 2,
        "will_retain": False,
    }
    suggested = {
        "birth_topic": "ha_state/online",
        "birth_payload": "online",
        "will_topic": "ha_state/offline",
        "will_payload": "offline",
    }
    for key, value in defaults.items():
        assert get_default(result["data_schema"].schema, key) == value
    for key, value in suggested.items():
        assert get_schema_suggested_value(result["data_schema"].schema, key) == value

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "birth_topic": "ha_state/onl1ne",
            "birth_payload": "onl1ne",
            "birth_qos": 2,
            "birth_retain": False,
            "will_topic": "ha_state/offl1ne",
            "will_payload": "offl1ne",
            "will_qos": 1,
            "will_retain": True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    # Test updated default/suggested values from config
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"
    defaults = {
        "birth_qos": 2,
        "birth_retain": False,
        "will_qos": 1,
        "will_retain": True,
    }
    suggested = {
        "birth_topic": "ha_state/onl1ne",
        "birth_payload": "onl1ne",
        "will_topic": "ha_state/offl1ne",
        "will_payload": "offl1ne",
    }
    for key, value in defaults.items():
        assert get_default(result["data_schema"].schema, key) == value
    for key, value in suggested.items():
        assert get_schema_suggested_value(result["data_schema"].schema, key) == value

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "birth_topic": "ha_state/onl1ne",
            "birth_payload": "onl1ne",
            "birth_qos": 2,
            "birth_retain": False,
            "will_topic": "ha_state/offl1ne",
            "will_payload": "offl1ne",
            "will_qos": 1,
            "will_retain": True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    # Make sure all MQTT related jobs are done before ending the test
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("test_input", "user_input", "new_password"),
    [
        (
            {
                mqtt.CONF_BROKER: "test-broker",
                CONF_USERNAME: "username",
                CONF_PASSWORD: "verysecret",
            },
            {
                CONF_USERNAME: "username",
                CONF_PASSWORD: "newpassword",
            },
            "newpassword",
        ),
        (
            {
                mqtt.CONF_BROKER: "test-broker",
                CONF_USERNAME: "username",
                CONF_PASSWORD: "verysecret",
            },
            {
                CONF_USERNAME: "username",
                CONF_PASSWORD: PWD_NOT_CHANGED,
            },
            "verysecret",
        ),
    ],
)
@pytest.mark.usefixtures("mock_reload_after_entry_update")
async def test_step_reauth(
    hass: HomeAssistant,
    mqtt_client_mock: MqttMockPahoClient,
    mock_try_connection: MagicMock,
    test_input: dict[str, Any],
    user_input: dict[str, Any],
    new_password: str,
) -> None:
    """Test that the reauth step works."""

    # Prepare the config entry
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=test_input,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    # Start reauth flow
    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"
    assert result["context"]["source"] == "reauth"

    # Show the form
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    # Simulate the certificate files cannot be loaded
    mock_try_connection.side_effect = FileNotFoundError(2, "No such file")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_load_certificates"}

    # Simulate re-auth fails
    mock_try_connection.side_effect = None
    mock_try_connection.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    # Simulate re-auth succeeds
    mock_try_connection.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    assert len(hass.config_entries.async_entries()) == 1
    assert config_entry.data.get(CONF_PASSWORD) == new_password
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
@pytest.mark.usefixtures(
    "mqtt_client_mock", "mock_reload_after_entry_update", "supervisor", "addon_running"
)
async def test_step_hassio_reauth(
    hass: HomeAssistant, mock_try_connection: MagicMock, addon_info: AsyncMock
) -> None:
    """Test reauth step works when Mosquitto add-on was re-installed."""

    # Set up entry data based on the discovery data, but with a stale password
    entry_data = {
        mqtt.CONF_BROKER: "core-mosquitto",
        CONF_PORT: 1883,
        CONF_USERNAME: "mock-user",
        CONF_PASSWORD: "stale-secret",
    }

    addon_info["hostname"] = "core-mosquitto"

    # Prepare the config entry
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.data.get(CONF_PASSWORD) == "stale-secret"

    # Start reauth flow
    mock_try_connection.reset_mock()
    mock_try_connection.return_value = True
    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 0

    # Assert the entry is updated automatically
    assert config_entry.data.get(CONF_PASSWORD) == "mock-pass"
    mock_try_connection.assert_called_once_with(
        {
            "broker": "core-mosquitto",
            "port": 1883,
            "username": "mock-user",
            "password": "mock-pass",
        }
    )


@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_SOCKET_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
@pytest.mark.parametrize(
    ("entry_data", "expected_data"),
    [
        pytest.param(
            ADD_ON_TCP_ENTRY_DATA | {"password": "stale-secret"},
            ADD_ON_TCP_ENTRY_DATA,
            id="tcp_entry",
        ),
        pytest.param(
            ADD_ON_SOCKET_ENTRY_DATA | {"password": "stale-secret"},
            ADD_ON_SOCKET_ENTRY_DATA,
            id="unix_entry",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mqtt_client_mock", "mock_reload_after_entry_update", "supervisor", "addon_running"
)
async def test_step_hassio_reauth_with_socket(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    addon_info: AsyncMock,
    entry_data: dict[str, Any],
    expected_data: dict[str, Any],
) -> None:
    """Test reauth recovers the add-on secrets for a TCP and a unix socket entry."""
    addon_info["hostname"] = "core-mosquitto"

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.data.get(CONF_PASSWORD) == "stale-secret"

    mock_try_connection.reset_mock()
    mock_try_connection.return_value = True
    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    assert len(hass.config_entries.flow.async_progress()) == 0

    assert config_entry.data == expected_data
    mock_try_connection.assert_called_once_with(expected_data)


@pytest.mark.parametrize(
    ("discovery_info", "discovery_info_side_effect", "broker"),
    [
        (
            [
                Discovery(
                    addon="core_mosquitto",
                    service="mqtt",
                    uuid=uuid4(),
                    config=ADD_ON_DISCOVERY_INFO.copy(),
                )
            ],
            AddonError,
            "core-mosquitto",
        ),
        (
            [
                Discovery(
                    addon="core_mosquitto",
                    service="mqtt",
                    uuid=uuid4(),
                    config=ADD_ON_DISCOVERY_INFO.copy(),
                )
            ],
            None,
            "broker-not-addon",
        ),
    ],
)
@pytest.mark.usefixtures(
    "mqtt_client_mock", "mock_reload_after_entry_update", "supervisor", "addon_running"
)
async def test_step_hassio_reauth_no_discovery_info(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    addon_info: AsyncMock,
    broker: str,
) -> None:
    """Test hassio reauth flow defaults to manual flow.

    Test that the reauth step defaults to
    normal reauth flow if fetching add-on discovery info failed,
    or the broker is not the add-on.
    """

    # Set up entry data based on the discovery data, but with a stale password
    entry_data = {
        mqtt.CONF_BROKER: broker,
        CONF_PORT: 1883,
        CONF_USERNAME: "mock-user",
        CONF_PASSWORD: "wrong-pass",
    }

    addon_info["hostname"] = "core-mosquitto"

    # Prepare the config entry
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.data.get(CONF_PASSWORD) == "wrong-pass"

    # Start reauth flow
    mock_try_connection.reset_mock()
    mock_try_connection.return_value = True
    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    result = flows[0]
    assert result["step_id"] == "reauth_confirm"
    assert result["context"]["source"] == "reauth"

    # Assert the entry is not updated
    assert config_entry.data.get(CONF_PASSWORD) == "wrong-pass"
    mock_try_connection.assert_not_called()


async def test_reconfigure_user_connection_fails(
    hass: HomeAssistant, mock_try_connection_time_out: MagicMock
) -> None:
    """Test if connection cannot be made."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data=MOCK_BROKER_ENTRY_DATA,
    )
    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM

    mock_try_connection_time_out.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_BROKER_FORM_DATA
        | {mqtt.CONF_BROKER: "bad-broker", CONF_PORT: 2345},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "cannot_connect"

    # Check we tried the connection
    mock_try_connection_time_out.connect_async.assert_called_once_with(
        "bad-broker", 2345
    )
    # Check config entry did not update
    assert config_entry.data == MOCK_BROKER_ENTRY_DATA

    _connect_on_loop_start(mock_try_connection_time_out)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_BROKER_FORM_DATA
        | {mqtt.CONF_BROKER: "another-broker", CONF_PORT: 2345},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Wait for the scheduled reload while the connection is still mocked
    await hass.async_block_till_done()


async def test_options_bad_birth_message_fails(
    hass: HomeAssistant, mock_try_connection: MqttMockPahoClient
) -> None:
    """Test bad birth message."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
        },
    )

    mock_try_connection.return_value = True

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"birth_topic": "ha_state/online/#"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "bad_birth"

    # Check config entry did not update
    assert config_entry.data == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 1234,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"birth_topic": "ha_state/online"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_bad_will_message_fails(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test bad will message."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
        },
    )

    mock_try_connection.return_value = True

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"will_topic": "ha_state/offline/#"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "bad_will"

    # Check config entry did not update
    assert config_entry.data == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 1234,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"will_topic": "ha_state/offline"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "mock_context_client_key",
    [MOCK_CLIENT_KEY, MOCK_EC_CLIENT_KEY, MOCK_RSA_CLIENT_KEY],
)
@pytest.mark.usefixtures("mock_ssl_context", "mock_process_uploaded_file")
async def test_reconfigure_with_tls_client_key_formats(
    hass: HomeAssistant,
    mock_try_connection_success: MqttMockPahoClient,
    mock_context_client_key: bytes,
) -> None:
    """Test config flow with different PEM client keys.

    Also test if default and suggested values are loaded correctly.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            mqtt.CONF_TRANSPORT: "websockets",
            mqtt.CONF_CERTIFICATE: "auto",
            mqtt.CONF_TLS_INSECURE: True,
            mqtt.CONF_CLIENT_CERT: MOCK_CLIENT_CERT.decode(encoding="utf-8)"),
            mqtt.CONF_CLIENT_KEY: mock_context_client_key.decode(encoding="utf-8"),
            mqtt.CONF_WS_PATH: "/path/",
            mqtt.CONF_WS_HEADERS: {"h1": "v1", "h2": "v2"},
            mqtt.CONF_KEEPALIVE: 30,
        },
    )

    # Test default/suggested values from config
    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"
    defaults = {CONF_PORT: 1883}
    suggested = {
        CONF_USERNAME: "user",
        CONF_PASSWORD: PWD_NOT_CHANGED,
        mqtt.CONF_TLS_INSECURE: None,
    }
    suggested_other_settings = {
        "username": None,
        "password": None,
        "tls_insecure": True,
        OTHER_SETTINGS: None,
    }

    for k, v in defaults.items():
        assert get_default(result["data_schema"].schema, k) == v
    for k, v in suggested.items():
        assert get_schema_suggested_value(result["data_schema"].schema, k) == v
    for k, v in suggested_other_settings.items():
        assert (
            get_schema_suggested_value(
                result["data_schema"].schema[OTHER_SETTINGS].schema.schema, k
            )
            == v
        )

    # test we can change username and password
    mock_try_connection_success.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "another-broker",
            CONF_PORT: 2345,
            CONF_USERNAME: "us3r",
            CONF_PASSWORD: "p4ss",
            OTHER_SETTINGS: {
                SET_CA_CERT: "auto",
                SET_CLIENT_CERT: True,
                mqtt.CONF_TLS_INSECURE: True,
                mqtt.CONF_TRANSPORT: "websockets",
                mqtt.CONF_WS_PATH: "/new/path",
                mqtt.CONF_WS_HEADERS: '{"h3": "v3"}',
            },
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    # check if the username and password was set from config flow
    # and not from configuration.yaml
    assert mock_try_connection_success.username_pw_set.mock_calls[0][1] == (
        "us3r",
        "p4ss",
    )
    # check if tls_insecure_set is called
    assert mock_try_connection_success.tls_insecure_set.mock_calls[0][1] == (True,)

    def read_file(path: Path) -> bytes:
        with open(path, mode="rb") as file:
            return file.read()

    # check if the client certificate settings saved
    client_cert_path = await hass.async_add_executor_job(
        mqtt.util.get_file_path, mqtt.CONF_CLIENT_CERT
    )
    assert (
        mock_try_connection_success.tls_set.mock_calls[0].kwargs["certfile"]
        == client_cert_path
    )
    assert (
        await hass.async_add_executor_job(read_file, client_cert_path)
        == MOCK_CLIENT_CERT
    )

    client_key_path = await hass.async_add_executor_job(
        mqtt.util.get_file_path, mqtt.CONF_CLIENT_KEY
    )
    assert (
        mock_try_connection_success.tls_set.mock_calls[0].kwargs["keyfile"]
        == client_key_path
    )
    assert (
        await hass.async_add_executor_job(read_file, client_key_path)
        == mock_context_client_key
    )

    # check if websockets options are set
    assert mock_try_connection_success.ws_set_options.mock_calls[0][1] == (
        "/new/path",
        {"h3": "v3"},
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_ssl_context")
async def test_setup_with_advanced_settings(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_process_uploaded_file: MagicMock,
) -> None:
    """Test config flow setup with advanced parameters."""
    file_id = mock_process_uploaded_file.file_id

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data=MOCK_BROKER_ENTRY_DATA)

    mock_try_connection.return_value = True

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 2345,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "secret",
            OTHER_SETTINGS: {
                mqtt.CONF_KEEPALIVE: 30,
                SET_CA_CERT: "auto",
                SET_CLIENT_CERT: True,
                mqtt.CONF_CLIENT_CERT: file_id[mqtt.CONF_CLIENT_CERT],
                mqtt.CONF_CLIENT_KEY: file_id[mqtt.CONF_CLIENT_KEY],
                mqtt.CONF_TLS_INSECURE: True,
                mqtt.CONF_TRANSPORT: "websockets",
                mqtt.CONF_WS_PATH: "/custom_path/",
                mqtt.CONF_WS_HEADERS: (
                    '{"header_1": "content_header_1", "header_2": "content_header_2"'
                ),
            },
        },
    )

    for key in (
        CONF_CLIENT_ID,
        mqtt.CONF_KEEPALIVE,
        SET_CLIENT_CERT,
        SET_CA_CERT,
        mqtt.CONF_TLS_INSECURE,
        mqtt.CONF_CLIENT_CERT,
        mqtt.CONF_CLIENT_KEY,
        mqtt.CONF_TRANSPORT,
        mqtt.CONF_WS_PATH,
        mqtt.CONF_WS_HEADERS,
    ):
        assert result["data_schema"].schema[OTHER_SETTINGS].schema.schema[key]

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"
    assert result["errors"]["base"] == "bad_ws_headers"

    # next iteration, with client cert and key set
    # and correct json payload for ws_headers
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 2345,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "secret",
            OTHER_SETTINGS: {
                mqtt.CONF_KEEPALIVE: 30,
                SET_CA_CERT: "auto",
                SET_CLIENT_CERT: True,
                mqtt.CONF_CLIENT_CERT: file_id[mqtt.CONF_CLIENT_CERT],
                mqtt.CONF_CLIENT_KEY: file_id[mqtt.CONF_CLIENT_KEY],
                mqtt.CONF_TLS_INSECURE: True,
                mqtt.CONF_TRANSPORT: "websockets",
                mqtt.CONF_WS_PATH: "/custom_path/",
                mqtt.CONF_WS_HEADERS: (
                    '{"header_1": "content_header_1", "header_2": "content_header_2"}'
                ),
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check config entry result
    assert config_entry.data == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 2345,
        CONF_USERNAME: "user",
        CONF_PASSWORD: "secret",
        mqtt.CONF_KEEPALIVE: 30,
        mqtt.CONF_CLIENT_CERT: MOCK_CLIENT_CERT.decode(encoding="utf-8"),
        mqtt.CONF_CLIENT_KEY: MOCK_CLIENT_KEY.decode(encoding="utf-8"),
        "tls_insecure": True,
        mqtt.CONF_TRANSPORT: "websockets",
        mqtt.CONF_WS_PATH: "/custom_path/",
        mqtt.CONF_WS_HEADERS: {
            "header_1": "content_header_1",
            "header_2": "content_header_2",
        },
        mqtt.CONF_CERTIFICATE: "auto",
    }


@pytest.mark.usefixtures("mock_ssl_context")
@pytest.mark.parametrize(
    ("mock_ca_cert", "mock_client_cert", "mock_client_key", "client_key_password"),
    [
        (MOCK_GENERIC_CERT, MOCK_GENERIC_CERT, MOCK_CLIENT_KEY, ""),
        (
            MOCK_GENERIC_CERT,
            MOCK_GENERIC_CERT,
            MOCK_ENCRYPTED_CLIENT_KEY,
            "very*secret",
        ),
        (MOCK_CA_CERT_DER, MOCK_CLIENT_CERT_DER, MOCK_CLIENT_KEY_DER, ""),
        (
            MOCK_CA_CERT_DER,
            MOCK_CLIENT_CERT_DER,
            MOCK_ENCRYPTED_CLIENT_KEY_DER,
            "very*secret",
        ),
    ],
    ids=[
        "pem_certs_private_key_no_password",
        "pem_certs_private_key_with_password",
        "der_certs_private_key_no_password",
        "der_certs_private_key_with_password",
    ],
)
async def test_setup_with_certificates(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_process_uploaded_file: MagicMock,
    client_key_password: str,
) -> None:
    """Test config flow setup with PEM and DER encoded certificates."""
    file_id = mock_process_uploaded_file.file_id

    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM
    mock_try_connection.return_value = False

    # Flow raises an error with stale file IDs
    # This test is just for coverage purposes
    with (
        patch(
            "homeassistant.components.mqtt.config_flow.process_uploaded_file",
            side_effect=ValueError("File does not exist"),
        ),
        pytest.raises(ValueError),
    ):
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                mqtt.CONF_BROKER: "test-broker",
                CONF_PORT: 2345,
                CONF_USERNAME: "user",
                CONF_PASSWORD: "secret",
                OTHER_SETTINGS: {
                    mqtt.CONF_KEEPALIVE: 30,
                    SET_CA_CERT: "custom",
                    SET_CLIENT_CERT: True,
                    CONF_CLIENT_KEY_PASSWORD: client_key_password,
                    mqtt.CONF_CERTIFICATE: str(uuid4()),
                    mqtt.CONF_CLIENT_CERT: str(uuid4()),
                    mqtt.CONF_CLIENT_KEY: str(uuid4()),
                    mqtt.CONF_TLS_INSECURE: False,
                    mqtt.CONF_TRANSPORT: "tcp",
                },
            },
        )

    # Repeat the test with valid files, but connection fails
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 2345,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "secret",
            OTHER_SETTINGS: {
                mqtt.CONF_KEEPALIVE: 30,
                SET_CA_CERT: "custom",
                SET_CLIENT_CERT: True,
                CONF_CLIENT_KEY_PASSWORD: client_key_password,
                mqtt.CONF_CERTIFICATE: file_id[mqtt.CONF_CERTIFICATE],
                mqtt.CONF_CLIENT_CERT: file_id[mqtt.CONF_CLIENT_CERT],
                mqtt.CONF_CLIENT_KEY: file_id[mqtt.CONF_CLIENT_KEY],
                mqtt.CONF_TLS_INSECURE: False,
                mqtt.CONF_TRANSPORT: "tcp",
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    # Now retry, but using the preserved uploaded files
    mock_try_connection.return_value = True
    with patch(
        "homeassistant.components.mqtt.config_flow.process_uploaded_file",
        side_effect=ValueError("File does not exist"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                mqtt.CONF_BROKER: "test-broker",
                CONF_PORT: 1234,
                CONF_USERNAME: "user",
                CONF_PASSWORD: "secret",
                OTHER_SETTINGS: {
                    mqtt.CONF_KEEPALIVE: 30,
                    SET_CA_CERT: "custom",
                    SET_CLIENT_CERT: True,
                    CONF_CLIENT_KEY_PASSWORD: client_key_password,
                    mqtt.CONF_CERTIFICATE: file_id[mqtt.CONF_CERTIFICATE],
                    mqtt.CONF_CLIENT_CERT: file_id[mqtt.CONF_CLIENT_CERT],
                    mqtt.CONF_CLIENT_KEY: file_id[mqtt.CONF_CLIENT_KEY],
                    mqtt.CONF_TLS_INSECURE: False,
                    mqtt.CONF_TRANSPORT: "tcp",
                },
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY

    # Check config entry data is set
    assert result["data"] == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 1234,
        CONF_USERNAME: "user",
        CONF_PASSWORD: "secret",
        mqtt.CONF_KEEPALIVE: 30,
        mqtt.CONF_CLIENT_CERT: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
        mqtt.CONF_CLIENT_KEY: MOCK_CLIENT_KEY.decode(encoding="utf-8"),
        "tls_insecure": False,
        mqtt.CONF_TRANSPORT: "tcp",
        mqtt.CONF_CERTIFICATE: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
    }


@pytest.mark.usefixtures("mock_ssl_context", "mock_process_uploaded_file")
async def test_change_websockets_transport_to_tcp(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test reconfiguration flow changing websockets transport settings."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
            mqtt.CONF_TRANSPORT: "websockets",
            mqtt.CONF_WS_HEADERS: {"header_1": "custom_header1"},
            mqtt.CONF_WS_PATH: "/some_path",
        },
    )

    mock_try_connection.return_value = True

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"

    # Change transport to tcp
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
            OTHER_SETTINGS: {
                SET_CA_CERT: "off",
                SET_CLIENT_CERT: False,
                mqtt.CONF_TRANSPORT: "tcp",
                mqtt.CONF_WS_HEADERS: '{"header_1": "custom_header1"}',
                mqtt.CONF_WS_PATH: "/some_path",
            },
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check config entry result
    assert config_entry.data == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 1234,
        mqtt.CONF_TRANSPORT: "tcp",
    }


SOCKET_USER_INPUT_PATH = "/path/to/mosquitto/mosquitto.sock"


@pytest.mark.usefixtures("mqtt_client_mock")
async def test_user_flow_connection_menu(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test the user can choose how to connect when no app is available."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "connection"
    assert result["menu_options"] == ["broker", "socket"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "socket"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "socket"
    assert set(result["data_schema"].schema) == {
        CONF_SOCKET,
        CONF_USERNAME,
        CONF_PASSWORD,
        OTHER_SETTINGS,
    }


@pytest.mark.usefixtures("mqtt_client_mock")
async def test_broker_port_is_optional(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test the default port is used when no port is entered."""
    mock_try_connection.return_value = True

    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM

    user_input = {
        key: value for key, value in MOCK_BROKER_FORM_DATA.items() if key != CONF_PORT
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == MOCK_BROKER_ENTRY_DATA


@pytest.mark.parametrize(
    ("user_input", "expected_data"),
    [
        pytest.param(
            {CONF_SOCKET: SOCKET_USER_INPUT_PATH, OTHER_SETTINGS: {}},
            {
                CONF_SOCKET: SOCKET_USER_INPUT_PATH,
                CONF_PORT: 1883,
                CONF_USE_UNIX_SOCKET: True,
            },
            id="no_credentials",
        ),
        pytest.param(
            {
                CONF_SOCKET: SOCKET_USER_INPUT_PATH,
                CONF_USERNAME: "user",
                CONF_PASSWORD: "secret",
                OTHER_SETTINGS: {},
            },
            {
                CONF_SOCKET: SOCKET_USER_INPUT_PATH,
                CONF_PORT: 1883,
                CONF_USE_UNIX_SOCKET: True,
                CONF_USERNAME: "user",
                CONF_PASSWORD: "secret",
            },
            id="with_credentials",
        ),
        pytest.param(
            {
                CONF_SOCKET: SOCKET_USER_INPUT_PATH,
                OTHER_SETTINGS: {CONF_CLIENT_ID: "my-client", mqtt.CONF_KEEPALIVE: 30},
            },
            {
                CONF_SOCKET: SOCKET_USER_INPUT_PATH,
                CONF_PORT: 1883,
                CONF_USE_UNIX_SOCKET: True,
                CONF_CLIENT_ID: "my-client",
                mqtt.CONF_KEEPALIVE: 30,
            },
            id="with_client_id_and_keepalive",
        ),
    ],
)
@pytest.mark.usefixtures("mqtt_client_mock")
async def test_unix_socket_config_flow(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_finish_setup: MagicMock,
    user_input: dict[str, str],
    expected_data: dict[str, Any],
) -> None:
    """Test setting up the connection through a unix socket."""
    mock_try_connection.return_value = True

    result = await async_start_broker_flow(hass, "socket")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "socket"

    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == SOCKET_USER_INPUT_PATH
    assert result["result"].data == expected_data
    mock_try_connection.assert_called_once_with(expected_data)
    assert len(mock_finish_setup.mock_calls) == 1


@pytest.mark.usefixtures("mqtt_client_mock")
async def test_unix_socket_not_found(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_finish_setup: MagicMock,
) -> None:
    """Test the unix socket must exist."""
    mock_try_connection.return_value = True
    user_input = {CONF_SOCKET: SOCKET_USER_INPUT_PATH, OTHER_SETTINGS: {}}

    result = await async_start_broker_flow(hass, "socket")
    assert result["type"] is FlowResultType.FORM

    with patch("pathlib.Path.is_socket", return_value=False):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "socket"
    assert result["errors"] == {"base": "unix_socket_not_found"}
    mock_try_connection.assert_not_called()

    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {
        CONF_SOCKET: SOCKET_USER_INPUT_PATH,
        CONF_PORT: 1883,
        CONF_USE_UNIX_SOCKET: True,
    }
    mock_try_connection.assert_called_once()


@pytest.mark.usefixtures("mqtt_client_mock")
async def test_unix_socket_cannot_connect(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test an error is shown when the broker does not accept the connection."""
    mock_try_connection.return_value = False

    result = await async_start_broker_flow(hass, "socket")
    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SOCKET: SOCKET_USER_INPUT_PATH, OTHER_SETTINGS: {}}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "socket"
    assert result["errors"] == {"base": "cannot_connect"}

    mock_try_connection.return_value = True
    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SOCKET: SOCKET_USER_INPUT_PATH, OTHER_SETTINGS: {}}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_ssl_context", "mock_process_uploaded_file")
async def test_reconfigure_network_entry_to_unix_socket(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test switching to a unix socket keeps all other settings."""
    entry_data = {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 1234,
        CONF_USERNAME: "user",
        CONF_PASSWORD: "secret",
        CONF_CLIENT_ID: "my-client",
        mqtt.CONF_KEEPALIVE: 30,
        mqtt.CONF_TRANSPORT: "websockets",
        mqtt.CONF_WS_HEADERS: {"header_1": "custom_header1"},
        mqtt.CONF_WS_PATH: "/some_path",
        mqtt.CONF_CERTIFICATE: "auto",
    }
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
        data=entry_data,
    )
    config_entry.add_to_hass(hass)
    mock_try_connection.return_value = True

    result = await async_start_reconfigure_broker_flow(hass, config_entry, "socket")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "socket"
    suggested = {
        key: get_schema_suggested_value(result["data_schema"].schema, key)
        for key in (CONF_SOCKET, CONF_USERNAME, CONF_PASSWORD)
    }
    assert suggested == {
        CONF_SOCKET: None,
        CONF_USERNAME: "user",
        CONF_PASSWORD: PWD_NOT_CHANGED,
    }

    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_SOCKET: SOCKET_USER_INPUT_PATH,
                CONF_USERNAME: "user",
                CONF_PASSWORD: PWD_NOT_CHANGED,
                OTHER_SETTINGS: {CONF_CLIENT_ID: "my-client", mqtt.CONF_KEEPALIVE: 30},
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Wait for the scheduled reload while the connection is still mocked
    await hass.async_block_till_done()

    expected_data = entry_data | {
        CONF_SOCKET: SOCKET_USER_INPUT_PATH,
        CONF_USE_UNIX_SOCKET: True,
    }
    assert config_entry.data == expected_data
    mock_try_connection.assert_called_once_with(expected_data)


@pytest.mark.usefixtures("mock_ssl_context", "mock_process_uploaded_file")
async def test_reconfigure_unix_socket_entry_to_network(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test switching back to the network keeps the broker and the socket path."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
        data=ADD_ON_SOCKET_ENTRY_DATA | {mqtt.CONF_KEEPALIVE: 30},
    )
    config_entry.add_to_hass(hass)
    mock_try_connection.return_value = True

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["step_id"] == "broker"
    schema = result["data_schema"].schema
    other_settings_schema = schema[OTHER_SETTINGS].schema.schema
    assert get_schema_suggested_value(schema, mqtt.CONF_BROKER) == "core-mosquitto"
    assert get_schema_suggested_value(schema, CONF_PORT) == 1883
    assert get_schema_suggested_value(schema, CONF_USERNAME) == "mock-user"
    assert get_schema_suggested_value(other_settings_schema, mqtt.CONF_KEEPALIVE) == 30

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "core-mosquitto",
            CONF_PORT: 1883,
            CONF_USERNAME: "mock-user",
            CONF_PASSWORD: PWD_NOT_CHANGED,
            OTHER_SETTINGS: {
                mqtt.CONF_TRANSPORT: "tcp",
                mqtt.CONF_KEEPALIVE: 30,
                SET_CLIENT_CERT: False,
                SET_CA_CERT: "off",
            },
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == ADD_ON_TCP_SOCKET_ENTRY_DATA | {
        mqtt.CONF_KEEPALIVE: 30,
        mqtt.CONF_TRANSPORT: "tcp",
    }


@pytest.mark.parametrize("discovery_info", [SOCKET_DISCOVERY])
@pytest.mark.parametrize(
    ("entry_data", "expected_path"),
    [
        pytest.param(ADD_ON_TCP_ENTRY_DATA, SOCKET_PATH, id="broker_of_the_app"),
        pytest.param(
            ADD_ON_TCP_ENTRY_DATA | {mqtt.CONF_BROKER: "other-broker"},
            None,
            id="other_broker",
        ),
        pytest.param(
            ADD_ON_TCP_SOCKET_ENTRY_DATA | {"socket": "/path/to/other/mosquitto.sock"},
            "/path/to/other/mosquitto.sock",
            id="entry_has_socket",
        ),
    ],
)
@pytest.mark.usefixtures("mqtt_client_mock", "supervisor", "addon_running")
async def test_reconfigure_network_to_socket_suggests_socket(
    hass: HomeAssistant, entry_data: dict[str, Any], expected_path: str | None
) -> None:
    """Test the socket path of the entry or of the app is suggested."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)

    result = await async_start_reconfigure_broker_flow(hass, config_entry, "socket")

    assert result["step_id"] == "socket"
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_SOCKET)
        == expected_path
    )


@pytest.mark.usefixtures("mqtt_client_mock", "supervisor")
async def test_reconfigure_network_to_socket_discovery_unavailable(
    hass: HomeAssistant,
) -> None:
    """Test no socket path is suggested when the app discovery is unavailable."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=ADD_ON_TCP_ENTRY_DATA,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    addon_manager = MagicMock()
    addon_manager.async_get_addon_discovery_info = AsyncMock(side_effect=AddonError)

    with patch(
        "homeassistant.components.mqtt.config_flow.get_addon_manager",
        return_value=addon_manager,
    ):
        result = await async_start_reconfigure_broker_flow(hass, config_entry, "socket")

    assert result["step_id"] == "socket"
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_SOCKET) is None


@pytest.mark.parametrize(
    ("entry_data", "placeholders"),
    [
        pytest.param(
            MOCK_BROKER_ENTRY_DATA,
            {"broker_marker": "✓ ", "socket_marker": ""},
            id="network",
        ),
        pytest.param(
            ADD_ON_SOCKET_ENTRY_DATA,
            {"broker_marker": "", "socket_marker": "✓ "},
            id="unix_socket",
        ),
    ],
)
async def test_reconfigure_menu_marks_current_connection(
    hass: HomeAssistant, entry_data: dict[str, Any], placeholders: dict[str, str]
) -> None:
    """Test the reconfigure menu shows how Home Assistant is connected now."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"
    assert result["menu_options"] == ["broker", "socket"]
    assert result["description_placeholders"] == placeholders


@pytest.mark.usefixtures("mock_ssl_context", "mock_process_uploaded_file")
@pytest.mark.parametrize(
    "mqtt_config_entry_data",
    [
        {
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1234,
            mqtt.CONF_TRANSPORT: "websockets",
            mqtt.CONF_WS_HEADERS: {"header_1": "custom_header1"},
            mqtt.CONF_WS_PATH: "/some_path",
        }
    ],
)
async def test_reconfigure_flow_form(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_process_uploaded_file: MagicMock,
) -> None:
    """Test reconfigure flow with existing certificates set in the config entry."""
    await mqtt_mock_entry()
    entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]

    # Add certificates to the current entry
    entry_data = MOCK_BROKER_ENTRY_DATA | {
        mqtt.CONF_CERTIFICATE: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
        mqtt.CONF_CLIENT_CERT: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
        mqtt.CONF_CLIENT_KEY: MOCK_CLIENT_KEY.decode(encoding="utf-8"),
    }
    hass.config_entries.async_update_entry(entry, data=entry_data)
    await hass.async_block_till_done()

    result = await async_start_reconfigure_broker_flow(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"
    assert result["errors"] == {}
    assert (
        get_schema_suggested_value(
            result["data_schema"].schema[OTHER_SETTINGS].schema.schema,
            SET_CLIENT_CERT,
        )
        is True
    )
    assert (
        get_schema_suggested_value(
            result["data_schema"].schema[OTHER_SETTINGS].schema.schema, SET_CA_CERT
        )
        == "custom"
    )

    # Keep current certificate files
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "10.10.10,10",
            CONF_PORT: 1234,
            OTHER_SETTINGS: {
                SET_CA_CERT: "custom",
                SET_CLIENT_CERT: True,
                mqtt.CONF_TRANSPORT: "websockets",
                mqtt.CONF_WS_HEADERS: '{"header_1": "custom_header1"}',
                mqtt.CONF_WS_PATH: "/some_new_path",
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        mqtt.CONF_BROKER: "10.10.10,10",
        CONF_PORT: 1234,
        mqtt.CONF_TRANSPORT: "websockets",
        mqtt.CONF_WS_HEADERS: {"header_1": "custom_header1"},
        mqtt.CONF_WS_PATH: "/some_new_path",
        mqtt.CONF_CERTIFICATE: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
        mqtt.CONF_CLIENT_CERT: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
        mqtt.CONF_CLIENT_KEY: MOCK_CLIENT_KEY.decode(encoding="utf-8"),
    }
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("mock_ssl_context")
async def test_reconfigure_with_certificate_files(
    hass: HomeAssistant,
    mock_try_connection_success: MqttMockPahoClient,
    mock_certificate_files: dict[str, str],
) -> None:
    """Test replacing uploaded certificates with certificate file paths."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            mqtt.CONF_CERTIFICATE: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
            mqtt.CONF_CLIENT_CERT: MOCK_GENERIC_CERT.decode(encoding="utf-8"),
            mqtt.CONF_CLIENT_KEY: MOCK_CLIENT_KEY.decode(encoding="utf-8"),
        },
    )
    config_entry.add_to_hass(hass)

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            OTHER_SETTINGS: {
                SET_CA_CERT: "custom",
                SET_CLIENT_CERT: True,
                mqtt.CONF_TRANSPORT: "tcp",
            }
            | mock_certificate_files,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Wait for the scheduled reload while the connection is still mocked
    await hass.async_block_till_done()

    # The uploaded certificates are replaced by the file paths
    assert config_entry.data == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 8883,
        mqtt.CONF_TRANSPORT: "tcp",
        CONF_CERTIFICATE_FILE: mock_certificate_files[CONF_CERTIFICATE_FILE],
        CONF_CLIENT_CERT_FILE: mock_certificate_files[CONF_CLIENT_CERT_FILE],
        CONF_CLIENT_KEY_FILE: mock_certificate_files[CONF_CLIENT_KEY_FILE],
    }
    assert mock_try_connection_success.tls_set.mock_calls[0] == call(
        mock_certificate_files[CONF_CERTIFICATE_FILE],
        certfile=mock_certificate_files[CONF_CLIENT_CERT_FILE],
        keyfile=mock_certificate_files[CONF_CLIENT_KEY_FILE],
        tls_version=PROTOCOL_TLS_CLIENT,
    )

    # Test the suggested values when the file paths are set
    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    other_settings_schema = result["data_schema"].schema[OTHER_SETTINGS].schema.schema
    for key, value in (
        {SET_CA_CERT: "custom", SET_CLIENT_CERT: True} | mock_certificate_files
    ).items():
        assert get_schema_suggested_value(other_settings_schema, key) == value


@pytest.mark.usefixtures("mock_ssl_context")
@pytest.mark.parametrize(
    ("update_listeners", "reloads"),
    [
        # The update listener reloads the entry
        pytest.param([AsyncMock()], 0, id="update_listener"),
        # The client failed to set up before the update listener was registered
        pytest.param([], 1, id="no_update_listener"),
    ],
)
async def test_reconfigure_reloads_entry_that_failed_to_set_up(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_certificate_files: dict[str, str],
    update_listeners: list[AsyncMock],
    reloads: int,
) -> None:
    """Test reconfiguring an entry without an update listener reloads it."""
    mock_try_connection.return_value = True
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
        data={mqtt.CONF_BROKER: "test-broker", CONF_PORT: 8883},
        state=ConfigEntryState.SETUP_RETRY,
    )
    config_entry.add_to_hass(hass)
    config_entry.update_listeners.extend(update_listeners)

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                mqtt.CONF_BROKER: "test-broker",
                CONF_PORT: 8883,
                OTHER_SETTINGS: {
                    SET_CA_CERT: "custom",
                    SET_CLIENT_CERT: True,
                    mqtt.CONF_TRANSPORT: "tcp",
                }
                | mock_certificate_files,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_reload.call_count == reloads


@pytest.mark.usefixtures("mock_ssl_context")
@pytest.mark.parametrize(
    ("set_ca_cert", "expected_ca_settings"),
    [
        pytest.param("off", {}, id="ca_validation_off"),
        pytest.param("auto", {mqtt.CONF_CERTIFICATE: "auto"}, id="ca_validation_auto"),
    ],
)
async def test_reconfigure_ignores_file_paths_of_disabled_settings(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_certificate_files: dict[str, str],
    set_ca_cert: str,
    expected_ca_settings: dict[str, str],
) -> None:
    """Test pre-filled file paths are not used when their setting is disabled."""
    mock_try_connection.return_value = True
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
        }
        | mock_certificate_files,
    )
    config_entry.add_to_hass(hass)

    result = await async_start_reconfigure_broker_flow(hass, config_entry)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            OTHER_SETTINGS: {
                SET_CA_CERT: set_ca_cert,
                SET_CLIENT_CERT: False,
                mqtt.CONF_TRANSPORT: "tcp",
            }
            | mock_certificate_files,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert (
        config_entry.data
        == {
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            mqtt.CONF_TRANSPORT: "tcp",
        }
        | expected_ca_settings
    )


@pytest.mark.usefixtures("mock_ssl_context")
@pytest.mark.parametrize(
    ("uploads", "file_paths", "missing_file_paths", "error"),
    [
        pytest.param(
            (mqtt.CONF_CERTIFICATE,),
            (CONF_CERTIFICATE_FILE,),
            (),
            "upload_and_file_path",
            id="ca_cert_upload_and_file_path",
        ),
        pytest.param(
            (mqtt.CONF_CLIENT_CERT, mqtt.CONF_CLIENT_KEY),
            (CONF_CLIENT_CERT_FILE,),
            (),
            "upload_and_file_path",
            id="client_cert_upload_and_file_path",
        ),
        pytest.param(
            (mqtt.CONF_CLIENT_CERT, mqtt.CONF_CLIENT_KEY),
            (CONF_CLIENT_KEY_FILE,),
            (),
            "upload_and_file_path",
            id="client_key_upload_and_file_path",
        ),
        pytest.param(
            (),
            (CONF_CLIENT_CERT_FILE,),
            (),
            "invalid_inclusion",
            id="client_cert_file_path_without_key",
        ),
        pytest.param(
            (mqtt.CONF_CLIENT_KEY,),
            (CONF_CLIENT_CERT_FILE,),
            (),
            "invalid_inclusion",
            id="client_cert_file_path_with_uploaded_key",
        ),
        pytest.param(
            (mqtt.CONF_CLIENT_CERT,),
            (CONF_CLIENT_KEY_FILE,),
            (),
            "invalid_inclusion",
            id="uploaded_client_cert_with_key_file_path",
        ),
        pytest.param(
            (),
            (CONF_CERTIFICATE_FILE, CONF_CLIENT_KEY_FILE),
            (CONF_CLIENT_CERT_FILE,),
            "cannot_read_client_cert_file",
            id="missing_client_cert_file",
        ),
        pytest.param(
            (),
            (CONF_CERTIFICATE_FILE, CONF_CLIENT_CERT_FILE),
            (CONF_CLIENT_KEY_FILE,),
            "cannot_read_client_key_file",
            id="missing_client_key_file",
        ),
        pytest.param(
            (),
            (CONF_CLIENT_CERT_FILE, CONF_CLIENT_KEY_FILE),
            (CONF_CERTIFICATE_FILE,),
            "cannot_read_certificate_file",
            id="missing_ca_cert_file",
        ),
        pytest.param(
            (),
            (CONF_CLIENT_CERT_FILE, CONF_CLIENT_KEY_FILE),
            (),
            "ca_certificate_missing",
            id="custom_ca_cert_without_certificate",
        ),
        pytest.param(
            (),
            (CONF_CERTIFICATE_FILE,),
            (),
            "client_certificate_missing",
            id="client_cert_without_certificate",
        ),
    ],
)
async def test_certificate_file_path_validation(
    hass: HomeAssistant,
    tmp_path: Path,
    mock_try_connection: MagicMock,
    mock_process_uploaded_file: MagicMock,
    mock_certificate_files: dict[str, str],
    uploads: tuple[str, ...],
    file_paths: tuple[str, ...],
    missing_file_paths: tuple[str, ...],
    error: str,
) -> None:
    """Test validation of certificate file paths in the config flow."""
    mock_try_connection.return_value = True
    result = await async_start_broker_flow(hass)
    assert result["type"] is FlowResultType.FORM

    other_settings: dict[str, Any] = {
        SET_CA_CERT: "custom",
        SET_CLIENT_CERT: True,
        mqtt.CONF_TRANSPORT: "tcp",
    }
    other_settings |= {key: mock_process_uploaded_file.file_id[key] for key in uploads}
    other_settings |= {key: mock_certificate_files[key] for key in file_paths}
    other_settings |= {
        key: str(tmp_path / "does_not_exist.pem") for key in missing_file_paths
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            OTHER_SETTINGS: other_settings,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    # Correct the settings by only using file paths
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            OTHER_SETTINGS: {
                SET_CA_CERT: "custom",
                SET_CLIENT_CERT: True,
                mqtt.CONF_TRANSPORT: "tcp",
            }
            | mock_certificate_files,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 8883,
        mqtt.CONF_TRANSPORT: "tcp",
        CONF_CERTIFICATE_FILE: mock_certificate_files[CONF_CERTIFICATE_FILE],
        CONF_CLIENT_CERT_FILE: mock_certificate_files[CONF_CLIENT_CERT_FILE],
        CONF_CLIENT_KEY_FILE: mock_certificate_files[CONF_CLIENT_KEY_FILE],
    }


@pytest.mark.usefixtures("mock_ssl_context")
@pytest.mark.parametrize(
    ("settings", "error"),
    [
        pytest.param(
            {CONF_CLIENT_CERT_FILE: "ssl/client.pem"},
            "file_path_not_absolute",
            id="relative_client_cert_file_path",
        ),
        pytest.param(
            {CONF_CERTIFICATE_FILE: "ssl/ca.pem"},
            "file_path_not_absolute",
            id="relative_ca_cert_file_path",
        ),
        pytest.param(
            {CONF_CLIENT_KEY_PASSWORD: "secret"},
            "client_key_password_with_file",
            id="client_key_password_with_file_path",
        ),
    ],
)
async def test_certificate_file_path_settings_invalid(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_certificate_files: dict[str, str],
    settings: dict[str, str],
    error: str,
) -> None:
    """Test certificate file path settings that are not supported."""
    mock_try_connection.return_value = True
    user_input = {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 8883,
        OTHER_SETTINGS: {
            SET_CA_CERT: "custom",
            SET_CLIENT_CERT: True,
            mqtt.CONF_TRANSPORT: "tcp",
        }
        | mock_certificate_files,
    }
    result = await async_start_broker_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=user_input | {OTHER_SETTINGS: user_input[OTHER_SETTINGS] | settings},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    mock_try_connection.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_ssl_context")
@pytest.mark.parametrize(
    ("unreadable_file", "error"),
    [
        pytest.param(
            CONF_CLIENT_CERT_FILE,
            "cannot_read_client_cert_file",
            id="unreadable_client_cert_file",
        ),
        pytest.param(
            CONF_CLIENT_KEY_FILE,
            "cannot_read_client_key_file",
            id="unreadable_client_key_file",
        ),
        pytest.param(
            CONF_CERTIFICATE_FILE,
            "cannot_read_certificate_file",
            id="unreadable_ca_cert_file",
        ),
    ],
)
async def test_certificate_file_cannot_be_read(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_certificate_files: dict[str, str],
    unreadable_file: str,
    error: str,
) -> None:
    """Test an existing certificate file that cannot be read."""
    mock_try_connection.return_value = True
    user_input = {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 8883,
        OTHER_SETTINGS: {
            SET_CA_CERT: "custom",
            SET_CLIENT_CERT: True,
            mqtt.CONF_TRANSPORT: "tcp",
        }
        | mock_certificate_files,
    }
    result = await async_start_broker_flow(hass)

    def _open(file: str, *args: Any, **kwargs: Any) -> Any:
        """Refuse to open the unreadable file."""
        if file == mock_certificate_files[unreadable_file]:
            raise PermissionError(13, "Permission denied")
        return open(file, *args, **kwargs)

    def _access(path: str, mode: int) -> bool:
        """Refuse access to the unreadable file."""
        return path != mock_certificate_files[unreadable_file]

    with (
        patch(
            "homeassistant.components.mqtt.config_flow.open",
            side_effect=_open,
            create=True,
        ),
        patch(
            "homeassistant.components.mqtt.config_flow.os.access",
            side_effect=_access,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_ssl_context")
async def test_certificate_files_cannot_be_loaded(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    mock_certificate_files: dict[str, str],
) -> None:
    """Test an error is shown when the certificates cannot be loaded to connect."""
    user_input = {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 8883,
        OTHER_SETTINGS: {
            SET_CA_CERT: "custom",
            SET_CLIENT_CERT: True,
            mqtt.CONF_TRANSPORT: "tcp",
        }
        | mock_certificate_files,
    }
    result = await async_start_broker_flow(hass)
    # The files were replaced after they were checked
    mock_try_connection.side_effect = FileNotFoundError(2, "No such file")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_load_certificates"}

    mock_try_connection.side_effect = None
    mock_try_connection.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


def _generate_certificate_and_key() -> tuple[bytes, bytes, ec.EllipticCurvePrivateKey]:
    """Generate a self signed PEM encoded certificate and private key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mqtt-client")])
    now = dt_util.utcnow()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=90))
        .sign(key, hashes.SHA256())
    )
    return (
        certificate.public_bytes(Encoding.PEM),
        key.private_bytes(
            Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()
        ),
        key,
    )


def _invalid_client_cert(files: dict[str, Path]) -> None:
    """Install an invalid client certificate file."""
    files[CONF_CLIENT_CERT_FILE].write_text("invalid")


def _invalid_client_key(files: dict[str, Path]) -> None:
    """Install an invalid private key file."""
    files[CONF_CLIENT_KEY_FILE].write_text("invalid")


def _encrypted_client_key(files: dict[str, Path]) -> None:
    """Install an encrypted private key file."""
    _, _, key = _generate_certificate_and_key()
    files[CONF_CLIENT_KEY_FILE].write_bytes(
        key.private_bytes(
            Encoding.PEM,
            PrivateFormat.TraditionalOpenSSL,
            BestAvailableEncryption(b"secret"),
        )
    )


def _mismatching_client_key(files: dict[str, Path]) -> None:
    """Install a private key that does not match the client certificate."""
    _, key, _ = _generate_certificate_and_key()
    files[CONF_CLIENT_KEY_FILE].write_bytes(key)


def _invalid_ca_cert(files: dict[str, Path]) -> None:
    """Install an invalid CA certificate file."""
    files[CONF_CERTIFICATE_FILE].write_text(
        "-----BEGIN CERTIFICATE-----\ninvalid\n-----END CERTIFICATE-----\n"
    )


@pytest.mark.parametrize(
    ("install_invalid_file", "error"),
    [
        pytest.param(_invalid_client_cert, "bad_client_cert", id="invalid_client_cert"),
        pytest.param(_invalid_client_key, "client_key_error", id="invalid_client_key"),
        pytest.param(
            _encrypted_client_key, "client_key_error", id="encrypted_client_key"
        ),
        pytest.param(
            _mismatching_client_key, "bad_client_cert_key", id="mismatching_client_key"
        ),
        pytest.param(_invalid_ca_cert, "bad_certificate", id="invalid_ca_cert"),
    ],
)
async def test_certificate_file_content_validation(
    hass: HomeAssistant,
    tmp_path: Path,
    mock_try_connection: MagicMock,
    install_invalid_file: Callable[[dict[str, Path]], None],
    error: str,
) -> None:
    """Test the content of certificate files is validated in the config flow."""
    mock_try_connection.return_value = True
    certificate, key, _ = _generate_certificate_and_key()
    files = {
        CONF_CERTIFICATE_FILE: tmp_path / "ca.pem",
        CONF_CLIENT_CERT_FILE: tmp_path / "client.pem",
        CONF_CLIENT_KEY_FILE: tmp_path / "client_key.pem",
    }
    # Use the self signed client certificate as CA certificate
    files[CONF_CERTIFICATE_FILE].write_bytes(certificate)
    files[CONF_CLIENT_CERT_FILE].write_bytes(certificate)
    files[CONF_CLIENT_KEY_FILE].write_bytes(key)
    install_invalid_file(files)
    file_paths = {conf: str(file_path) for conf, file_path in files.items()}
    user_input = {
        mqtt.CONF_BROKER: "test-broker",
        CONF_PORT: 8883,
        OTHER_SETTINGS: {
            SET_CA_CERT: "custom",
            SET_CLIENT_CERT: True,
            mqtt.CONF_TRANSPORT: "tcp",
        }
        | file_paths,
    }

    result = await async_start_broker_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    # Install valid files again
    files[CONF_CERTIFICATE_FILE].write_bytes(certificate)
    files[CONF_CLIENT_CERT_FILE].write_bytes(certificate)
    files[CONF_CLIENT_KEY_FILE].write_bytes(key)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (
        result["data"]
        == {
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 8883,
            mqtt.CONF_TRANSPORT: "tcp",
        }
        | file_paths
    )


@pytest.mark.usefixtures(
    "mock_try_connection", "mock_ssl_context", "mock_process_uploaded_file"
)
@pytest.mark.parametrize(
    "mqtt_config_entry_data",
    [
        {
            mqtt.CONF_BROKER: "test-broker",
            CONF_USERNAME: "mqtt-user",
            CONF_PASSWORD: "mqtt-password",
            CONF_PORT: 1234,
            mqtt.CONF_TRANSPORT: "websockets",
            mqtt.CONF_WS_HEADERS: {"header_1": "custom_header1"},
            mqtt.CONF_WS_PATH: "/some_path",
        }
    ],
)
async def test_reconfigure_no_changed_password(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test reconfigure flow."""
    await mqtt_mock_entry()
    entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await async_start_reconfigure_broker_flow(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "broker"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            mqtt.CONF_BROKER: "10.10.10,10",
            CONF_USERNAME: "mqtt-user",
            CONF_PASSWORD: PWD_NOT_CHANGED,
            CONF_PORT: 1234,
            OTHER_SETTINGS: {
                SET_CA_CERT: "auto",
                SET_CLIENT_CERT: False,
                mqtt.CONF_TRANSPORT: "websockets",
                mqtt.CONF_WS_HEADERS: '{"header_1": "custom_header1"}',
                mqtt.CONF_WS_PATH: "/some_new_path",
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        mqtt.CONF_BROKER: "10.10.10,10",
        CONF_USERNAME: "mqtt-user",
        CONF_PASSWORD: "mqtt-password",
        CONF_PORT: 1234,
        mqtt.CONF_CERTIFICATE: "auto",
        mqtt.CONF_TRANSPORT: "websockets",
        mqtt.CONF_WS_HEADERS: {"header_1": "custom_header1"},
        mqtt.CONF_WS_PATH: "/some_new_path",
    }
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    (
        "version",
        "minor_version",
        "data",
        "options",
        "expected_version",
        "expected_minor_version",
    ),
    [
        (1, 1, MOCK_BROKER_ENTRY_DATA | MOCK_ENTRY_OPTIONS, {}, 2, 1),
        (1, 2, MOCK_BROKER_ENTRY_DATA, MOCK_ENTRY_OPTIONS, 2, 1),
        (2, 1, MOCK_BROKER_ENTRY_DATA, MOCK_ENTRY_OPTIONS, 2, 1),
    ],
)
@pytest.mark.usefixtures("mock_reload_after_entry_update")
async def test_migrate_config_entry(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    version: int,
    minor_version: int,
    data: dict[str, Any],
    options: dict[str, Any],
    expected_version: int,
    expected_minor_version: int,
) -> None:
    """Test migrating a config entry."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    # Mock to a migratable or compatbible config entry version
    hass.config_entries.async_update_entry(
        config_entry,
        data=data,
        options=options,
        version=version,
        minor_version=minor_version,
    )
    await hass.async_block_till_done()
    # Start MQTT
    await mqtt_mock_entry()
    await hass.async_block_till_done()
    assert (
        config_entry.data | config_entry.options
        == MOCK_BROKER_ENTRY_DATA | MOCK_ENTRY_OPTIONS
    )
    assert config_entry.version == expected_version
    assert config_entry.minor_version == expected_minor_version


@pytest.mark.parametrize(
    (
        "config_subentries_data",
        "mock_device_user_input",
        "mock_entity_user_input",
        "mock_entity_details_user_input",
        "mock_entity_details_failed_user_input",
        "mock_mqtt_user_input",
        "mock_failed_mqtt_user_input",
        "entity_name",
    ),
    [
        pytest.param(
            MOCK_ALARM_CONTROL_PANEL_LOCAL_CODE_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Alarm"},
            {
                "entity_category": "config",
                "supported_features": ["arm_home", "arm_away", "trigger"],
                "alarm_control_panel_code_mode": "local_code",
            },
            (),
            {
                "command_topic": "test-topic",
                "state_topic": "test-topic",
                "command_template": "{{action}}",
                "value_template": "{{ value_json.value }}",
                "code": "1234",
                "code_arm_required": True,
                "code_disarm_required": True,
                "code_trigger_required": True,
                "retain": False,
                "alarm_control_panel_payload_settings": {
                    "payload_arm_away": "ARM_AWAY",
                    "payload_arm_custom_bypass": "ARM_CUSTOM_BYPASS",
                    "payload_arm_home": "ARM_HOME",
                    "payload_arm_night": "ARM_NIGHT",
                    "payload_arm_vacation": "ARM_VACATION",
                    "payload_trigger": "TRIGGER",
                },
            },
            (
                (
                    {
                        "state_topic": "test-topic",
                        "command_topic": "test-topic#invalid",
                    },
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Alarm",
            id="alarm_control_panel_local_code",
        ),
        pytest.param(
            MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 1}},
            {"name": "Alarm"},
            {
                "supported_features": ["arm_home", "arm_away", "arm_custom_bypass"],
                "alarm_control_panel_code_mode": "remote_code",
            },
            (),
            {
                "command_topic": "test-topic",
                "state_topic": "test-topic",
                "command_template": "{{action}}",
                "value_template": "{{ value_json.value }}",
                "code_arm_required": True,
                "code_disarm_required": True,
                "code_trigger_required": True,
                "retain": False,
                "alarm_control_panel_payload_settings": {
                    "payload_arm_away": "ARM_AWAY",
                    "payload_arm_custom_bypass": "ARM_CUSTOM_BYPASS",
                    "payload_arm_home": "ARM_HOME",
                    "payload_arm_night": "ARM_NIGHT",
                    "payload_arm_vacation": "ARM_VACATION",
                    "payload_trigger": "TRIGGER",
                },
            },
            (),
            "Milk notifier Alarm",
            id="alarm_control_panel_remote_code",
        ),
        pytest.param(
            MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_TEXT_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 2}},
            {"name": "Alarm"},
            {
                "supported_features": ["arm_home", "arm_away", "arm_vacation"],
                "alarm_control_panel_code_mode": "remote_code_text",
            },
            (),
            {
                "command_topic": "test-topic",
                "state_topic": "test-topic",
                "command_template": "{{action}}",
                "value_template": "{{ value_json.value }}",
                "code_arm_required": True,
                "code_disarm_required": True,
                "code_trigger_required": True,
                "retain": False,
                "alarm_control_panel_payload_settings": {
                    "payload_arm_away": "ARM_AWAY",
                    "payload_arm_custom_bypass": "ARM_CUSTOM_BYPASS",
                    "payload_arm_home": "ARM_HOME",
                    "payload_arm_night": "ARM_NIGHT",
                    "payload_arm_vacation": "ARM_VACATION",
                    "payload_trigger": "TRIGGER",
                },
            },
            (),
            "Milk notifier Alarm",
            id="alarm_control_panel_remote_code_text",
        ),
        pytest.param(
            MOCK_BINARY_SENSOR_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 2}},
            {"name": "Hatch"},
            {"device_class": "door"},
            (),
            {
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                OTHER_SETTINGS: {"expire_after": 1200, "off_delay": 5},
            },
            (
                (
                    {"state_topic": "test-topic#invalid"},
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Hatch",
            id="binary_sensor",
        ),
        pytest.param(
            MOCK_BUTTON_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 2}},
            {"name": "Restart"},
            {"device_class": "restart"},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "payload_press": "PRESS",
                "retain": False,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
            ),
            "Milk notifier Restart",
            id="button",
        ),
        pytest.param(
            MOCK_CLIMATE_HIGH_LOW_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Cooler"},
            {
                "temperature_unit": "C",
                "climate_feature_action": False,
                "climate_feature_current_humidity": False,
                "climate_feature_current_temperature": False,
                "climate_feature_power": False,
                "climate_feature_preset_modes": False,
                "climate_feature_fan_modes": False,
                "climate_feature_swing_horizontal_modes": False,
                "climate_feature_swing_modes": False,
                "climate_feature_target_temperature": "high_low",
                "climate_feature_target_humidity": False,
            },
            (),
            {
                "mode_command_topic": "mode-command-topic",
                "mode_command_template": "{{ value }}",
                "mode_state_topic": "mode-state-topic",
                "mode_state_template": "{{ value_json.mode }}",
                "modes": ["off", "heat", "cool", "auto"],
                # high/low target temperature
                "target_temperature_settings": {
                    "temperature_low_command_topic": "temperature-low-command-topic",
                    "temperature_low_command_template": "{{ value }}",
                    "temperature_low_state_topic": "temperature-low-state-topic",
                    "temperature_low_state_template": (
                        "{{ value_json.temperature_low }}"
                    ),
                    "temperature_high_command_topic": "temperature-high-command-topic",
                    "temperature_high_command_template": "{{ value }}",
                    "temperature_high_state_topic": "temperature-high-state-topic",
                    "temperature_high_state_template": (
                        "{{ value_json.temperature_high }}"
                    ),
                    "min_temp": 8,
                    "max_temp": 28,
                    "precision": "0.1",
                    "temp_step": 1.0,
                    "initial": 19.0,
                },
            },
            (),
            "Milk notifier Cooler",
            id="climate_high_low",
        ),
        pytest.param(
            MOCK_CLIMATE_NO_TARGET_TEMP_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Cooler"},
            {
                "temperature_unit": "C",
                "climate_feature_action": False,
                "climate_feature_current_humidity": False,
                "climate_feature_current_temperature": False,
                "climate_feature_power": False,
                "climate_feature_preset_modes": False,
                "climate_feature_fan_modes": False,
                "climate_feature_swing_horizontal_modes": False,
                "climate_feature_swing_modes": False,
                "climate_feature_target_temperature": "none",
                "climate_feature_target_humidity": False,
            },
            (),
            {
                "mode_command_topic": "mode-command-topic",
                "mode_command_template": "{{ value }}",
                "mode_state_topic": "mode-state-topic",
                "mode_state_template": "{{ value_json.mode }}",
                "modes": ["off", "heat", "cool", "auto"],
            },
            (),
            "Milk notifier Cooler",
            id="climate_no_target_temp",
        ),
        pytest.param(
            MOCK_CLIMATE_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Cooler"},
            {
                "temperature_unit": "C",
                "climate_feature_action": True,
                "climate_feature_current_humidity": True,
                "climate_feature_current_temperature": True,
                "climate_feature_power": True,
                "climate_feature_preset_modes": True,
                "climate_feature_fan_modes": True,
                "climate_feature_swing_horizontal_modes": True,
                "climate_feature_swing_modes": True,
                "climate_feature_target_temperature": "single",
                "climate_feature_target_humidity": True,
            },
            (),
            {
                "mode_command_topic": "mode-command-topic",
                "mode_command_template": "{{ value }}",
                "mode_state_topic": "mode-state-topic",
                "mode_state_template": "{{ value_json.mode }}",
                "modes": ["off", "heat", "cool", "auto"],
                # single target temperature
                "target_temperature_settings": {
                    "temperature_command_topic": "temperature-command-topic",
                    "temperature_command_template": "{{ value }}",
                    "temperature_state_topic": "temperature-state-topic",
                    "temperature_state_template": "{{ value_json.temperature }}",
                    "min_temp": 8,
                    "max_temp": 28,
                    "precision": "0.1",
                    "temp_step": 1.0,
                    "initial": 19.0,
                },
                # power settings
                "climate_power_settings": {
                    "power_command_topic": "power-command-topic",
                    "power_command_template": "{{ value }}",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                },
                # current action settings
                "climate_action_settings": {
                    "action_topic": "action-topic",
                    "action_template": "{{ value_json.current_action }}",
                },
                # target humidity
                "target_humidity_settings": {
                    "target_humidity_command_topic": "target-humidity-command-topic",
                    "target_humidity_command_template": "{{ value }}",
                    "target_humidity_state_topic": "target-humidity-state-topic",
                    "target_humidity_state_template": (
                        "{{ value_json.target_humidity }}"
                    ),
                    "min_humidity": 20,
                    "max_humidity": 80,
                },
                # current temperature
                "current_temperature_settings": {
                    "current_temperature_topic": "current-temperature-topic",
                    "current_temperature_template": "{{ value_json.temperature }}",
                },
                # current humidity
                "current_humidity_settings": {
                    "current_humidity_topic": "current-humidity-topic",
                    "current_humidity_template": "{{ value_json.humidity }}",
                },
                # preset mode
                "climate_preset_mode_settings": {
                    "preset_mode_command_topic": "preset-mode-command-topic",
                    "preset_mode_command_template": "{{ value }}",
                    "preset_mode_state_topic": "preset-mode-state-topic",
                    "preset_mode_value_template": "{{ value_json.preset_mode }}",
                    "preset_modes": ["auto", "eco"],
                },
                # fan mode
                "climate_fan_mode_settings": {
                    "fan_mode_command_topic": "fan-mode-command-topic",
                    "fan_mode_command_template": "{{ value }}",
                    "fan_mode_state_topic": "fan-mode-state-topic",
                    "fan_mode_state_template": "{{ value_json.fan_mode }}",
                    "fan_modes": ["off", "low", "medium", "high"],
                },
                # swing mode
                "climate_swing_mode_settings": {
                    "swing_mode_command_topic": "swing-mode-command-topic",
                    "swing_mode_command_template": "{{ value }}",
                    "swing_mode_state_topic": "swing-mode-state-topic",
                    "swing_mode_state_template": "{{ value_json.swing_mode }}",
                    "swing_modes": ["off", "on"],
                },
                # swing horizontal mode
                "climate_swing_horizontal_mode_settings": {
                    "swing_horizontal_mode_command_topic": (
                        "swing-horizontal-mode-command-topic"
                    ),
                    "swing_horizontal_mode_command_template": "{{ value }}",
                    "swing_horizontal_mode_state_topic": (
                        "swing-horizontal-mode-state-topic"
                    ),
                    "swing_horizontal_mode_state_template": (
                        "{{ value_json.swing_horizontal_mode }}"
                    ),
                    "swing_horizontal_modes": ["off", "on"],
                },
            },
            (
                (
                    {
                        "modes": ["off", "heat", "cool", "auto"],
                        "target_temperature_settings": {
                            "temperature_command_topic": "test-topic#invalid"
                        },
                    },
                    {"target_temperature_settings": "invalid_publish_topic"},
                ),
                (
                    {
                        "modes": [],
                        "target_temperature_settings": {
                            "temperature_command_topic": "test-topic"
                        },
                    },
                    {"modes": "empty_list_not_allowed"},
                ),
                (
                    {
                        "modes": ["off", "heat", "cool", "auto"],
                        "target_temperature_settings": {
                            "temperature_command_topic": "test-topic",
                            "min_temp": 19.0,
                            "max_temp": 18.0,
                        },
                        "target_humidity_settings": {
                            "target_humidity_command_topic": "test-topic",
                            "min_humidity": 50,
                            "max_humidity": 40,
                        },
                        "climate_preset_mode_settings": {
                            "preset_mode_command_topic": "preset-mode-command-topic",
                            "preset_modes": ["none"],
                        },
                    },
                    {
                        "target_temperature_settings": "max_below_min_temperature",
                        "target_humidity_settings": "max_below_min_humidity",
                        "climate_preset_mode_settings": "preset_mode_none_not_allowed",
                    },
                ),
            ),
            "Milk notifier Cooler",
            id="climate_single",
        ),
        pytest.param(
            MOCK_COVER_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Blind"},
            {"device_class": "blind"},
            (),
            {
                "command_topic": "test-topic",
                "cover_position_settings": {
                    "position_template": "{{ value_json.position }}",
                    "position_topic": "test-topic/position",
                    "set_position_template": "{{ value }}",
                    "set_position_topic": "test-topic/position-set",
                },
                "state_topic": "test-topic",
                "retain": False,
                "cover_tilt_settings": {
                    "tilt_command_topic": "test-topic/tilt-set",
                    "tilt_command_template": "{{ value }}",
                    "tilt_status_topic": "test-topic/tilt",
                    "tilt_status_template": "{{ value_json.position }}",
                    "tilt_closed_value": 0,
                    "tilt_opened_value": 100,
                    "tilt_max": 100,
                    "tilt_min": 0,
                    "tilt_optimistic": False,
                },
            },
            (
                (
                    {"value_template": "{{ json_value.state }}"},
                    {
                        "value_template": (
                            "cover_value_template_must_be_used_with_state_topic"
                        )
                    },
                ),
                (
                    {"cover_position_settings": {"set_position_topic": "test-topic"}},
                    {
                        "cover_position_settings": (
                            "cover_get_and_set_position_must_be_set_together"
                        )
                    },
                ),
                (
                    {
                        "cover_position_settings": {
                            "set_position_template": "{{ value }}"
                        }
                    },
                    {
                        "cover_position_settings": (
                            "cover_set_position_template"
                            "_must_be_used_with"
                            "_set_position_topic"
                        )
                    },
                ),
                (
                    {
                        "cover_position_settings": {
                            "position_template": "{{ json_value.position }}"
                        }
                    },
                    {
                        "cover_position_settings": (
                            "cover_get_position_template"
                            "_must_be_used_with"
                            "_get_position_topic"
                        )
                    },
                ),
                (
                    {"cover_position_settings": {"set_position_topic": "{{ value }}"}},
                    {
                        "cover_position_settings": (
                            "cover_get_and_set_position_must_be_set_together"
                        )
                    },
                ),
                (
                    {"cover_tilt_settings": {"tilt_command_template": "{{ value }}"}},
                    {
                        "cover_tilt_settings": (
                            "cover_tilt_command_template"
                            "_must_be_used_with"
                            "_tilt_command_topic"
                        )
                    },
                ),
                (
                    {
                        "cover_tilt_settings": {
                            "tilt_status_template": "{{ json_value.position }}"
                        }
                    },
                    {
                        "cover_tilt_settings": (
                            "cover_tilt_status_template"
                            "_must_be_used_with"
                            "_tilt_status_topic"
                        )
                    },
                ),
            ),
            "Milk notifier Blind",
            id="cover",
        ),
        pytest.param(
            MOCK_DATE_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Delivery day"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Delivery day",
            id="date",
        ),
        pytest.param(
            MOCK_DATETIME_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Maintenance service"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "timezone": "GMT",
                "retain": False,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Maintenance service",
            id="datetime",
        ),
        pytest.param(
            MOCK_FAN_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Breezer"},
            {
                "fan_feature_speed": True,
                "fan_feature_preset_modes": True,
                "fan_feature_oscillation": True,
                "fan_feature_direction": True,
            },
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "state_value_template": "{{ value_json.value }}",
                "fan_speed_settings": {
                    "percentage_command_template": "{{ value }}",
                    "percentage_command_topic": "test-topic/pct",
                    "percentage_state_topic": "test-topic/pct",
                    "percentage_value_template": "{{ value_json.percentage }}",
                    "speed_range_min": 1,
                    "speed_range_max": 100,
                    "payload_reset_percentage": "None",
                },
                "fan_preset_mode_settings": {
                    "preset_modes": ["eco", "auto"],
                    "preset_mode_command_template": "{{ value }}",
                    "preset_mode_command_topic": "test-topic/prm",
                    "preset_mode_state_topic": "test-topic/prm",
                    "preset_mode_value_template": "{{ value_json.preset_mode }}",
                    "payload_reset_preset_mode": "None",
                },
                "fan_oscillation_settings": {
                    "oscillation_command_template": "{{ value }}",
                    "oscillation_command_topic": "test-topic/osc",
                    "oscillation_state_topic": "test-topic/osc",
                    "oscillation_value_template": "{{ value_json.oscillation }}",
                },
                "fan_direction_settings": {
                    "direction_command_template": "{{ value }}",
                    "direction_command_topic": "test-topic/dir",
                    "direction_state_topic": "test-topic/dir",
                    "direction_value_template": "{{ value_json.direction }}",
                },
                "retain": False,
                "optimistic": False,
            },
            (
                (
                    {
                        "command_topic": "test-topic#invalid",
                        "fan_speed_settings": {
                            "percentage_command_topic": "test-topic#invalid",
                        },
                        "fan_preset_mode_settings": {
                            "preset_modes": ["eco", "auto"],
                            "preset_mode_command_topic": "test-topic#invalid",
                        },
                        "fan_oscillation_settings": {
                            "oscillation_command_topic": "test-topic#invalid",
                        },
                        "fan_direction_settings": {
                            "direction_command_topic": "test-topic#invalid",
                        },
                    },
                    {
                        "command_topic": "invalid_publish_topic",
                        "fan_preset_mode_settings": "invalid_publish_topic",
                        "fan_speed_settings": "invalid_publish_topic",
                        "fan_oscillation_settings": "invalid_publish_topic",
                        "fan_direction_settings": "invalid_publish_topic",
                    },
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                        "fan_speed_settings": {
                            "percentage_command_topic": "test-topic",
                            "percentage_state_topic": "test-topic#invalid",
                        },
                        "fan_preset_mode_settings": {
                            "preset_modes": ["eco", "auto"],
                            "preset_mode_command_topic": "test-topic",
                            "preset_mode_state_topic": "test-topic#invalid",
                        },
                        "fan_oscillation_settings": {
                            "oscillation_command_topic": "test-topic",
                            "oscillation_state_topic": "test-topic#invalid",
                        },
                        "fan_direction_settings": {
                            "direction_command_topic": "test-topic",
                            "direction_state_topic": "test-topic#invalid",
                        },
                    },
                    {
                        "state_topic": "invalid_subscribe_topic",
                        "fan_preset_mode_settings": "invalid_subscribe_topic",
                        "fan_speed_settings": "invalid_subscribe_topic",
                        "fan_oscillation_settings": "invalid_subscribe_topic",
                        "fan_direction_settings": "invalid_subscribe_topic",
                    },
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "fan_speed_settings": {
                            "percentage_command_topic": "test-topic",
                        },
                        "fan_preset_mode_settings": {
                            "preset_modes": ["None", "auto"],
                            "preset_mode_command_topic": "test-topic",
                        },
                        "fan_oscillation_settings": {
                            "oscillation_command_topic": "test-topic",
                        },
                        "fan_direction_settings": {
                            "direction_command_topic": "test-topic",
                        },
                    },
                    {
                        "fan_preset_mode_settings": (
                            "fan_preset_mode_reset_in_preset_modes_list"
                        ),
                    },
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "fan_speed_settings": {
                            "percentage_command_topic": "test-topic",
                            "speed_range_min": 100,
                            "speed_range_max": 10,
                        },
                        "fan_preset_mode_settings": {
                            "preset_modes": ["eco", "auto"],
                            "preset_mode_command_topic": "test-topic",
                        },
                        "fan_oscillation_settings": {
                            "oscillation_command_topic": "test-topic",
                        },
                        "fan_direction_settings": {
                            "direction_command_topic": "test-topic",
                        },
                    },
                    {
                        "fan_speed_settings": (
                            "fan_speed_range_max_must_be_greater_than_speed_range_min"
                        ),
                    },
                ),
            ),
            "Milk notifier Breezer",
            id="fan",
        ),
        pytest.param(
            MOCK_IMAGE_SUBENTRY_DATA_IMAGE_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Merchandise"},
            {"image_processing_mode": "image_data"},
            (),
            {
                "image_topic": "test-topic",
                "content_type": "image/jpeg",
                "image_encoding": "b64",
            },
            (
                (
                    {"image_topic": "test-topic#invalid", "content_type": "image/jpeg"},
                    {"image_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Merchandise",
            id="notify_image_data",
        ),
        pytest.param(
            MOCK_IMAGE_SUBENTRY_DATA_IMAGE_URL,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Merchandise"},
            {"image_processing_mode": "image_url"},
            (),
            {
                "url_topic": "test-topic",
                "url_template": "{{ value_json.value }}",
            },
            (
                (
                    {"url_topic": "test-topic#invalid"},
                    {"url_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Merchandise",
            id="notify_image_url",
        ),
        pytest.param(
            MOCK_LIGHT_BASIC_KELVIN_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 1}},
            {"name": "Basic light"},
            {},
            {},
            {
                "command_topic": "test-topic",
                "state_topic": "test-topic",
                "state_value_template": "{{ value_json.value }}",
                "optimistic": True,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "light_brightness_settings": {
                            "brightness_command_topic": "test-topic#invalid"
                        },
                    },
                    {"light_brightness_settings": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        OTHER_SETTINGS: {"max_kelvin": 2000, "min_kelvin": 2000},
                    },
                    {
                        OTHER_SETTINGS: "max_below_min_kelvin",
                    },
                ),
            ),
            "Milk notifier Basic light",
            id="light_basic_kelvin",
        ),
        pytest.param(
            MOCK_LIGHT_JSON_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "JSON light"},
            {"schema": "json"},
            (),
            {
                "command_topic": "test-topic",
                "supported_color_modes": ["color_temp", "rgb"],
            },
            (
                (
                    {
                        "command_topic": "test-topic",
                        "supported_color_modes": ["brightness", "rgb"],
                    },
                    {"supported_color_modes": "invalid_supported_color_modes"},
                ),
            ),
            "Milk notifier JSON light",
            id="light_json_color_modes",
        ),
        pytest.param(
            MOCK_LOCK_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Lock"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "code_format": "^\\d{4}$",
                "optimistic": True,
                "retain": False,
                "lock_payload_settings": {
                    "payload_open": "OPEN",
                    "payload_lock": "LOCK",
                    "payload_unlock": "UNLOCK",
                    "payload_reset": "None",
                    "state_jammed": "JAMMED",
                    "state_locked": "LOCKED",
                    "state_locking": "LOCKING",
                    "state_unlocked": "UNLOCKED",
                    "state_unlocking": "UNLOCKING",
                },
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "code_format": "(",
                    },
                    {"code_format": "invalid_regular_expression"},
                ),
            ),
            "Milk notifier Lock",
            id="lock",
        ),
        pytest.param(
            MOCK_NOTIFY_SUBENTRY_DATA_NO_NAME,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "retain": False,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
            ),
            "Milk notifier",
            id="notify_no_entity_name",
        ),
        pytest.param(
            MOCK_NOTIFY_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 1}},
            {"name": "Milkman alert"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "retain": False,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
            ),
            "Milk notifier Milkman alert",
            id="notify_with_entity_name",
        ),
        pytest.param(
            MOCK_NUMBER_SUBENTRY_DATA_CUSTOM_UNIT,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Speed"},
            {"unit_of_measurement": "bla"},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "min": 0,
                "max": 10,
                "step": 2,
                "mode": "box",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic#invalid",
                        "state_topic": "test-topic",
                    },
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic",
                        "min": "10",
                        "max": "1",
                    },
                    {"max": "max_below_min", "min": "max_below_min"},
                ),
            ),
            "Milk notifier Speed",
            id="number_custom_unit",
        ),
        pytest.param(
            MOCK_NUMBER_SUBENTRY_DATA_DEVICE_CLASS_UNIT,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Speed"},
            {"device_class": "carbon_monoxide", "unit_of_measurement": "ppm"},
            (
                (
                    {
                        "device_class": "carbon_monoxide",
                        "unit_of_measurement": "bla",
                    },
                    {"unit_of_measurement": "invalid_uom"},
                ),
            ),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "min": 0,
                "max": 10,
                "step": 2,
                "mode": "slider",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (),
            "Milk notifier Speed",
            id="number_device_class_unit",
        ),
        pytest.param(
            MOCK_NUMBER_SUBENTRY_DATA_NO_UNIT,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Speed"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "min": 0,
                "max": 10,
                "step": 2,
                "mode": "auto",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (),
            "Milk notifier Speed",
            id="number_no_unit",
        ),
        pytest.param(
            MOCK_NUMBER_SUBENTRY_DATA_NONE_UNIT,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Purifier"},
            {
                "device_class": "aqi",
                "unit_of_measurement": "None",
            },
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "min": 0,
                "max": 10,
                "step": 2,
                "mode": "auto",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (),
            "Milk notifier Purifier",
            id="number_None_unit",
        ),
        pytest.param(
            MOCK_NUMBER_SUBENTRY_DATA_AQI_UNIT_NONE,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Purifier"},
            {"device_class": "aqi", "unit_of_measurement": None},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "min": 0,
                "max": 10,
                "step": 2,
                "mode": "auto",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (),
            "Milk notifier Purifier",
            id="number_aqi_unit_none",
        ),
        pytest.param(
            MOCK_SELECT_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Mode"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "options": ["beer", "milk"],
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (),
            "Milk notifier Mode",
            id="select",
        ),
        pytest.param(
            MOCK_SENSOR_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Energy"},
            {"device_class": "enum", "options": ["low", "medium", "high"]},
            (
                (
                    {
                        "device_class": "energy",
                        "unit_of_measurement": "ppm",
                    },
                    {"unit_of_measurement": "invalid_uom"},
                ),
                # Trigger options to be shown on the form
                (
                    {"device_class": "enum"},
                    {"options": "options_with_enum_device_class"},
                ),
                # Test options are only allowed with device_class enum
                (
                    {
                        "device_class": "energy",
                        "options": ["less", "more"],
                    },
                    {
                        "device_class": "options_device_class_enum",
                        "unit_of_measurement": "uom_required_for_device_class",
                    },
                ),
                # Include options again to allow flow with valid data
                (
                    {"device_class": "enum"},
                    {"options": "options_with_enum_device_class"},
                ),
                (
                    {
                        "device_class": "enum",
                        "state_class": "measurement",
                        "options": ["less", "more"],
                    },
                    {"options": "options_not_allowed_with_state_class_or_uom"},
                ),
            ),
            {
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                OTHER_SETTINGS: {"expire_after": 30},
            },
            (
                (
                    {"state_topic": "test-topic#invalid"},
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Energy",
            id="sensor_options",
        ),
        pytest.param(
            MOCK_SENSOR_SUBENTRY_DATA_UOM_NONE,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Air quality"},
            {
                "state_class": "measurement",
                "device_class": "aqi",
                "unit_of_measurement": "None",
            },
            (),
            {
                "state_topic": "test-topic",
            },
            (),
            "Milk notifier Air quality",
            id="sensor_aqi",
        ),
        pytest.param(
            MOCK_SENSOR_SUBENTRY_DATA_AQI_UNIT_NONE,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Air quality"},
            {
                "state_class": "measurement",
                "device_class": "aqi",
                "unit_of_measurement": None,
            },
            (),
            {
                "state_topic": "test-topic",
            },
            (),
            "Milk notifier Air quality",
            id="sensor_aqi_unit_none",
        ),
        pytest.param(
            MOCK_SENSOR_SUBENTRY_DATA_STATE_CLASS,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Energy"},
            {
                "state_class": "measurement",
            },
            (
                (
                    {
                        "state_class": "measurement_angle",
                        "unit_of_measurement": "deg",
                    },
                    {"unit_of_measurement": "invalid_uom_for_state_class"},
                ),
            ),
            {
                "state_topic": "test-topic",
            },
            (),
            "Milk notifier Energy",
            id="sensor_total",
        ),
        pytest.param(
            MOCK_SIREN_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Siren"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "state_value_template": "{{ value_json.value }}",
                "optimistic": True,
                "available_tones": ["Happy hour", "Cooling alarm"],
                "support_duration": True,
                "support_volume_set": True,
                "siren_other_settings": {
                    "command_off_template": "{{ value }}",
                },
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Siren",
            id="siren",
        ),
        pytest.param(
            MOCK_SWITCH_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Outlet"},
            {"device_class": "outlet"},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "optimistic": True,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Outlet",
            id="switch",
        ),
        pytest.param(
            MOCK_TEXT_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "MOTD"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "retain": False,
                "text_other_settings": {
                    "min": 0,
                    "max": 10,
                    "mode": "password",
                    "pattern": "^[a-z_]*$",
                },
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "text_other_settings": {
                            "min": 20,
                            "max": 10,
                            "mode": "password",
                            "pattern": "^[a-z_]*$",
                        },
                    },
                    {"text_other_settings": "max_below_min"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "text_other_settings": {
                            "min": 0,
                            "max": 10,
                            "mode": "password",
                            "pattern": "(",
                        },
                    },
                    {"text_other_settings": "invalid_regular_expression"},
                ),
            ),
            "Milk notifier MOTD",
            id="text",
        ),
        pytest.param(
            MOCK_TIME_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Happy hour"},
            {},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "retain": False,
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Happy hour",
            id="time",
        ),
        pytest.param(
            MOCK_VALVE_SUBENTRY_DATA_STATE,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Ice cream"},
            {"reports_position": False},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "retain": True,
                "optimistic": True,
                "valve_payload_settings": {
                    "payload_stop": "STOP",
                },
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Ice cream",
            id="valve_state",
        ),
        pytest.param(
            MOCK_VALVE_SUBENTRY_DATA_POSITION,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 2}},
            {"name": "Ice cream"},
            {"device_class": "water", "reports_position": True},
            (),
            {
                "command_topic": "test-topic",
                "command_template": "{{ value }}",
                "state_topic": "test-topic",
                "value_template": "{{ value_json.value }}",
                "position_closed": 0,
                "position_open": 100,
                "retain": True,
                "optimistic": False,
                "valve_payload_settings": {
                    "payload_stop": "STOP",
                },
            },
            (
                (
                    {"command_topic": "test-topic#invalid"},
                    {"command_topic": "invalid_publish_topic"},
                ),
                (
                    {
                        "command_topic": "test-topic",
                        "state_topic": "test-topic#invalid",
                    },
                    {"state_topic": "invalid_subscribe_topic"},
                ),
            ),
            "Milk notifier Ice cream",
            id="valve_postion",
        ),
        pytest.param(
            MOCK_WATER_HEATER_SUBENTRY_DATA,
            {"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
            {"name": "Boyler"},
            {
                "temperature_unit": "C",
                "water_heater_feature_current_temperature": True,
                "water_heater_feature_power": True,
            },
            (),
            {
                "mode_command_topic": "mode-command-topic",
                "mode_command_template": "{{ value }}",
                "mode_state_topic": "mode-state-topic",
                "mode_state_template": "{{ value_json.mode }}",
                "modes": ["off", "gas", "electric"],
                # target temperature
                "target_temperature_settings": {
                    "temperature_command_topic": "temperature-command-topic",
                    "temperature_command_template": "{{ value }}",
                    "temperature_state_topic": "temperature-state-topic",
                    "temperature_state_template": "{{ value_json.temperature }}",
                    "min_temp": 43,
                    "max_temp": 60,
                    "precision": "0.1",
                    "initial": 43,
                },
                # power settings
                "water_heater_power_settings": {
                    "power_command_topic": "power-command-topic",
                    "power_command_template": "{{ value }}",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                },
                # current temperature
                "current_temperature_settings": {
                    "current_temperature_topic": "current-temperature-topic",
                    "current_temperature_template": "{{ value_json.temperature }}",
                },
            },
            (
                (
                    {
                        "modes": ["off", "gas"],
                        "target_temperature_settings": {
                            "temperature_command_topic": "test-topic#invalid"
                        },
                    },
                    {"target_temperature_settings": "invalid_publish_topic"},
                ),
                (
                    {
                        "modes": [],
                        "target_temperature_settings": {
                            "temperature_command_topic": "test-topic"
                        },
                    },
                    {"modes": "empty_list_not_allowed"},
                ),
                (
                    {
                        "modes": ["off", "gas"],
                        "target_temperature_settings": {
                            "temperature_command_topic": "test-topic",
                            "min_temp": 50.0,
                            "max_temp": 45.0,
                        },
                    },
                    {
                        "target_temperature_settings": "max_below_min_temperature",
                    },
                ),
            ),
            "Milk notifier Boyler",
            id="water_heater",
        ),
    ],
)
async def test_subentry_configflow(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_reload_after_entry_update: MagicMock,
    config_subentries_data: dict[str, Any],
    mock_device_user_input: dict[str, Any],
    mock_entity_user_input: dict[str, Any],
    mock_entity_details_user_input: dict[str, Any],
    mock_entity_details_failed_user_input: tuple[
        tuple[dict[str, Any], dict[str, str]],
    ],
    mock_mqtt_user_input: dict[str, Any],
    mock_failed_mqtt_user_input: tuple[tuple[dict[str, Any], dict[str, str]],],
    entity_name: str,
) -> None:
    """Test the subentry ConfigFlow."""
    device_name = mock_device_user_input["name"]
    component = next(iter(config_subentries_data["components"].values()))

    await mqtt_mock_entry()
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    result = await hass.config_entries.subentries.async_init(
        (config_entry.entry_id, "device"),
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"

    # Test the URL validation
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "name": device_name,
            "configuration_url": "http:/badurl.example.com",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"
    assert result["errors"]["configuration_url"] == "invalid_url"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=mock_device_user_input,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity"
    assert result["errors"] == {}
    assert "description_placeholders" in result
    for placeholder, translation in TRANSLATION_DESCRIPTION_PLACEHOLDERS.items():
        assert placeholder in result["description_placeholders"]
        assert result["description_placeholders"][placeholder] == translation

    # Process entity flow (initial step)

    # Test the entity picture URL validation
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "platform": component["platform"],
            "entity_picture": "invalid url",
        }
        | mock_entity_user_input,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity"

    # Try again with valid data
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "platform": component["platform"],
            "entity_picture": component["entity_picture"],
        }
        | mock_entity_user_input,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    assert (
        result["description_placeholders"]
        == {
            "mqtt_device": device_name,
            "platform": component["platform"],
            "entity": entity_name,
            "url": learn_more_url(component["platform"]),
        }
        | TRANSLATION_DESCRIPTION_PLACEHOLDERS
    )

    # Process entity details step
    assert result["step_id"] == "entity_platform_config"

    # First test validators if set of test
    for failed_user_input, failed_errors in mock_entity_details_failed_user_input:
        # Test an invalid entity details user input case
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input=failed_user_input,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == failed_errors

    # Now try again with valid data
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=mock_entity_details_user_input,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    assert (
        result["description_placeholders"]
        == {
            "mqtt_device": device_name,
            "platform": component["platform"],
            "entity": entity_name,
            "url": learn_more_url(component["platform"]),
        }
        | TRANSLATION_DESCRIPTION_PLACEHOLDERS
    )

    # Process mqtt platform config flow
    # Test an invalid mqtt user input case
    for failed_user_input, failed_errors in mock_failed_mqtt_user_input:
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input=failed_user_input,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == failed_errors

    # Try again with a valid configuration
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input=mock_mqtt_user_input
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == device_name

    subentry_component = next(
        iter(next(iter(config_entry.subentries.values())).data["components"].values())
    )
    assert subentry_component == next(
        iter(config_subentries_data["components"].values())
    )

    subentry_device_data = next(iter(config_entry.subentries.values())).data["device"]
    for option, value in mock_device_user_input.items():
        assert subentry_device_data[option] == value

    await hass.async_block_till_done()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Assert the entry is reloaded to set up the entity
    assert len(mock_reload_after_entry_update.mock_calls) == 1


@pytest.mark.parametrize(
    ("platform", "expected_context"),
    [
        pytest.param(
            "number",
            {"filter_device_class": "device_class"},
            id="number",
        ),
        pytest.param(
            "sensor",
            {
                "filter_device_class": "device_class",
                "filter_state_class": "state_class",
            },
            id="sensor",
        ),
    ],
)
@pytest.mark.usefixtures("mock_reload_after_entry_update")
async def test_subentry_configflow_unit_of_measurement_context(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    platform: str,
    expected_context: dict[str, str],
) -> None:
    """Test the unit of measurement field context refers to fields in the form."""
    await mqtt_mock_entry()
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    result = await hass.config_entries.subentries.async_init(
        (config_entry.entry_id, "device"),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={"name": "Milk notifier", "mqtt_settings": {"qos": 0}},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={"platform": platform, "name": "Milk"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity_platform_config"

    # Serialize the form the way it is sent to the frontend
    fields = {
        field["name"]: field
        for field in probatio.to_field_list(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
    }
    assert (
        fields["unit_of_measurement"]["selector"]["unit_of_measurement"]["context"]
        == expected_context
    )
    # The frontend reads the context values from sibling fields in the same form
    allowed_context_keys = selector.UnitOfMeasurementSelector().allowed_context_keys
    for context_key, field_name in expected_context.items():
        assert (
            next(iter(fields[field_name]["selector"]))
            in allowed_context_keys[context_key]
        )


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
    ids=["notify"],
)
async def test_subentry_reconfigure_remove_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the subentry ConfigFlow reconfigure removing an entity."""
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
    assert device is not None

    # assert we have an entity for all subentry components
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 2
    object_list = list(components)
    component_list = list(components.values())
    entity_name_0 = (
        f"{device.name} {component_list[0]['name']} ({component_list[0]['platform']})"
    )
    entity_name_1 = (
        f"{device.name} {component_list[1]['name']} ({component_list[1]['platform']})"
    )

    for key, component in components.items():
        unique_entity_id = f"{subentry_id}_{key}"
        entity_id = entity_registry.async_get_entity_id(
            domain=component["platform"],
            platform=DOMAIN,
            unique_id=unique_entity_id,
        )
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.config_subentry_id == subentry_id

    # assert menu options, we have the option to delete one entity
    # we have no option to save and finish yet
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "delete_entity",
        "device",
        "availability",
        "export",
    ]

    # assert we can delete an entity
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "delete_entity"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "delete_entity"
    assert result["data_schema"].schema["component"].config["options"] == [
        {"value": object_list[0], "label": entity_name_0},
        {"value": object_list[1], "label": entity_name_1},
    ]
    # remove notify_the_second_notifier
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "component": object_list[1],
        },
    )

    # assert menu options, we have only one item left, we cannot delete it
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "device",
        "availability",
        "save_changes",
    ]

    # finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # check if the second entity was removed from the subentry and entity registry
    unique_entity_id = f"{subentry_id}_{object_list[1]}"
    entity_id = entity_registry.async_get_entity_id(
        domain=components[object_list[1]]["platform"],
        platform=DOMAIN,
        unique_id=unique_entity_id,
    )
    assert entity_id is None
    new_components = deepcopy(dict(subentry.data))["components"]
    assert object_list[0] in new_components
    assert object_list[1] not in new_components


@pytest.mark.parametrize(
    ("mqtt_config_subentries_data", "user_input_mqtt"),
    [
        (
            (
                ConfigSubentryData(
                    data=MOCK_NOTIFY_SUBENTRY_DATA_MULTI,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            {"command_topic": "test-topic2-updated"},
        )
    ],
    ids=["notify"],
)
async def test_subentry_reconfigure_edit_entity_multi_entitites(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    mock_reload_after_entry_update: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    user_input_mqtt: dict[str, Any],
) -> None:
    """Test the subentry ConfigFlow reconfigure with multi entities."""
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
    assert device is not None

    # assert we have an entity for all subentry components
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 2
    object_list = list(components)
    component_list = list(components.values())
    entity_name_0 = (
        f"{device.name} {component_list[0]['name']} ({component_list[0]['platform']})"
    )
    entity_name_1 = (
        f"{device.name} {component_list[1]['name']} ({component_list[1]['platform']})"
    )

    for key in components:
        unique_entity_id = f"{subentry_id}_{key}"
        entity_id = entity_registry.async_get_entity_id(
            domain="notify", platform=DOMAIN, unique_id=unique_entity_id
        )
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.config_subentry_id == subentry_id

    # assert menu options, we have the option to delete one entity
    # we have no option to save and finish yet
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "delete_entity",
        "device",
        "availability",
        "export",
    ]

    # assert we can update an entity
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "update_entity"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "update_entity"
    assert result["data_schema"].schema["component"].config["options"] == [
        {"value": object_list[0], "label": entity_name_0},
        {"value": object_list[1], "label": entity_name_1},
    ]
    # select second entity
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "component": object_list[1],
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity"

    # submit the common entity data with changed entity_picture
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "entity_picture": "https://example.com",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity_platform_config"

    # submit the platform specific entity data with changed entity_category
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "entity_category": "config",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mqtt_platform_config"

    # submit the new platform specific entity data
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_mqtt,
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check we still have our components
    new_components = deepcopy(dict(subentry.data))["components"]

    # Check the second component was updated
    assert new_components[object_list[0]] == components[object_list[0]]
    for key, value in user_input_mqtt.items():
        assert new_components[object_list[1]][key] == value

    # Assert the entry is reloaded to set up the entity
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(mock_reload_after_entry_update.mock_calls) == 1


@pytest.mark.parametrize(
    (
        "mqtt_config_subentries_data",
        "user_input_platform_config_validation",
        "user_input_platform_config",
        "user_input_mqtt",
        "component_data",
        "removed_options",
    ),
    [
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_ALARM_CONTROL_PANEL_LOCAL_CODE_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {
                "alarm_control_panel_code_mode": "remote_code",
                "supported_features": ["arm_home", "arm_away", "arm_custom_bypass"],
            },
            {
                "command_topic": "test-topic1-updated",
                "command_template": "{{ value }}",
                "state_topic": "test-topic1-updated",
                "value_template": "{{ value }}",
                "retain": True,
            },
            {
                "command_topic": "test-topic1-updated",
                "command_template": "{{ value }}",
                "state_topic": "test-topic1-updated",
                "value_template": "{{ value }}",
                "retain": True,
                "code": "REMOTE_CODE",
            },
            {"entity_picture"},
            id="alarm_control_panel_local_code",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {
                "alarm_control_panel_code_mode": "local_code",
                "supported_features": ["arm_home", "arm_away", "arm_custom_bypass"],
            },
            {
                "command_topic": "test-topic1-updated",
                "command_template": "{{ value }}",
                "state_topic": "test-topic1-updated",
                "value_template": "{{ value }}",
                "code": "1234",
                "retain": True,
            },
            {
                "command_topic": "test-topic1-updated",
                "command_template": "{{ value }}",
                "state_topic": "test-topic1-updated",
                "value_template": "{{ value }}",
                "code": "1234",
                "retain": True,
            },
            {"entity_picture"},
            id="alarm_control_panel_remote_code",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_CLIMATE_HIGH_LOW_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {
                "climate_feature_action": False,
                "climate_feature_current_humidity": False,
                "climate_feature_current_temperature": False,
                "climate_feature_power": False,
                "climate_feature_preset_modes": False,
                "climate_feature_fan_modes": False,
                "climate_feature_swing_horizontal_modes": False,
                "climate_feature_swing_modes": False,
                "climate_feature_target_temperature": "high_low",
                "climate_feature_target_humidity": False,
            },
            {
                "mode_command_topic": "mode-command-topic",
                "mode_command_template": "{{ value }}",
                "mode_state_topic": "mode-state-topic",
                "mode_state_template": "{{ value_json.mode }}",
                "modes": ["off", "heat", "cool"],
                # high/low target temperature
                "target_temperature_settings": {
                    "temperature_low_command_topic": "temperature-low-command-topic",
                    "temperature_low_command_template": "{{ value }}",
                    "temperature_low_state_topic": "temperature-low-state-topic",
                    "temperature_low_state_template": (
                        "{{ value_json.temperature_low }}"
                    ),
                    "temperature_high_command_topic": "temperature-high-command-topic",
                    "temperature_high_command_template": "{{ value }}",
                    "temperature_high_state_topic": "temperature-high-state-topic",
                    "temperature_high_state_template": (
                        "{{ value_json.temperature_high }}"
                    ),
                    "min_temp": 8,
                    "max_temp": 28,
                    "precision": "0.1",
                    "temp_step": 1.0,
                    "initial": 19.0,
                },
            },
            {},
            {"entity_picture"},
            id="climate_high_low",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_CLIMATE_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {
                "climate_feature_action": False,
                "climate_feature_current_humidity": False,
                "climate_feature_current_temperature": False,
                "climate_feature_power": False,
                "climate_feature_preset_modes": False,
                "climate_feature_fan_modes": False,
                "climate_feature_swing_horizontal_modes": False,
                "climate_feature_swing_modes": False,
                "climate_feature_target_temperature": "high_low",
                "climate_feature_target_humidity": False,
            },
            {
                "mode_command_topic": "mode-command-topic",
                "mode_command_template": "{{ value }}",
                "mode_state_topic": "mode-state-topic",
                "mode_state_template": "{{ value_json.mode }}",
                "modes": ["off", "heat", "cool"],
                # high/low target temperature
                "target_temperature_settings": {
                    "temperature_low_command_topic": "temperature-low-command-topic",
                    "temperature_low_command_template": "{{ value }}",
                    "temperature_low_state_topic": "temperature-low-state-topic",
                    "temperature_low_state_template": (
                        "{{ value_json.temperature_low }}"
                    ),
                    "temperature_high_command_topic": "temperature-high-command-topic",
                    "temperature_high_command_template": "{{ value }}",
                    "temperature_high_state_topic": "temperature-high-state-topic",
                    "temperature_high_state_template": (
                        "{{ value_json.temperature_high }}"
                    ),
                    "min_temp": 8,
                    "max_temp": 28,
                    "precision": "0.1",
                    "temp_step": 1.0,
                    "initial": 19.0,
                },
            },
            {},
            {
                "current_humidity_topic",
                "action_topic",
                "swing_modes",
                "max_humidity",
                "fan_modes",
                "action_template",
                "current_temperature_template",
                "temperature_state_template",
                "entity_picture",
                "target_humidity_state_template",
                "fan_mode_state_topic",
                "swing_horizontal_mode_command_template",
                "power_command_template",
                "swing_horizontal_modes",
                "current_temperature_topic",
                "temperature_command_topic",
                "swing_mode_command_topic",
                "fan_mode_command_template",
                "swing_horizontal_mode_state_template",
                "preset_mode_command_template",
                "swing_mode_command_template",
                "temperature_state_topic",
                "preset_mode_value_template",
                "fan_mode_state_template",
                "swing_horizontal_mode_command_topic",
                "min_humidity",
                "temperature_command_template",
                "preset_modes",
                "swing_horizontal_mode_state_topic",
                "target_humidity_state_topic",
                "target_humidity_command_topic",
                "preset_mode_command_topic",
                "payload_on",
                "payload_off",
                "power_command_topic",
                "current_humidity_template",
                "preset_mode_state_topic",
                "fan_mode_command_topic",
                "swing_mode_state_template",
                "target_humidity_command_template",
                "swing_mode_state_topic",
            },
            id="climate_single",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_LIGHT_BASIC_KELVIN_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {},
            {
                "command_topic": "test-topic1-updated",
                "state_topic": "test-topic1-updated",
                "light_brightness_settings": {
                    "brightness_command_template": "{{ value_json.value }}"
                },
            },
            {
                "command_topic": "test-topic1-updated",
                "state_topic": "test-topic1-updated",
                "brightness_command_template": "{{ value_json.value }}",
            },
            {"optimistic", "state_value_template", "entity_picture"},
            id="light_basic",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_LIGHT_JSON_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {},
            {
                "command_topic": "test-topic1-updated",
                "supported_color_modes": ["hs", "white"],
            },
            {
                "command_topic": "test-topic1-updated",
                "supported_color_modes": ["hs", "white"],
            },
            {"entity_picture"},
            id="light_json_color_modes",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_NOTIFY_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (),
            {},
            {
                "command_topic": "test-topic1-updated",
                "command_template": "{{ value }}",
                "retain": True,
            },
            {
                "command_topic": "test-topic1-updated",
                "command_template": "{{ value }}",
                "retain": True,
            },
            {"entity_picture"},
            id="notify",
        ),
        pytest.param(
            (
                ConfigSubentryData(
                    data=MOCK_SENSOR_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            (
                (
                    {
                        "device_class": "battery",
                        "options": [],
                        "state_class": "measurement",
                        "unit_of_measurement": "invalid",
                    },
                    # Allow to accept options are being removed
                    {
                        "device_class": "options_device_class_enum",
                        "options": "options_not_allowed_with_state_class_or_uom",
                        "unit_of_measurement": "invalid_uom",
                    },
                ),
            ),
            {
                "device_class": "battery",
                "state_class": "measurement",
                "unit_of_measurement": "%",
                OTHER_SETTINGS: {"suggested_display_precision": 1},
            },
            {
                "state_topic": "test-topic1-updated",
                "value_template": "{{ value_json.value }}",
            },
            {
                "state_topic": "test-topic1-updated",
                "value_template": "{{ value_json.value }}",
            },
            {"options", "expire_after", "entity_picture"},
            id="sensor",
        ),
    ],
)
async def test_subentry_reconfigure_edit_entity_single_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    user_input_platform_config_validation: tuple[
        tuple[dict[str, Any], dict[str, str] | None], ...
    ]
    | None,
    user_input_platform_config: dict[str, Any],
    user_input_mqtt: dict[str, Any],
    component_data: dict[str, Any],
    removed_options: tuple[str, ...],
) -> None:
    """Test the subentry ConfigFlow reconfigure with single entity."""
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
    assert device is not None

    # assert we have an entity for the subentry component
    # Check we have "notify_milkman_alert" in our mock data
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 1

    component_id, component = next(iter(components.items()))

    unique_entity_id = f"{subentry_id}_{component_id}"
    entity_id = entity_registry.async_get_entity_id(
        domain=component["platform"], platform=DOMAIN, unique_id=unique_entity_id
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.config_subentry_id == subentry_id

    # assert menu options, we do not have the option to delete an entity
    # we have no option to save and finish yet
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "device",
        "availability",
        "export",
    ]

    # assert we can update the entity, there is no select step
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "update_entity"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity"

    # submit the new common entity data, reset entity_picture
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result["type"] is FlowResultType.FORM

    # entity platform config flow step
    assert result["step_id"] == "entity_platform_config"
    for entity_validation_config, errors in user_input_platform_config_validation:
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input=entity_validation_config,
        )
        assert result["step_id"] == "entity_platform_config"
        assert result.get("errors") == errors
        assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_platform_config,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mqtt_platform_config"

    # submit the new platform specific entity data,
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_mqtt,
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check we still have out components
    new_components = deepcopy(dict(subentry.data))["components"]
    assert len(new_components) == 1

    # Check our update was successful
    assert "entity_picture" not in new_components[component_id]

    # Check the second component was updated
    for key, value in component_data.items():
        assert new_components[component_id][key] == value

    assert set(component) - set(new_components[component_id]) == removed_options


@pytest.mark.parametrize(
    (
        "mqtt_config_subentries_data",
        "user_input_entity_details",
        "user_input_mqtt",
        "filtered_out_fields",
    ),
    [
        (
            (
                ConfigSubentryData(
                    data=MOCK_SENSOR_SUBENTRY_DATA_LAST_RESET_TEMPLATE,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            {
                "state_class": "measurement",
            },
            {
                "state_topic": "test-topic",
            },
            ("last_reset_value_template",),
        ),
    ],
    ids=["sensor_last_reset_template"],
)
async def test_subentry_reconfigure_edit_entity_reset_fields(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    user_input_entity_details: dict[str, Any],
    user_input_mqtt: dict[str, Any],
    filtered_out_fields: tuple[str, ...],
) -> None:
    """Test the subentry ConfigFlow reconfigure resets filtered out fields."""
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
    assert device is not None

    # assert we have an entity for the subentry component
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 1

    component_id, component = next(iter(components.items()))
    for field in filtered_out_fields:
        assert field in component

    unique_entity_id = f"{subentry_id}_{component_id}"
    entity_id = entity_registry.async_get_entity_id(
        domain=component["platform"], platform=DOMAIN, unique_id=unique_entity_id
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.config_subentry_id == subentry_id

    # assert menu options, we do not have the option to delete an entity
    # we have no option to save and finish yet
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "device",
        "availability",
        "export",
    ]

    # assert we can update the entity, there is no select step
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "update_entity"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity"

    # submit the new common entity data, reset entity_picture
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity_platform_config"

    # submit the new entity platform config
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_entity_details,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mqtt_platform_config"

    # submit the new platform specific mqtt data,
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_mqtt,
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check we still have out components
    new_components = deepcopy(dict(subentry.data))["components"]
    assert len(new_components) == 1

    # Check our update was successful
    assert "entity_picture" not in new_components[component_id]

    # Check the second component was updated
    for key, value in user_input_mqtt.items():
        assert new_components[component_id][key] == value

    # Check field are filtered out correctly
    for field in filtered_out_fields:
        assert field not in new_components[component_id]


@pytest.mark.parametrize(
    (
        "mqtt_config_subentries_data",
        "user_input_entity",
        "user_input_entity_platform_config",
        "user_input_mqtt",
    ),
    [
        (
            (
                ConfigSubentryData(
                    data=MOCK_NOTIFY_SUBENTRY_DATA,
                    subentry_type="device",
                    title="Mock subentry",
                ),
            ),
            {
                "platform": "notify",
                "name": "The second notifier",
                "entity_picture": "https://example.com",
            },
            {"entity_category": "diagnostic"},
            {
                "command_topic": "test-topic2",
            },
        )
    ],
    ids=["notify_notify"],
)
async def test_subentry_reconfigure_add_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    user_input_entity: dict[str, Any],
    user_input_entity_platform_config: dict[str, Any],
    user_input_mqtt: dict[str, Any],
) -> None:
    """Test the subentry ConfigFlow reconfigure and add an entity."""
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
    assert device is not None

    # assert we have an entity for the subentry component
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 1
    component_id_1, component1 = next(iter(components.items()))
    unique_entity_id = f"{subentry_id}_{component_id_1}"
    entity_id = entity_registry.async_get_entity_id(
        domain=component1["platform"], platform=DOMAIN, unique_id=unique_entity_id
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.config_subentry_id == subentry_id

    # assert menu options, we do not have the option to delete an entity
    # we have no option to save and finish yet
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "device",
        "availability",
        "export",
    ]

    # assert we can update the entity, there is no select step
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "entity"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity"

    # submit the new common entity data
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_entity,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "entity_platform_config"

    # submit the new entity platform config
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_entity_platform_config,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mqtt_platform_config"

    # submit the new platform specific entity data
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input=user_input_mqtt,
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # Finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check we still have out components
    new_components = deepcopy(dict(subentry.data))["components"]
    assert len(new_components) == 2

    component_id_2 = next(iter(set(new_components) - {component_id_1}))

    # Check our new entity was added correctly
    expected_component_config = user_input_entity | user_input_mqtt
    for key, value in expected_component_config.items():
        assert new_components[component_id_2][key] == value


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
async def test_subentry_reconfigure_update_device_properties(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the subentry ConfigFlow reconfigure and update device properties."""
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
    assert device is not None

    # assert we have an entity for all subentry components
    components = deepcopy(dict(subentry.data))["components"]
    assert len(components) == 2

    # Assert initial data
    device = deepcopy(dict(subentry.data))["device"]
    assert device["name"] == "Milk notifier"
    assert device["sw_version"] == "1.0"
    assert device["hw_version"] == "2.1 rev a"
    assert device["model"] == "Model XL"
    assert device["model_id"] == "mn002"

    # assert menu options, we have the option to delete one entity
    # we have no option to save and finish yet
    assert result["menu_options"] == [
        "entity",
        "update_entity",
        "delete_entity",
        "device",
        "availability",
        "export",
    ]

    # assert we can update the device properties
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "device"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"

    # Check suggested values
    base_schema_key_descriptions = {
        key: key.description for key, value in result["data_schema"].schema.items()
    }
    assert base_schema_key_descriptions == {
        "name": {"suggested_value": "Milk notifier"},
        "model": {"suggested_value": "Model XL"},
        "model_id": {"suggested_value": "mn002"},
        "manufacturer": {"suggested_value": "Milk Masters"},
        "configuration_url": {"suggested_value": "https://example.com"},
        OTHER_SETTINGS: None,
        "mqtt_settings": None,
    }

    other_settings_key_descriptions = {
        key: key.description
        for key, value in result["data_schema"]
        .schema[OTHER_SETTINGS]
        .schema.schema.items()
    }
    assert other_settings_key_descriptions == {
        "sw_version": {"suggested_value": "1.0"},
        "hw_version": {"suggested_value": "2.1 rev a"},
    }
    assert result["data_schema"].schema[OTHER_SETTINGS].options == {"collapsed": False}

    mqtt_settings_key_descriptions = {
        key: key.description
        for key, value in result["data_schema"]
        .schema["mqtt_settings"]
        .schema.schema.items()
    }
    assert mqtt_settings_key_descriptions == {
        "qos": {
            "suggested_value": 2,
        },
        "message_expiry_interval": {
            "suggested_value": {"days": 0, "hours": 0, "minutes": 1, "seconds": 30}
        },
    }
    assert result["data_schema"].schema["mqtt_settings"].options == {"collapsed": False}

    # Update the device details
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "name": "Beer notifier",
            OTHER_SETTINGS: {"sw_version": "1.1"},
            "model": "Beer bottle XL",
            "model_id": "bn003",
            "manufacturer": "Beer Masters",
            "configuration_url": "https://example.com",
            "mqtt_settings": {
                "qos": 1,
                "message_expiry_interval": {
                    "days": 0,
                    "hours": 0,
                    "minutes": 0,
                    "seconds": 30,
                },
            },
        },
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check our device and mqtt data was updated correctly
    device = deepcopy(dict(subentry.data))["device"]
    assert device["name"] == "Beer notifier"
    assert "hw_version" not in device
    assert device["model"] == "Beer bottle XL"
    assert device["model_id"] == "bn003"
    assert device["sw_version"] == "1.1"
    assert device["manufacturer"] == "Beer Masters"
    assert device["mqtt_settings"]["qos"] == 1
    assert device["mqtt_settings"]["message_expiry_interval"] == {
        "days": 0,
        "hours": 0,
        "minutes": 0,
        "seconds": 30,
    }
    assert "qos" not in device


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
async def test_subentry_reconfigure_availablity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test the subentry ConfigFlow reconfigure and update device properties."""
    await mqtt_mock_entry()
    config_entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    subentry_id: str
    subentry: ConfigSubentry
    subentry_id, subentry = next(iter(config_entry.subentries.items()))

    expected_availability = {
        "availability_topic": "test/availability",
        "availability_template": "{{ value_json.availability }}",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    assert subentry.data.get("availability") == expected_availability

    result = await config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"

    # assert we can set the availability config
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "availability"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "availability"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "availability_topic": "test/new_availability#invalid_topic",
            "payload_available": "1",
            "payload_not_available": "0",
        },
    )
    assert result["errors"] == {"availability_topic": "invalid_subscribe_topic"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "availability_topic": "test/new_availability",
            "payload_available": "1",
            "payload_not_available": "0",
        },
    )

    # finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check the availability was updated
    expected_availability = {
        "availability_topic": "test/new_availability",
        "payload_available": "1",
        "payload_not_available": "0",
    }
    assert subentry.data.get("availability") == expected_availability

    # Assert we can reset the availability config
    result = await config_entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "availability"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "availability"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            "payload_available": "1",
            "payload_not_available": "0",
        },
    )

    # Finish reconfigure flow
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"next_step_id": "save_changes"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    # Check the availability was updated
    assert subentry.data.get("availability") == {
        "payload_available": "1",
        "payload_not_available": "0",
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
    ("flow_step", "field_suggestions"),
    [
        ("export_yaml", {"yaml": "identifiers:\n      - {}\n"}),
        (
            "export_discovery",
            {
                "discovery_topic": "homeassistant/device/{}/config",
                "discovery_payload": '"identifiers": [\n      "{}"\n',
            },
        ),
    ],
)
async def test_subentry_reconfigure_export_settings(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    flow_step: str,
    field_suggestions: dict[str, str],
) -> None:
    """Test the subentry ConfigFlow reconfigure export feature."""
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

    # Open export menu
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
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

    # Assert the export is correct
    for field in result["data_schema"].schema:
        assert (
            field_suggestions[field].format(subentry_id)
            in field.description["suggested_value"]
        )

    # Back to summary menu
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "summary_menu"


async def test_subentry_configflow_section_feature(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test subentry sections are hidden with no configurable options."""
    await mqtt_mock_entry()
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    result = await hass.config_entries.subentries.async_init(
        (config_entry.entry_id, "device"),
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={"name": "Bla", "mqtt_settings": {"qos": 1}},
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={"platform": "fan"},
    )
    assert result["type"] is FlowResultType.FORM
    assert (
        result["description_placeholders"]
        == {
            "mqtt_device": "Bla",
            "platform": "fan",
            "entity": "Bla",
            "url": learn_more_url("fan"),
        }
        | TRANSLATION_DESCRIPTION_PLACEHOLDERS
    )

    # Process entity details step
    assert result["step_id"] == "entity_platform_config"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={"fan_feature_speed": True},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    assert result["step_id"] == "mqtt_platform_config"

    # Check mqtt platform config flow sections from data schema
    data_schema = result["data_schema"].schema
    assert "fan_speed_settings" in data_schema
    assert "fan_preset_mode_settings" not in data_schema


@pytest.mark.parametrize(
    "discovery_info",
    [
        [
            Discovery(
                addon="core_mosquitto",
                service="mqtt",
                uuid=uuid4(),
                config=ADD_ON_DISCOVERY_INFO.copy(),
            )
        ]
    ],
)
@pytest.mark.usefixtures(
    "mqtt_client_mock", "mock_reload_after_entry_update", "supervisor", "addon_running"
)
async def test_step_hassio_reauth_unix_socket_entry_without_broker(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    addon_info: AsyncMock,
) -> None:
    """Test reauth of a manual unix socket entry without a broker host."""
    addon_info["hostname"] = "core-mosquitto"
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOCKET: SOCKET_PATH,
            CONF_PORT: 1883,
            CONF_USERNAME: "mock-user",
            CONF_PASSWORD: "wrong-pass",
            CONF_USE_UNIX_SOCKET: True,
        },
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()

    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    assert config_entry.data[CONF_PASSWORD] == "wrong-pass"


@pytest.mark.parametrize(
    ("fallback_state", "probe_uses_socket"),
    [
        pytest.param({"fallback": True}, False, id="fallback_active"),
        pytest.param({}, True, id="socket_active"),
    ],
)
@pytest.mark.usefixtures("mqtt_client_mock", "mock_reload_after_entry_update")
async def test_reauth_probe_transport_during_socket_fallback(
    hass: HomeAssistant,
    mock_try_connection: MagicMock,
    fallback_state: dict[str, Any],
    probe_uses_socket: bool,
) -> None:
    """Test reauth validates the credentials on the active transport."""
    mock_try_connection.return_value = True
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            mqtt.CONF_BROKER: "core-mosquitto",
            CONF_PORT: 1883,
            CONF_SOCKET: SOCKET_PATH,
            CONF_USERNAME: "mock-user",
            CONF_PASSWORD: "old-pass",
            CONF_USE_UNIX_SOCKET: True,
        },
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    hass.data[DATA_MQTT].socket_fallback = fallback_state

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: "mock-user", CONF_PASSWORD: "new-pass"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    probed_config = mock_try_connection.call_args.args[0]
    assert probed_config[CONF_USE_UNIX_SOCKET] is probe_uses_socket
    assert config_entry.data[CONF_USE_UNIX_SOCKET] is True
    assert config_entry.data[CONF_PASSWORD] == "new-pass"


async def test_reconfigure_unix_socket_errors(
    hass: HomeAssistant, mock_try_connection: MagicMock
) -> None:
    """Test the socket step of the reconfigure flow recovers from errors."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            mqtt.CONF_BROKER: "test-broker",
            CONF_PORT: 1883,
            CONF_USERNAME: "user",
            CONF_PASSWORD: "secret",
        },
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    user_input = {
        CONF_SOCKET: SOCKET_USER_INPUT_PATH,
        CONF_USERNAME: "user",
        CONF_PASSWORD: PWD_NOT_CHANGED,
        OTHER_SETTINGS: {},
    }

    result = await async_start_reconfigure_broker_flow(hass, config_entry, "socket")
    with patch("pathlib.Path.is_socket", return_value=False):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unix_socket_not_found"}

    mock_try_connection.return_value = False
    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_try_connection.return_value = True
    with patch("pathlib.Path.is_socket", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Wait for the scheduled reload while the connection is still mocked
    await hass.async_block_till_done()
    assert config_entry.data[CONF_USE_UNIX_SOCKET] is True
