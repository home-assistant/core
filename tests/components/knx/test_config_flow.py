"""Test the KNX config flow."""

import asyncio
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from knx_telegram_store.connection import ConnectionCheckResult, ConnectionErrorKind
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_fixture_path
from xknx.exceptions import XKNXException
from xknx.exceptions.exception import CommunicationError, InvalidSecureConfiguration
from xknx.io import DEFAULT_MCAST_GRP, DEFAULT_MCAST_PORT
from xknx.io.gateway_scanner import GatewayDescriptor
from xknx.knxip.dib import TunnelingSlotStatus
from xknx.secure.keyring import Keyring, sync_load_keyring
from xknx.telegram import IndividualAddress

from homeassistant import config_entries
from homeassistant.components.knx.config_flow import (
    CONF_KEYRING_FILE,
    CONF_KNX_GATEWAY,
    CONF_KNX_SECURE_KEY_SOURCE,
    CONF_KNX_TELEGRAM_STORE_SECTION,
    CONF_KNX_TUNNELING_TYPE,
    DEFAULT_ENTRY_DATA,
    DEFAULT_ENTRY_OPTIONS,
    KEY_SOURCE_KNXKEYS_EXISTING,
    KEY_SOURCE_KNXKEYS_UPLOAD,
    KEY_SOURCE_MANUAL,
    OPTION_MANUAL_TUNNEL,
    _build_dsn,
    _parse_dsn,
)
from homeassistant.components.knx.const import (
    CONF_KNX_AUTOMATIC,
    CONF_KNX_CONNECTION_TYPE,
    CONF_KNX_INDIVIDUAL_ADDRESS,
    CONF_KNX_KNXKEY_FILENAME,
    CONF_KNX_KNXKEY_PASSWORD,
    CONF_KNX_LOCAL_IP,
    CONF_KNX_MCAST_GRP,
    CONF_KNX_MCAST_PORT,
    CONF_KNX_RATE_LIMIT,
    CONF_KNX_ROUTE_BACK,
    CONF_KNX_ROUTING,
    CONF_KNX_ROUTING_BACKBONE_KEY,
    CONF_KNX_ROUTING_SECURE,
    CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE,
    CONF_KNX_SECURE_DEVICE_AUTHENTICATION,
    CONF_KNX_SECURE_USER_ID,
    CONF_KNX_SECURE_USER_PASSWORD,
    CONF_KNX_STATE_UPDATER,
    CONF_KNX_TELEGRAM_DB_BACKEND,
    CONF_KNX_TELEGRAM_DB_LOAD_HOURS,
    CONF_KNX_TELEGRAM_DB_POSTGRES_DSN,
    CONF_KNX_TELEGRAM_DB_RETENTION_DAYS,
    CONF_KNX_TUNNEL_ENDPOINT_IA,
    CONF_KNX_TUNNELING,
    CONF_KNX_TUNNELING_TCP,
    CONF_KNX_TUNNELING_TCP_SECURE,
    DOMAIN,
    KNX_TELEGRAM_BACKEND_POSTGRES,
    KNX_TELEGRAM_BACKEND_SQLITE,
    KNX_TELEGRAM_DB_RETENTION_DEFAULT,
    KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
    REPAIR_ISSUE_DATA_SECURE_GROUP_KEY,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

FIXTURE_KNXKEYS_PASSWORD = "test"
FIXTURE_KEYRING = sync_load_keyring(
    get_fixture_path("fixture.knxkeys", DOMAIN), FIXTURE_KNXKEYS_PASSWORD
)
FIXTURE_UPLOAD_UUID = "0123456789abcdef0123456789abcdef"
GATEWAY_INDIVIDUAL_ADDRESS = IndividualAddress("1.0.0")


async def _mock_validate_ip_for_invalid_local(ip_address: str) -> str:
    if ip_address in {"no_local_ip", "asdf"}:
        raise XKNXException
    return ip_address


def _assert_mock_entry_data(
    mock_entry: MockConfigEntry,
    expected_data: dict,
    expected_options: Mapping | None = None,
) -> None:
    """Assert the config entry stores connection data and options separately."""
    if expected_options is None:
        expected_options = DEFAULT_ENTRY_OPTIONS
    assert dict(mock_entry.data) == expected_data
    assert dict(mock_entry.options) == expected_options


@pytest.fixture(name="knx_setup")
async def fixture_knx_setup(hass: HomeAssistant):
    """Mock KNX entry setup."""
    with (
        patch("homeassistant.components.knx.async_setup", return_value=True),
        patch(
            "homeassistant.components.knx.async_setup_entry", return_value=None
        ) as mock_async_setup_entry,
    ):
        yield mock_async_setup_entry


@contextmanager
def patch_file_upload(
    return_value: Keyring | Mock = FIXTURE_KEYRING,
    side_effect: Exception | None = None,
    stored: bool = True,
) -> Generator[Keyring | Mock]:
    """Patch file upload. Yields the Keyring instance (return_value).

    `stored` is whether the uploaded file is expected to replace the stored one.
    """
    with (
        patch(
            "homeassistant.components.knx.storage.keyring.process_uploaded_file"
        ) as file_upload_mock,
        patch(
            "homeassistant.components.knx.storage.keyring.sync_load_keyring",
            return_value=return_value,
            side_effect=side_effect,
        ),
        patch(
            "pathlib.Path.mkdir",
        ) as mkdir_mock,
        patch(
            "shutil.move",
        ) as shutil_move_mock,
    ):
        file_upload_mock.return_value.__enter__.return_value = Mock()
        yield return_value
        if side_effect or not stored:
            mkdir_mock.assert_not_called()
            shutil_move_mock.assert_not_called()
        else:
            mkdir_mock.assert_called_once()
            shutil_move_mock.assert_called_once()


def _suggested_values(result: config_entries.ConfigFlowResult) -> dict[str, Any]:
    """Return the suggested values of a form."""
    data_schema = result["data_schema"]
    assert data_schema is not None
    return {
        key.schema: key.description["suggested_value"]
        for key in data_schema.schema
        if key.description and "suggested_value" in key.description
    }


@contextmanager
def patch_stored_keyring(
    return_value: Keyring = FIXTURE_KEYRING, side_effect: Exception | None = None
) -> Generator[Keyring]:
    """Patch loading the keyring file stored by a previous import."""
    with patch(
        "homeassistant.components.knx.storage.keyring.sync_load_keyring",
        return_value=return_value,
        side_effect=side_effect,
    ):
        yield return_value


def _key_source_options(result: config_entries.ConfigFlowResult) -> list[str]:
    """Return the offered IP Secure key sources of a form."""
    data_schema = result["data_schema"]
    assert data_schema is not None
    key_source_selector = next(
        value
        for key, value in data_schema.schema.items()
        if key == CONF_KNX_SECURE_KEY_SOURCE
    )
    return list(key_source_selector.config["options"])


def _key_source_default(result: config_entries.ConfigFlowResult) -> str:
    """Return the preselected IP Secure key source of a form."""
    data_schema = result["data_schema"]
    assert data_schema is not None
    key_source = next(
        key for key in data_schema.schema if key == CONF_KNX_SECURE_KEY_SOURCE
    )
    return key_source.default()


def _tunnel_endpoint_options(
    result: config_entries.ConfigFlowResult,
) -> list[str] | None:
    """Return the offered tunnel endpoint addresses of a form, None if not offered."""
    if (data_schema := result.get("data_schema")) is None:
        return None
    endpoint_selector = next(
        (
            value
            for key, value in data_schema.schema.items()
            if key == CONF_KNX_TUNNEL_ENDPOINT_IA
        ),
        None,
    )
    if endpoint_selector is None:
        return None
    return [option["value"] for option in endpoint_selector.config["options"]]


FIXTURE_TUNNEL_ENDPOINT_OPTIONS = [
    CONF_KNX_AUTOMATIC,
    *(str(interface.individual_address) for interface in FIXTURE_KEYRING.interfaces),
]


@contextmanager
def _patch_check_config_success() -> Generator[None]:
    """Patch a successful PostgreSQL connection check."""
    with patch(
        "knx_telegram_store.backends.postgres.PostgresStore.check_config",
        return_value=ConnectionCheckResult.success(),
    ):
        yield


def _gateway_descriptor(
    ip: str,
    port: int,
    supports_tunnelling_tcp: bool = False,
    requires_secure: bool = False,
    slots: bool = True,
    individual_address: IndividualAddress = GATEWAY_INDIVIDUAL_ADDRESS,
) -> GatewayDescriptor:
    """Get mock gw descriptor."""
    descriptor = GatewayDescriptor(
        name="Test",
        individual_address=individual_address,
        ip_addr=ip,
        port=port,
        local_interface="eth0",
        local_ip="127.0.0.1",
        supports_routing=True,
        supports_tunnelling=True,
        supports_tunnelling_tcp=supports_tunnelling_tcp,
    )
    descriptor.tunnelling_requires_secure = requires_secure
    descriptor.routing_requires_secure = requires_secure
    if supports_tunnelling_tcp and slots:
        descriptor.tunnelling_slots = {
            IndividualAddress("1.0.240"): TunnelingSlotStatus(True, True, True),
            IndividualAddress("1.0.241"): TunnelingSlotStatus(True, True, False),
            IndividualAddress("1.0.242"): TunnelingSlotStatus(True, True, True),
        }
    return descriptor


class GatewayScannerMock:
    """Mock GatewayScanner."""

    def __init__(self, gateways=None) -> None:
        """Initialize GatewayScannerMock."""
        # Key is a HPAI instance in xknx, but not used in HA anyway.
        self.found_gateways = (
            {f"{gateway.ip_addr}:{gateway.port}": gateway for gateway in gateways}
            if gateways
            else {}
        )

    async def async_scan(self):
        """Mock async generator."""
        for gateway in self.found_gateways:
            yield gateway


async def test_user_single_instance(hass: HomeAssistant) -> None:
    """Test we only allow a single config flow."""
    MockConfigEntry(domain=DOMAIN).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_routing_setup(
    gateway_scanner_mock, hass: HomeAssistant, knx_setup
) -> None:
    """Test routing setup."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "routing"
    assert result["errors"] == {"base": "no_router_discovered"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
            CONF_KNX_MCAST_PORT: 3675,
            CONF_KNX_INDIVIDUAL_ADDRESS: "1.1.110",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
        CONF_KNX_MCAST_PORT: 3675,
        CONF_KNX_LOCAL_IP: None,
        CONF_KNX_INDIVIDUAL_ADDRESS: "1.1.110",
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_routing_setup_with_local_ip(
    gateway_scanner_mock, hass: HomeAssistant, knx_setup
) -> None:
    """Test routing setup where user specifies a local IP."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "routing"
    assert result["errors"] == {"base": "no_router_discovered"}

    # invalid user input
    with patch(
        "homeassistant.components.knx.config_flow.xknx_validate_ip",
        new=AsyncMock(side_effect=_mock_validate_ip_for_invalid_local),
    ):
        result_invalid_input = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_MCAST_GRP: "10.1.2.3",  # no valid multicast group
                CONF_KNX_MCAST_PORT: 3675,
                CONF_KNX_INDIVIDUAL_ADDRESS: "not_a_valid_address",
                CONF_KNX_LOCAL_IP: "no_local_ip",
            },
        )
    assert result_invalid_input["type"] is FlowResultType.FORM
    assert result_invalid_input["step_id"] == "routing"
    assert result_invalid_input["errors"] == {
        CONF_KNX_MCAST_GRP: "invalid_ip_address",
        CONF_KNX_INDIVIDUAL_ADDRESS: "invalid_individual_address",
        CONF_KNX_LOCAL_IP: "invalid_ip_address",
        "base": "no_router_discovered",
    }

    # valid user input
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
            CONF_KNX_MCAST_PORT: 3675,
            CONF_KNX_INDIVIDUAL_ADDRESS: "1.1.110",
            CONF_KNX_LOCAL_IP: "192.168.1.112",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
        CONF_KNX_MCAST_PORT: 3675,
        CONF_KNX_LOCAL_IP: "192.168.1.112",
        CONF_KNX_INDIVIDUAL_ADDRESS: "1.1.110",
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_routing_secure_manual_setup(
    gateway_scanner_mock, hass: HomeAssistant, knx_setup
) -> None:
    """Test routing secure setup with manual key config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "routing"
    assert result["errors"] == {"base": "no_router_discovered"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
            CONF_KNX_MCAST_PORT: 3671,
            CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.123",
            CONF_KNX_ROUTING_SECURE: True,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_routing"
    assert not result["errors"]
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]

    result_invalid_key1 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            # invalid hex string
            CONF_KNX_ROUTING_BACKBONE_KEY: "xxaacc44bbaacc44bbaacc44bbaaccyy",
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
        },
    )
    assert result_invalid_key1["type"] is FlowResultType.FORM
    assert result_invalid_key1["step_id"] == "secure_routing"
    assert result_invalid_key1["errors"] == {"backbone_key": "invalid_backbone_key"}

    result_invalid_key2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44",  # invalid length
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
        },
    )
    assert result_invalid_key2["type"] is FlowResultType.FORM
    assert result_invalid_key2["step_id"] == "secure_routing"
    assert result_invalid_key2["errors"] == {"backbone_key": "invalid_backbone_key"}

    secure_routing_manual = await hass.config_entries.flow.async_configure(
        result_invalid_key2["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44bbaacc44bbaacc44",
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
        },
    )
    assert secure_routing_manual["type"] is FlowResultType.CREATE_ENTRY
    assert secure_routing_manual["title"] == "KNX"
    assert secure_routing_manual["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
        CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44bbaacc44bbaacc44",
        CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.123",
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
    }
    assert secure_routing_manual["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_routing_secure_keyfile(
    gateway_scanner_mock, hass: HomeAssistant, knx_setup
) -> None:
    """Test routing secure setup with keyfile."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "routing"
    assert result["errors"] == {"base": "no_router_discovered"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
            CONF_KNX_MCAST_PORT: 3671,
            CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.123",
            CONF_KNX_ROUTING_SECURE: True,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_routing"
    assert not result["errors"]

    with patch_file_upload():
        routing_secure_knxkeys = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    assert routing_secure_knxkeys["type"] is FlowResultType.CREATE_ENTRY
    assert routing_secure_knxkeys["title"] == "KNX"
    assert routing_secure_knxkeys["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
        CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
        CONF_KNX_KNXKEY_PASSWORD: "password",
        CONF_KNX_ROUTING_BACKBONE_KEY: None,
        CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.123",
    }
    assert routing_secure_knxkeys["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    ("user_input", "config_entry_data", "description_route_back"),
    [
        (
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_ROUTE_BACK: False,
            },
            {
                **DEFAULT_ENTRY_DATA,
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
                CONF_KNX_ROUTE_BACK: False,
                CONF_KNX_LOCAL_IP: None,
                CONF_KNX_TUNNEL_ENDPOINT_IA: None,
                CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
                CONF_KNX_SECURE_USER_ID: None,
                CONF_KNX_SECURE_USER_PASSWORD: None,
            },
            False,
        ),
        (
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                # hidden for TCP - values are discarded
                CONF_KNX_ROUTE_BACK: True,
                CONF_KNX_LOCAL_IP: "192.168.1.112",
            },
            {
                **DEFAULT_ENTRY_DATA,
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
                CONF_KNX_ROUTE_BACK: False,
                CONF_KNX_LOCAL_IP: None,
                CONF_KNX_TUNNEL_ENDPOINT_IA: None,
                CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
                CONF_KNX_SECURE_USER_ID: None,
                CONF_KNX_SECURE_USER_PASSWORD: None,
            },
            True,
        ),
        (
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_ROUTE_BACK: True,
            },
            {
                **DEFAULT_ENTRY_DATA,
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
                CONF_KNX_ROUTE_BACK: True,
                CONF_KNX_LOCAL_IP: None,
                CONF_KNX_TUNNEL_ENDPOINT_IA: None,
                CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
                CONF_KNX_SECURE_USER_ID: None,
                CONF_KNX_SECURE_USER_PASSWORD: None,
            },
            True,
        ),
    ],
)
@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_tunneling_setup_manual(
    gateway_scanner_mock: MagicMock,
    hass: HomeAssistant,
    knx_setup,
    user_input: dict[str, Any],
    config_entry_data: dict[str, Any],
    description_route_back: bool,
) -> None:
    """Test tunneling if no gateway was found found (or `manual` option was chosen)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_tunnel"
    assert result["errors"] == {"base": "no_tunnel_discovered"}

    with patch(
        "homeassistant.components.knx.config_flow.request_description",
        return_value=_gateway_descriptor(
            user_input[CONF_HOST],
            user_input[CONF_PORT],
            supports_tunnelling_tcp=(
                user_input[CONF_KNX_TUNNELING_TYPE] == CONF_KNX_TUNNELING_TCP
            ),
        ),
    ) as request_description_mock:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input,
        )
    # the description is requested over UDP - TCP always uses route back
    request_description_mock.assert_awaited_once_with(
        gateway_ip="192.168.0.1",
        gateway_port=3675,
        local_ip=None,
        route_back=description_route_back,
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"] == config_entry_data
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_tunneling_setup_manual_request_description_error(
    gateway_scanner_mock: MagicMock,
    hass: HomeAssistant,
    knx_setup,
) -> None:
    """Test tunneling if no gateway was found found (or `manual` option was chosen)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert result["step_id"] == "manual_tunnel"
    assert result["errors"] == {"base": "no_tunnel_discovered"}

    # TCP configured but not supported by gateway
    with patch(
        "homeassistant.components.knx.config_flow.request_description",
        return_value=_gateway_descriptor(
            "192.168.0.1",
            3671,
            supports_tunnelling_tcp=False,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3671,
            },
        )
        assert result["step_id"] == "manual_tunnel"
        assert result["errors"] == {
            "base": "no_tunnel_discovered",
            "tunneling_type": "unsupported_tunnel_type",
        }
    # TCP configured but Secure required by gateway
    with patch(
        "homeassistant.components.knx.config_flow.request_description",
        return_value=_gateway_descriptor(
            "192.168.0.1",
            3671,
            supports_tunnelling_tcp=True,
            requires_secure=True,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3671,
            },
        )
        assert result["step_id"] == "manual_tunnel"
        assert result["errors"] == {
            "base": "no_tunnel_discovered",
            "tunneling_type": "unsupported_tunnel_type",
        }
    # Secure configured but not enabled on gateway
    with patch(
        "homeassistant.components.knx.config_flow.request_description",
        return_value=_gateway_descriptor(
            "192.168.0.1",
            3671,
            supports_tunnelling_tcp=True,
            requires_secure=False,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3671,
            },
        )
        assert result["step_id"] == "manual_tunnel"
        assert result["errors"] == {
            "base": "no_tunnel_discovered",
            "tunneling_type": "unsupported_tunnel_type",
        }
    # No connection to gateway
    with patch(
        "homeassistant.components.knx.config_flow.request_description",
        side_effect=CommunicationError(""),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3671,
            },
        )
        assert result["step_id"] == "manual_tunnel"
        assert result["errors"] == {"base": "cannot_connect"}
    # OK configuration
    with patch(
        "homeassistant.components.knx.config_flow.request_description",
        return_value=_gateway_descriptor(
            "192.168.0.1",
            3671,
            supports_tunnelling_tcp=True,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3671,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3671,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
@patch(
    "homeassistant.components.knx.config_flow.request_description",
    return_value=_gateway_descriptor("192.168.0.2", 3675),
)
async def test_tunneling_setup_for_local_ip(
    request_description_mock: MagicMock,
    gateway_scanner_mock: MagicMock,
    hass: HomeAssistant,
    knx_setup,
) -> None:
    """Test tunneling if only one gateway is found."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual_tunnel"
    assert result["errors"] == {"base": "no_tunnel_discovered"}

    # invalid host ip address
    result_invalid_host = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING,
            CONF_HOST: DEFAULT_MCAST_GRP,  # multicast addresses are invalid
            CONF_PORT: 3675,
            CONF_KNX_LOCAL_IP: "192.168.1.112",
        },
    )
    assert result_invalid_host["type"] is FlowResultType.FORM
    assert result_invalid_host["step_id"] == "manual_tunnel"
    assert result_invalid_host["errors"] == {
        CONF_HOST: "invalid_ip_address",
        "base": "no_tunnel_discovered",
    }
    # invalid local ip address
    with patch(
        "homeassistant.components.knx.config_flow.xknx_validate_ip",
        new=AsyncMock(side_effect=_mock_validate_ip_for_invalid_local),
    ):
        result_invalid_local = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.2",
                CONF_PORT: 3675,
                CONF_KNX_LOCAL_IP: "asdf",
            },
        )
    assert result_invalid_local["type"] is FlowResultType.FORM
    assert result_invalid_local["step_id"] == "manual_tunnel"
    assert result_invalid_local["errors"] == {
        CONF_KNX_LOCAL_IP: "invalid_ip_address",
        "base": "no_tunnel_discovered",
    }

    # valid user input
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING,
            CONF_HOST: "192.168.0.2",
            CONF_PORT: 3675,
            CONF_KNX_LOCAL_IP: "192.168.1.112",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        CONF_HOST: "192.168.0.2",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_LOCAL_IP: "192.168.1.112",
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


async def test_tunneling_setup_for_multiple_found_gateways(
    hass: HomeAssistant, knx_setup
) -> None:
    """Test tunneling if multiple gateways are found."""
    gateway_udp = _gateway_descriptor("192.168.0.1", 3675)
    gateway_tcp = _gateway_descriptor("192.168.1.100", 3675, True)
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock(
            [gateway_udp, gateway_tcp]
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    tunnel_flow = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert tunnel_flow["type"] is FlowResultType.FORM
    assert tunnel_flow["step_id"] == "tunnel"
    assert not tunnel_flow["errors"]
    gateway_selector = tunnel_flow["data_schema"].schema[CONF_KNX_GATEWAY]
    assert gateway_selector.config["translation_key"] == "tunnel_gateway"

    result = await hass.config_entries.flow.async_configure(
        tunnel_flow["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway_udp)},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


async def test_tunneling_setup_tcp_endpoint_select_skip(
    hass: HomeAssistant, knx_setup
) -> None:
    """Test tunneling TCP endpoint selection skipped if no slot info found."""
    gateway_udp = _gateway_descriptor("192.168.0.1", 3675)
    gateway_tcp_no_slots = _gateway_descriptor("192.168.1.100", 3675, True, slots=False)
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock(
            [gateway_udp, gateway_tcp_no_slots]
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    tunnel_flow = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert tunnel_flow["type"] is FlowResultType.FORM
    assert tunnel_flow["step_id"] == "tunnel"
    assert not tunnel_flow["errors"]

    result = await hass.config_entries.flow.async_configure(
        tunnel_flow["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway_tcp_no_slots)},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
        CONF_HOST: "192.168.1.100",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


async def test_tunneling_setup_tcp_endpoint_select(
    hass: HomeAssistant, knx_setup
) -> None:
    """Test tunneling TCP endpoint selection."""
    gateway_tcp = _gateway_descriptor("192.168.1.100", 3675, True)
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway_tcp])
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    tunnel_flow = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert tunnel_flow["type"] is FlowResultType.FORM
    assert tunnel_flow["step_id"] == "tunnel"
    assert not tunnel_flow["errors"]

    endpoint_flow = await hass.config_entries.flow.async_configure(
        tunnel_flow["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway_tcp)},
    )

    assert endpoint_flow["type"] is FlowResultType.FORM
    assert endpoint_flow["step_id"] == "tcp_tunnel_endpoint"
    assert not endpoint_flow["errors"]
    endpoint_selector = endpoint_flow["data_schema"].schema[CONF_KNX_TUNNEL_ENDPOINT_IA]
    assert endpoint_selector.config["translation_key"] == "tunnel_endpoint"

    result = await hass.config_entries.flow.async_configure(
        endpoint_flow["flow_id"],
        {CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.242"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
        CONF_HOST: "192.168.1.100",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.242",
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
    }
    assert result["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    "gateway",
    [
        _gateway_descriptor("192.168.0.1", 3675),
        _gateway_descriptor("192.168.0.1", 3675, supports_tunnelling_tcp=True),
        _gateway_descriptor(
            "192.168.0.1", 3675, supports_tunnelling_tcp=True, requires_secure=True
        ),
    ],
)
async def test_manual_tunnel_step_with_found_gateway(
    hass: HomeAssistant, gateway
) -> None:
    """Test manual tunnel if gateway was found and tunneling is selected."""
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    tunnel_flow = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert tunnel_flow["type"] is FlowResultType.FORM
    assert tunnel_flow["step_id"] == "tunnel"
    assert not tunnel_flow["errors"]

    manual_tunnel_flow = await hass.config_entries.flow.async_configure(
        tunnel_flow["flow_id"],
        {
            CONF_KNX_GATEWAY: OPTION_MANUAL_TUNNEL,
        },
    )
    assert manual_tunnel_flow["type"] is FlowResultType.FORM
    assert manual_tunnel_flow["step_id"] == "manual_tunnel"
    assert not manual_tunnel_flow["errors"]


async def test_form_with_automatic_connection_handling(
    hass: HomeAssistant, knx_setup
) -> None:
    """Test we get the form."""
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock(
            [_gateway_descriptor("192.168.0.1", 3675)]
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_AUTOMATIC,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    # don't use the DEFAULT_ENTRY_* constants here to check for correct usage of defaults
    assert result["data"] == {
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_AUTOMATIC,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_LOCAL_IP: None,
        CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
        CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
    }
    assert result["options"] == {
        CONF_KNX_RATE_LIMIT: 0,
        CONF_KNX_STATE_UPDATER: True,
        CONF_KNX_TELEGRAM_DB_RETENTION_DAYS: KNX_TELEGRAM_DB_RETENTION_DEFAULT,
        CONF_KNX_TELEGRAM_DB_LOAD_HOURS: KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
        CONF_KNX_TELEGRAM_DB_BACKEND: KNX_TELEGRAM_BACKEND_SQLITE,
    }
    knx_setup.assert_called_once()


async def _get_secure_tunnel_step(
    hass: HomeAssistant,
) -> config_entries.ConfigFlowResult:
    """Return flow in secure_tunnel step."""
    gateway = _gateway_descriptor(
        "192.168.0.1",
        3675,
        supports_tunnelling_tcp=True,
        requires_secure=True,
    )
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tunnel"
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway)},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"
    assert not result["errors"]
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]
    return result


@patch(
    "homeassistant.components.knx.config_flow.request_description",
    return_value=_gateway_descriptor(
        "192.168.0.1",
        3675,
        supports_tunnelling_tcp=True,
        requires_secure=True,
    ),
)
async def test_get_secure_tunnel_step_manual_tunnelling(
    request_description_mock: MagicMock,
    hass: HomeAssistant,
) -> None:
    """Test flow reaches secure_tunnel step from manual config."""
    gateway = _gateway_descriptor(
        "192.168.0.1",
        3675,
        supports_tunnelling_tcp=True,
        requires_secure=True,
    )
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "tunnel"
    assert not result["errors"]

    manual_tunnel_flow = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_GATEWAY: OPTION_MANUAL_TUNNEL,
        },
    )

    result = await hass.config_entries.flow.async_configure(
        manual_tunnel_flow["flow_id"],
        {
            CONF_KNX_TUNNELING_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
            CONF_HOST: "192.168.0.1",
            CONF_PORT: 3675,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"


async def test_configure_secure_tunnel_manual(hass: HomeAssistant, knx_setup) -> None:
    """Test configure tunneling secure keys manually."""
    result = await _get_secure_tunnel_step(hass)

    secure_tunnel_manual = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            CONF_KNX_SECURE_USER_ID: 2,
            CONF_KNX_SECURE_USER_PASSWORD: "password",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
        },
    )
    assert secure_tunnel_manual["type"] is FlowResultType.CREATE_ENTRY
    assert secure_tunnel_manual["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
        CONF_KNX_SECURE_USER_ID: 2,
        CONF_KNX_SECURE_USER_PASSWORD: "password",
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_LOCAL_IP: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
    }
    assert secure_tunnel_manual["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


async def test_configure_secure_knxkeys(hass: HomeAssistant, knx_setup) -> None:
    """Test configure secure knxkeys."""
    result = await _get_secure_tunnel_step(hass)

    with patch_file_upload():
        secure_knxkeys = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "test",
            },
        )
    assert secure_knxkeys["type"] is FlowResultType.FORM
    assert secure_knxkeys["step_id"] == "knxkeys_tunnel_select"
    endpoint_selector = secure_knxkeys["data_schema"].schema[
        CONF_KNX_TUNNEL_ENDPOINT_IA
    ]
    assert endpoint_selector.config["translation_key"] == "tunnel_endpoint"
    secure_knxkeys = await hass.config_entries.flow.async_configure(
        secure_knxkeys["flow_id"],
        {CONF_KNX_TUNNEL_ENDPOINT_IA: CONF_KNX_AUTOMATIC},
    )

    assert secure_knxkeys["type"] is FlowResultType.CREATE_ENTRY
    assert secure_knxkeys["data"] == {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
        CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
        CONF_KNX_KNXKEY_PASSWORD: "test",
        CONF_KNX_ROUTING_BACKBONE_KEY: None,
        CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
        CONF_KNX_SECURE_USER_ID: None,
        CONF_KNX_SECURE_USER_PASSWORD: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_LOCAL_IP: None,
    }
    assert secure_knxkeys["options"] == DEFAULT_ENTRY_OPTIONS
    knx_setup.assert_called_once()


@pytest.mark.usefixtures("knx_setup")
async def test_configure_secure_knxkeys_invalid_signature(hass: HomeAssistant) -> None:
    """Test configure secure knxkeys with an invalid keyring password."""
    result = await _get_secure_tunnel_step(hass)

    with patch_file_upload(
        side_effect=InvalidSecureConfiguration(),
    ):
        secure_knxkeys = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
        assert secure_knxkeys["type"] is FlowResultType.FORM
        assert secure_knxkeys["step_id"] == "secure_tunnel"
        assert secure_knxkeys["errors"] == {
            CONF_KNX_KNXKEY_PASSWORD: "keyfile_invalid_signature"
        }
    # the upload is consumed, so a new file has to be selected
    assert _suggested_values(secure_knxkeys) == {
        CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
        CONF_KNX_KNXKEY_PASSWORD: "password",
    }

    with patch_file_upload():
        secure_knxkeys = await hass.config_entries.flow.async_configure(
            secure_knxkeys["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "test",
            },
        )
    assert secure_knxkeys["step_id"] == "knxkeys_tunnel_select"
    secure_knxkeys = await hass.config_entries.flow.async_configure(
        secure_knxkeys["flow_id"],
        {CONF_KNX_TUNNEL_ENDPOINT_IA: CONF_KNX_AUTOMATIC},
    )
    assert secure_knxkeys["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("knx_setup")
async def test_configure_secure_knxkeys_no_tunnel_for_host(hass: HomeAssistant) -> None:
    """Test configure secure knxkeys with a keyring not matching the gateway."""
    result = await _get_secure_tunnel_step(hass)

    with patch_file_upload(return_value=Mock(), stored=False) as mock_keyring:
        mock_keyring.get_tunnel_interfaces_by_host.return_value = []
        secure_knxkeys = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    assert secure_knxkeys["type"] is FlowResultType.FORM
    assert secure_knxkeys["step_id"] == "secure_tunnel"
    assert secure_knxkeys["errors"] == {"base": "keyfile_no_tunnel_for_host"}
    assert secure_knxkeys["description_placeholders"] == {CONF_HOST: "1.0.0"}

    # the key source can be changed in the same form
    secure_tunnel_manual = await hass.config_entries.flow.async_configure(
        secure_knxkeys["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            CONF_KNX_SECURE_USER_ID: 2,
            CONF_KNX_SECURE_USER_PASSWORD: "password",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
        },
    )
    assert secure_tunnel_manual["type"] is FlowResultType.CREATE_ENTRY
    assert secure_tunnel_manual["data"][CONF_KNX_SECURE_USER_ID] == 2
    assert CONF_KNX_KNXKEY_FILENAME not in secure_tunnel_manual["data"]


async def test_reconfigure_flow_connection_type(
    hass: HomeAssistant, knx, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfigure flow changing interface."""
    # run one flow test with a set up integration (knx fixture)
    # instead of mocking async_setup_entry (knx_setup fixture) to test
    # usage of the already running XKNX instance for gateway scanner
    gateway = _gateway_descriptor("192.168.0.1", 3675)

    await knx.setup_integration()
    menu_step = await knx.mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "connection_type"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "tunnel"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_KNX_GATEWAY: str(gateway),
            },
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        _assert_mock_entry_data(
            mock_config_entry,
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
                CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
                CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
                CONF_KNX_ROUTE_BACK: False,
                CONF_KNX_TUNNEL_ENDPOINT_IA: None,
                CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
                CONF_KNX_SECURE_USER_ID: None,
                CONF_KNX_SECURE_USER_PASSWORD: None,
            },
        )


async def test_reconfigure_flow_secure_manual_to_keyfile(
    hass: HomeAssistant, knx_setup
) -> None:
    """Test reconfigure flow changing secure credential source."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data={
            **DEFAULT_ENTRY_DATA,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
            CONF_KNX_SECURE_USER_ID: 2,
            CONF_KNX_SECURE_USER_PASSWORD: "password",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
            CONF_KNX_KNXKEY_FILENAME: "knx/testcase.knxkeys",
            CONF_KNX_KNXKEY_PASSWORD: "invalid_password",
            CONF_HOST: "192.168.0.1",
            CONF_PORT: 3675,
            CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
            CONF_KNX_ROUTE_BACK: False,
            CONF_KNX_LOCAL_IP: None,
        },
        options=DEFAULT_ENTRY_OPTIONS,
    )
    gateway = _gateway_descriptor(
        "192.168.0.1",
        3675,
        supports_tunnelling_tcp=True,
        requires_secure=True,
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    with patch_stored_keyring(side_effect=FileNotFoundError()):
        menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "connection_type"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "tunnel"
        assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway)},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"
    assert not result["errors"]
    # the stored keyring file does not exist, so it can't be reused
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]

    with patch_file_upload():
        secure_knxkeys = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "test",
            },
        )
    assert secure_knxkeys["type"] is FlowResultType.FORM
    assert secure_knxkeys["step_id"] == "knxkeys_tunnel_select"
    secure_knxkeys = await hass.config_entries.flow.async_configure(
        secure_knxkeys["flow_id"],
        {CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1"},
    )

    assert secure_knxkeys["type"] is FlowResultType.ABORT
    assert secure_knxkeys["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **DEFAULT_ENTRY_DATA,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
            CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
            CONF_KNX_KNXKEY_PASSWORD: "test",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
            CONF_KNX_SECURE_USER_ID: None,
            CONF_KNX_SECURE_USER_PASSWORD: None,
            CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
            CONF_HOST: "192.168.0.1",
            CONF_PORT: 3675,
            CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
            CONF_KNX_ROUTE_BACK: False,
            CONF_KNX_LOCAL_IP: None,
        },
    )
    knx_setup.assert_called_once()


async def test_reconfigure_flow_routing(hass: HomeAssistant, knx_setup) -> None:
    """Test reconfigure flow changing routing settings."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data={
            **DEFAULT_ENTRY_DATA,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        },
        options=DEFAULT_ENTRY_OPTIONS,
    )
    gateway = _gateway_descriptor("192.168.0.1", 3676)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    menu_step = await mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "connection_type"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "routing"
        assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_INDIVIDUAL_ADDRESS: "2.0.4",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **DEFAULT_ENTRY_DATA,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
            CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
            CONF_KNX_MCAST_PORT: DEFAULT_MCAST_PORT,
            CONF_KNX_LOCAL_IP: None,
            CONF_KNX_INDIVIDUAL_ADDRESS: "2.0.4",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
            CONF_KNX_SECURE_USER_ID: None,
            CONF_KNX_SECURE_USER_PASSWORD: None,
            CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        },
    )
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    ("initial_title", "expected_title"),
    [
        pytest.param("Tunneling @ 192.168.0.1", "KNX", id="generated_title"),
        pytest.param(
            "1.0.242 @ 1.0.0 - Test @ 192.168.1.100:3675",
            "KNX",
            id="tunnel_endpoint_title",
        ),
        pytest.param("KNX tunneling_tcp", "KNX", id="legacy_title"),
        pytest.param("My KNX installation", "My KNX installation", id="user_title"),
    ],
)
async def test_reconfigure_entry_title(
    hass: HomeAssistant,
    knx_setup: AsyncMock,
    initial_title: str,
    expected_title: str,
) -> None:
    """Test generated entry titles are reset on reconfigure, user defined ones kept."""
    mock_config_entry = MockConfigEntry(
        title=initial_title,
        domain=DOMAIN,
        version=2,
        data={
            **DEFAULT_ENTRY_DATA,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
            CONF_HOST: "192.168.1.100",
            CONF_PORT: 3675,
            CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.242",
        },
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    menu_step = await mock_config_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner",
        return_value=GatewayScannerMock(),
    ):
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING},
        )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_INDIVIDUAL_ADDRESS: "2.0.4"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.title == expected_title
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.request_description",
    return_value=_gateway_descriptor(
        "192.168.0.1", 3675, supports_tunnelling_tcp=True, requires_secure=True
    ),
)
async def test_reconfigure_update_keyfile(
    request_description_mock: AsyncMock, hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test reconfigure flow updating keyfile when tunnel is configured."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
        CONF_KNX_SECURE_USER_ID: 2,
        CONF_KNX_SECURE_USER_PASSWORD: "password",
        CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
        CONF_KNX_KNXKEY_PASSWORD: "old_password",
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_LOCAL_IP: None,
        CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    menu_step = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        menu_step["flow_id"],
        {"next_step_id": "secure_knxkeys"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_knxkeys"

    with patch_file_upload():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    request_description_mock.assert_awaited_once_with(
        gateway_ip="192.168.0.1",
        gateway_port=3675,
        local_ip=None,
        route_back=True,
    )
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
            CONF_KNX_KNXKEY_PASSWORD: "password",
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.request_description",
    return_value=_gateway_descriptor("192.168.0.1", 3675, supports_tunnelling_tcp=True),
)
async def test_reconfigure_keyfile_upload(
    request_description_mock: AsyncMock, hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test reconfigure flow uploading a keyfile for the first time."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_LOCAL_IP: None,
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    menu_step = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        menu_step["flow_id"],
        {"next_step_id": "secure_knxkeys"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_knxkeys"

    with patch_file_upload():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "knxkeys_tunnel_select"
    # the fixture keyring only has tunnel interfaces of the described gateway
    assert _tunnel_endpoint_options(result) == FIXTURE_TUNNEL_ENDPOINT_OPTIONS
    request_description_mock.assert_awaited_once()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
            CONF_KNX_KNXKEY_PASSWORD: "password",
            CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
            CONF_KNX_SECURE_USER_ID: None,
            CONF_KNX_SECURE_USER_PASSWORD: None,
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    (
        "connection_type",
        "request_description_mock",
        "expected_route_back",
        "stored",
        "expected_result",
        "expected_data_update",
    ),
    [
        pytest.param(
            CONF_KNX_TUNNELING_TCP,
            AsyncMock(side_effect=CommunicationError("No response")),
            True,
            True,
            {
                "type": FlowResultType.FORM,
                "step_id": "knxkeys_tunnel_select",
                "errors": None,
                "description_placeholders": None,
                "reason": None,
                "tunnel_endpoints": FIXTURE_TUNNEL_ENDPOINT_OPTIONS,
            },
            {},
            id="description_failed",
        ),
        pytest.param(
            CONF_KNX_TUNNELING_TCP,
            AsyncMock(
                return_value=_gateway_descriptor(
                    "192.168.0.1",
                    3675,
                    supports_tunnelling_tcp=True,
                    individual_address=IndividualAddress("5.0.0"),
                )
            ),
            True,
            False,
            {
                "type": FlowResultType.FORM,
                "step_id": "secure_knxkeys",
                "errors": {"base": "keyfile_no_tunnel_for_host"},
                "description_placeholders": {"host": "5.0.0"},
                "reason": None,
                "tunnel_endpoints": None,
            },
            {},
            id="no_tunnel_for_gateway",
        ),
        pytest.param(
            CONF_KNX_TUNNELING,
            AsyncMock(return_value=_gateway_descriptor("192.168.0.1", 3675)),
            False,
            True,
            {
                "type": FlowResultType.ABORT,
                "step_id": None,
                "errors": None,
                "description_placeholders": None,
                "reason": "reconfigure_successful",
                "tunnel_endpoints": None,
            },
            {
                CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
                CONF_KNX_KNXKEY_PASSWORD: "password",
                CONF_KNX_ROUTING_BACKBONE_KEY: None,
                CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
            },
            id="udp_tunnel",
        ),
    ],
)
async def test_reconfigure_keyfile_upload_configured_gateway(
    hass: HomeAssistant,
    knx_setup: AsyncMock,
    connection_type: str,
    request_description_mock: AsyncMock,
    expected_route_back: bool,
    stored: bool,
    expected_result: dict[str, Any],
    expected_data_update: dict[str, Any],
) -> None:
    """Test the keyring imported on reconfigure is checked against the gateway."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: connection_type,
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
        CONF_KNX_ROUTE_BACK: False,
        CONF_KNX_LOCAL_IP: "192.168.0.10",
        CONF_KNX_TUNNEL_ENDPOINT_IA: None,
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    menu_step = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        menu_step["flow_id"],
        {"next_step_id": "secure_knxkeys"},
    )
    assert result["step_id"] == "secure_knxkeys"

    with (
        patch(
            "homeassistant.components.knx.config_flow.request_description",
            request_description_mock,
        ),
        patch_file_upload(stored=stored),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    request_description_mock.assert_awaited_once_with(
        gateway_ip="192.168.0.1",
        gateway_port=3675,
        local_ip="192.168.0.10",
        route_back=expected_route_back,
    )
    assert {
        "type": result["type"],
        "step_id": result.get("step_id"),
        "errors": result.get("errors"),
        "description_placeholders": result.get("description_placeholders"),
        "reason": result.get("reason"),
        "tunnel_endpoints": _tunnel_endpoint_options(result),
    } == expected_result
    _assert_mock_entry_data(mock_config_entry, {**start_data, **expected_data_update})


SECURE_TUNNEL_ENTRY_DATA = {
    **DEFAULT_ENTRY_DATA,
    CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
    CONF_KNX_SECURE_USER_ID: 2,
    CONF_KNX_SECURE_USER_PASSWORD: "password",
    CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "device_auth",
    CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
    CONF_KNX_KNXKEY_PASSWORD: "test",
    CONF_HOST: "192.168.0.1",
    CONF_PORT: 3675,
    CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
    CONF_KNX_ROUTE_BACK: False,
    CONF_KNX_LOCAL_IP: None,
}


async def test_reconfigure_secure_tunnel_existing_keyring(
    hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test reconfigure flow reusing the stored keyring for a secure tunnel."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=SECURE_TUNNEL_ENTRY_DATA,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    gateway = _gateway_descriptor(
        "192.168.0.1",
        3675,
        supports_tunnelling_tcp=True,
        requires_secure=True,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()

    with patch_stored_keyring():
        menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    assert menu_step["description_placeholders"] == {
        "current_connection": "Secure Tunneling (TCP) @ 192.168.0.1:3675",
        "keyring_project": "Fixture",
        "data_secure_count": "2",
    }

    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING},
        )
        assert result["step_id"] == "tunnel"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway)},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"
    assert not result["errors"]
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_EXISTING,
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_EXISTING},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "knxkeys_tunnel_select"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **SECURE_TUNNEL_ENTRY_DATA,
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
            CONF_KNX_SECURE_USER_ID: None,
            CONF_KNX_SECURE_USER_PASSWORD: None,
            CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()


SECURE_TUNNEL_KEYRING_ENTRY_DATA = {
    **SECURE_TUNNEL_ENTRY_DATA,
    CONF_KNX_SECURE_USER_ID: None,
    CONF_KNX_SECURE_USER_PASSWORD: None,
    CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
    CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
}


def _patch_configured_gateway_description() -> Any:
    """Patch the description request to the configured tunneling gateway."""
    return patch(
        "homeassistant.components.knx.config_flow.request_description",
        AsyncMock(
            return_value=_gateway_descriptor(
                "192.168.0.1",
                3675,
                supports_tunnelling_tcp=True,
                requires_secure=True,
            )
        ),
    )


async def test_reauth_secure_tunnel_manual(
    hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test reauth flow correcting manually entered secure tunnel keys."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=SECURE_TUNNEL_ENTRY_DATA,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)

    with patch_stored_keyring(), _patch_configured_gateway_description():
        result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"
    assert not result["errors"]
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_EXISTING,
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]
    assert _key_source_default(result) == KEY_SOURCE_MANUAL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            CONF_KNX_SECURE_USER_ID: 3,
            CONF_KNX_SECURE_USER_PASSWORD: "new_password",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "new_device_auth",
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **SECURE_TUNNEL_ENTRY_DATA,
            CONF_KNX_SECURE_USER_ID: 3,
            CONF_KNX_SECURE_USER_PASSWORD: "new_password",
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: "new_device_auth",
            CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        },
    )
    knx_setup.assert_called_once()


async def test_reauth_secure_tunnel_manual_to_keyring(
    hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test reauth flow replacing manually entered keys by the stored keyring."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=SECURE_TUNNEL_ENTRY_DATA,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)

    with patch_stored_keyring(), _patch_configured_gateway_description():
        result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_EXISTING},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "knxkeys_tunnel_select"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_TUNNEL_ENDPOINT_IA: CONF_KNX_AUTOMATIC},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    # manual keys would take precedence over the keyring
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **SECURE_TUNNEL_ENTRY_DATA,
            CONF_KNX_SECURE_USER_ID: None,
            CONF_KNX_SECURE_USER_PASSWORD: None,
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
            CONF_KNX_TUNNEL_ENDPOINT_IA: None,
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    ("user_input", "stored", "expected_password"),
    [
        pytest.param(
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "new_password",
            },
            True,
            "new_password",
            id="upload",
        ),
        pytest.param(
            {CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_EXISTING},
            False,
            "test",
            id="existing",
        ),
    ],
)
async def test_reauth_secure_tunnel_keyring(
    hass: HomeAssistant,
    knx_setup: AsyncMock,
    user_input: dict[str, Any],
    stored: bool,
    expected_password: str,
) -> None:
    """Test reauth flow of a secure tunnel using keys of a keyring."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=SECURE_TUNNEL_KEYRING_ENTRY_DATA,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)

    with patch_stored_keyring(), _patch_configured_gateway_description():
        result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_EXISTING,
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]
    # the stored keyring is offered, but its keys just failed
    assert _key_source_default(result) == KEY_SOURCE_KNXKEYS_UPLOAD

    with patch_file_upload(stored=stored):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **SECURE_TUNNEL_KEYRING_ENTRY_DATA,
            CONF_KNX_KNXKEY_PASSWORD: expected_password,
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()


async def test_reauth_secure_routing(hass: HomeAssistant, knx_setup: AsyncMock) -> None:
    """Test reauth flow of a secure routing connection."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
        CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44bbaacc44bbaacc44",
        CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_routing"
    assert _key_source_options(result) == [KEY_SOURCE_KNXKEYS_UPLOAD, KEY_SOURCE_MANUAL]
    assert _key_source_default(result) == KEY_SOURCE_MANUAL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_MANUAL,
            CONF_KNX_ROUTING_BACKBONE_KEY: "00112233445566778899aabbccddeeff",
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_ROUTING_BACKBONE_KEY: "00112233445566778899aabbccddeeff",
        },
    )
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    "connection_data",
    [
        pytest.param({CONF_KNX_CONNECTION_TYPE: CONF_KNX_AUTOMATIC}, id="automatic"),
        pytest.param(
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
            },
            id="tcp_tunnel",
        ),
    ],
)
async def test_reauth_keyring(
    hass: HomeAssistant, knx_setup: AsyncMock, connection_data: dict[str, Any]
) -> None:
    """Test reauth flow replacing an unusable keyring of a non-secure connection."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        **connection_data,
        CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
        CONF_KNX_KNXKEY_PASSWORD: "wrong",
        CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_knxkeys"
    assert not result["errors"]

    with (
        _patch_configured_gateway_description(),
        patch_file_upload(side_effect=InvalidSecureConfiguration()),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "wrong",
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_knxkeys"
    assert result["errors"] == {CONF_KNX_KNXKEY_PASSWORD: "keyfile_invalid_signature"}
    knx_setup.assert_not_called()

    with _patch_configured_gateway_description(), patch_file_upload():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_KNXKEY_PASSWORD: "password",
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    "load_error",
    [
        pytest.param(FileNotFoundError(), id="file_missing"),
        pytest.param(InvalidSecureConfiguration(), id="invalid_password"),
    ],
)
async def test_reconfigure_secure_tunnel_stored_keyring_unusable(
    hass: HomeAssistant, knx_setup: AsyncMock, load_error: Exception
) -> None:
    """Test the stored keyring is not offered if it can't be loaded."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=SECURE_TUNNEL_ENTRY_DATA,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    gateway = _gateway_descriptor(
        "192.168.0.1",
        3675,
        supports_tunnelling_tcp=True,
        requires_secure=True,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()

    with patch_stored_keyring(side_effect=load_error):
        menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    assert menu_step["description_placeholders"] == {
        "current_connection": "Secure Tunneling (TCP) @ 192.168.0.1:3675",
        "keyring_project": "knx/keyring.knxkeys",
        "data_secure_count": "0",
    }

    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING},
        )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_GATEWAY: str(gateway)},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_tunnel"
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]
    knx_setup.assert_not_called()


async def test_reconfigure_secure_routing_existing_keyring(
    hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test reconfigure flow reusing the stored keyring for secure routing."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING,
        CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
        CONF_KNX_KNXKEY_PASSWORD: "test",
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    gateway = _gateway_descriptor("192.168.0.1", 3676, requires_secure=True)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()

    with patch_stored_keyring():
        menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    assert menu_step["description_placeholders"] == {
        "current_connection": "Routing as 0.0.240",
        "keyring_project": "Fixture",
        "data_secure_count": "2",
    }

    with patch(
        "homeassistant.components.knx.config_flow.GatewayScanner"
    ) as gateway_scanner_mock:
        gateway_scanner_mock.return_value = GatewayScannerMock([gateway])
        result = await hass.config_entries.flow.async_configure(
            menu_step["flow_id"],
            {"next_step_id": "connection_type"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING},
        )
        assert result["step_id"] == "routing"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.240",
            CONF_KNX_ROUTING_SECURE: True,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_routing"
    assert not result["errors"]
    assert _key_source_options(result) == [
        KEY_SOURCE_KNXKEYS_EXISTING,
        KEY_SOURCE_KNXKEYS_UPLOAD,
        KEY_SOURCE_MANUAL,
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_EXISTING},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
            CONF_KNX_SECURE_DEVICE_AUTHENTICATION: None,
            CONF_KNX_SECURE_USER_ID: None,
            CONF_KNX_SECURE_USER_PASSWORD: None,
            CONF_KNX_TUNNEL_ENDPOINT_IA: None,
        },
    )
    knx_setup.assert_called_once()


@patch(
    "homeassistant.components.knx.config_flow.GatewayScanner",
    return_value=GatewayScannerMock(),
)
async def test_routing_secure_keyfile_no_backbone_key(
    gateway_scanner_mock: MagicMock, hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test routing secure setup rejects a keyfile without backbone key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_KNX_MCAST_GRP: DEFAULT_MCAST_GRP,
            CONF_KNX_MCAST_PORT: 3671,
            CONF_KNX_INDIVIDUAL_ADDRESS: "0.0.123",
            CONF_KNX_ROUTING_SECURE: True,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_routing"

    with patch_file_upload(return_value=Keyring(), stored=False):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_routing"
    assert result["errors"] == {"base": "keyfile_no_backbone_key"}

    with patch_file_upload():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KNX_SECURE_KEY_SOURCE: KEY_SOURCE_KNXKEYS_UPLOAD,
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "test",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KNX"
    assert result["data"][CONF_KNX_KNXKEY_PASSWORD] == "test"
    knx_setup.assert_called_once()


@patch("homeassistant.components.knx.config_flow.request_description")
async def test_reconfigure_keyfile_upload_no_backbone_key(
    request_description_mock: AsyncMock, hass: HomeAssistant, knx_setup: AsyncMock
) -> None:
    """Test importing a keyfile without backbone key for secure routing."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE,
        CONF_KNX_ROUTING_BACKBONE_KEY: "bbaacc44bbaacc44bbaacc44bbaacc44",
        CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: 2000,
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    assert menu_step["description_placeholders"] == {
        "current_connection": "Secure Routing as 0.0.240",
        "keyring_project": "-",
        "data_secure_count": "0",
    }

    result = await hass.config_entries.flow.async_configure(
        menu_step["flow_id"],
        {"next_step_id": "secure_knxkeys"},
    )
    assert result["step_id"] == "secure_knxkeys"

    with patch_file_upload(return_value=Keyring(), stored=False):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "password",
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "secure_knxkeys"
    assert result["errors"] == {"base": "keyfile_no_backbone_key"}
    knx_setup.assert_not_called()

    with patch_file_upload():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_KEYRING_FILE: FIXTURE_UPLOAD_UUID,
                CONF_KNX_KNXKEY_PASSWORD: "test",
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
            CONF_KNX_KNXKEY_PASSWORD: "test",
            CONF_KNX_ROUTING_BACKBONE_KEY: None,
            CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: None,
        },
    )
    knx_setup.assert_called_once()
    request_description_mock.assert_not_awaited()


@pytest.mark.parametrize(
    ("entry_data", "current_connection"),
    [
        pytest.param(
            {CONF_KNX_CONNECTION_TYPE: CONF_KNX_AUTOMATIC},
            "Automatic",
            id="automatic",
        ),
        pytest.param(
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
            },
            "UDP (Tunneling v1) @ 192.168.0.1:3675",
            id="tunneling_udp",
        ),
        pytest.param(
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
            },
            "TCP (Tunneling v2) @ 192.168.0.1:3675 as 1.0.1",
            id="tunneling_tcp_endpoint",
        ),
    ],
)
@pytest.mark.usefixtures("knx_setup")
async def test_reconfigure_menu_description(
    hass: HomeAssistant, entry_data: dict[str, Any], current_connection: str
) -> None:
    """Test the reconfigure menu describes the current connection."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data={**DEFAULT_ENTRY_DATA, **entry_data},
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    assert menu_step["type"] is FlowResultType.MENU
    assert menu_step["menu_options"] == ["connection_type", "secure_knxkeys"]
    assert menu_step["description_placeholders"] == {
        "current_connection": current_connection,
        "keyring_project": "-",
        "data_secure_count": "0",
    }


async def test_reconfigure_remove_knxkeys(
    hass: HomeAssistant, knx_setup: AsyncMock, issue_registry: ir.IssueRegistry
) -> None:
    """Test removing the imported keyring file."""
    start_data = {
        **DEFAULT_ENTRY_DATA,
        CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP,
        CONF_HOST: "192.168.0.1",
        CONF_PORT: 3675,
        CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
        CONF_KNX_KNXKEY_PASSWORD: "test",
    }
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data=start_data,
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()
    issue_registry.async_get_or_create(
        DOMAIN,
        REPAIR_ISSUE_DATA_SECURE_GROUP_KEY,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=REPAIR_ISSUE_DATA_SECURE_GROUP_KEY,
        translation_placeholders={
            "addresses": "`1/2/3` from 1.1.1",
            "interface": "1.0.1",
        },
    )

    with patch_stored_keyring():
        menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    assert menu_step["menu_options"] == [
        "connection_type",
        "secure_knxkeys",
        "remove_knxkeys",
    ]

    result = await hass.config_entries.flow.async_configure(
        menu_step["flow_id"],
        {"next_step_id": "remove_knxkeys"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "remove_knxkeys"
    assert result["description_placeholders"] == {
        "keyring_project": "Fixture",
        "data_secure_count": "2",
    }

    with patch("pathlib.Path.unlink") as unlink_mock:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
    unlink_mock.assert_called_once()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    _assert_mock_entry_data(
        mock_config_entry,
        {
            **start_data,
            CONF_KNX_KNXKEY_FILENAME: None,
            CONF_KNX_KNXKEY_PASSWORD: None,
        },
    )
    assert (
        issue_registry.async_get_issue(DOMAIN, REPAIR_ISSUE_DATA_SECURE_GROUP_KEY)
        is None
    )
    knx_setup.assert_called_once()


@pytest.mark.parametrize(
    "entry_data",
    [
        pytest.param(
            {
                CONF_KNX_CONNECTION_TYPE: CONF_KNX_TUNNELING_TCP_SECURE,
                CONF_HOST: "192.168.0.1",
                CONF_PORT: 3675,
                CONF_KNX_TUNNEL_ENDPOINT_IA: "1.0.1",
            },
            id="secure_tunnel_from_keyring",
        ),
        pytest.param(
            {CONF_KNX_CONNECTION_TYPE: CONF_KNX_ROUTING_SECURE},
            id="secure_routing_from_keyring",
        ),
    ],
)
async def test_reconfigure_remove_knxkeys_required(
    hass: HomeAssistant, knx_setup: AsyncMock, entry_data: dict[str, Any]
) -> None:
    """Test the keyring can't be removed while the connection depends on it."""
    mock_config_entry = MockConfigEntry(
        title="KNX",
        domain=DOMAIN,
        version=2,
        data={
            **DEFAULT_ENTRY_DATA,
            **entry_data,
            CONF_KNX_KNXKEY_FILENAME: "knx/keyring.knxkeys",
            CONF_KNX_KNXKEY_PASSWORD: "test",
        },
        options=DEFAULT_ENTRY_OPTIONS,
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    knx_setup.reset_mock()

    with patch_stored_keyring():
        menu_step = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        menu_step["flow_id"],
        {"next_step_id": "remove_knxkeys"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "keyring_required"
    assert mock_config_entry.data[CONF_KNX_KNXKEY_FILENAME] == "knx/keyring.knxkeys"
    knx_setup.assert_not_called()


async def test_options_communication_settings(
    hass: HomeAssistant, knx_setup, mock_config_entry: MockConfigEntry
) -> None:
    """Test options flow changing communication settings."""
    initial_data = dict(mock_config_entry.data)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "communication_settings"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_KNX_STATE_UPDATER: False,
            CONF_KNX_RATE_LIMIT: 40,
            CONF_KNX_TELEGRAM_STORE_SECTION: {
                CONF_KNX_TELEGRAM_DB_LOAD_HOURS: KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
                CONF_KNX_TELEGRAM_DB_RETENTION_DAYS: 30,
                CONF_KNX_TELEGRAM_DB_BACKEND: KNX_TELEGRAM_BACKEND_SQLITE,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_KNX_STATE_UPDATER: False,
        CONF_KNX_RATE_LIMIT: 40,
        CONF_KNX_TELEGRAM_DB_RETENTION_DAYS: 30,
        CONF_KNX_TELEGRAM_DB_LOAD_HOURS: KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
        CONF_KNX_TELEGRAM_DB_BACKEND: KNX_TELEGRAM_BACKEND_SQLITE,
    }
    assert mock_config_entry.data == initial_data
    assert mock_config_entry.options == {
        CONF_KNX_STATE_UPDATER: False,
        CONF_KNX_RATE_LIMIT: 40,
        CONF_KNX_TELEGRAM_DB_RETENTION_DAYS: 30,
        CONF_KNX_TELEGRAM_DB_LOAD_HOURS: KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
        CONF_KNX_TELEGRAM_DB_BACKEND: KNX_TELEGRAM_BACKEND_SQLITE,
    }
    assert len(knx_setup.mock_calls) == 2


async def _advance_to_postgres_step(
    hass: HomeAssistant, flow_id: str, *, retention_days: int = 14
) -> config_entries.ConfigFlowResult:
    """Select the PostgreSQL backend and land on its connection step."""
    result = await hass.config_entries.options.async_configure(
        flow_id,
        user_input={
            CONF_KNX_STATE_UPDATER: False,
            CONF_KNX_RATE_LIMIT: 40,
            CONF_KNX_TELEGRAM_STORE_SECTION: {
                CONF_KNX_TELEGRAM_DB_LOAD_HOURS: KNX_TELEGRAM_LOAD_HOURS_DEFAULT,
                CONF_KNX_TELEGRAM_DB_RETENTION_DAYS: retention_days,
                CONF_KNX_TELEGRAM_DB_BACKEND: KNX_TELEGRAM_BACKEND_POSTGRES,
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "telegram_store_postgres"
    assert not result["errors"]
    return result


async def test_options_telegram_store_postgres(
    hass: HomeAssistant, knx_setup: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test options flow selecting the PostgreSQL telegram store backend."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await _advance_to_postgres_step(hass, result["flow_id"])
    with patch(
        "knx_telegram_store.backends.postgres.PostgresStore.check_config",
        return_value=ConnectionCheckResult.success(),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "db.local",
                "port": 5432,
                "user": "knx",
                "password": "s3cret",
                "database": "knx_telegrams",
                "tls": True,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (
        mock_config_entry.options[CONF_KNX_TELEGRAM_DB_BACKEND]
        == KNX_TELEGRAM_BACKEND_POSTGRES
    )
    assert mock_config_entry.options[CONF_KNX_TELEGRAM_DB_RETENTION_DAYS] == 14
    assert (
        mock_config_entry.options[CONF_KNX_TELEGRAM_DB_POSTGRES_DSN]
        == "postgresql://knx:s3cret@db.local:5432/knx_telegrams?sslmode=require"
    )
    assert len(knx_setup.mock_calls) == 2


async def test_options_telegram_store_postgres_reuses_password(
    hass: HomeAssistant, knx_setup: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test the PostgreSQL store reuses the stored password when left blank."""
    existing_dsn = "postgresql://olduser:oldpass@old.host:6543/olddb?sslmode=require"
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_KNX_TELEGRAM_DB_POSTGRES_DSN: existing_dsn,
        },
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await _advance_to_postgres_step(hass, result["flow_id"], retention_days=7)

    # Submit with an empty password - the existing one (parsed from the DSN)
    # must be reused.
    with patch(
        "knx_telegram_store.backends.postgres.PostgresStore.check_config",
        return_value=ConnectionCheckResult.success(),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "new.host",
                "port": 5432,
                "user": "newuser",
                "password": "",
                "database": "newdb",
                "tls": False,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (
        mock_config_entry.options[CONF_KNX_TELEGRAM_DB_POSTGRES_DSN]
        == "postgresql://newuser:oldpass@new.host:5432/newdb"
    )
    assert len(knx_setup.mock_calls) == 2


@pytest.mark.parametrize(
    ("error_kind", "expected_error"),
    [
        pytest.param(ConnectionErrorKind.AUTH, "invalid_auth", id="invalid_auth"),
        pytest.param(
            ConnectionErrorKind.HOST_UNREACHABLE,
            "host_unreachable",
            id="host_unreachable",
        ),
    ],
)
@pytest.mark.usefixtures("knx_setup")
async def test_options_telegram_store_postgres_connection_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    error_kind: ConnectionErrorKind,
    expected_error: str,
) -> None:
    """Test the PostgreSQL step maps connection check failures to form errors."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await _advance_to_postgres_step(hass, result["flow_id"])
    with patch(
        "knx_telegram_store.backends.postgres.PostgresStore.check_config",
        return_value=ConnectionCheckResult.failure(error_kind, "check failed"),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "db.local",
                "port": 5432,
                "user": "knx",
                "password": "wrong_password",
                "database": "knx_telegrams",
                "tls": True,
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "telegram_store_postgres"
    assert result["errors"] == {"base": expected_error}

    with _patch_check_config_success():
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "db.local",
                "port": 5432,
                "user": "knx",
                "password": "s3cret",
                "database": "knx_telegrams",
                "tls": True,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("knx_setup")
async def test_options_telegram_store_postgres_timeout(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test options flow surfaces a timeout when the connection check hangs."""

    async def hanging_check(dsn: str) -> None:
        await asyncio.Event().wait()

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await _advance_to_postgres_step(hass, result["flow_id"])
    with (
        patch("homeassistant.components.knx.config_flow.DSN_CHECK_TIMEOUT", 0.05),
        patch(
            "knx_telegram_store.backends.postgres.PostgresStore.check_config",
            side_effect=hanging_check,
        ),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "db.local",
                "port": 5432,
                "user": "knx",
                "password": "s3cret",
                "database": "knx_telegrams",
                "tls": True,
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "telegram_store_postgres"
    assert result["errors"] == {"base": "timeout"}

    with _patch_check_config_success():
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "db.local",
                "port": 5432,
                "user": "knx",
                "password": "s3cret",
                "database": "knx_telegrams",
                "tls": True,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("knx_setup")
async def test_options_telegram_store_postgres_malformed_dsn(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the PostgreSQL step maps a DSN the driver rejects to a form error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await _advance_to_postgres_step(hass, result["flow_id"])
    # An unterminated bracketed IPv6 address makes engine creation
    # raise ValueError before any connection attempt.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "host": "[::1",
            "port": 5432,
            "user": "knx",
            "password": "s3cret",
            "database": "knx_telegrams",
            "tls": False,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "telegram_store_postgres"
    assert result["errors"] == {"base": "cannot_connect"}

    with _patch_check_config_success():
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "host": "db.local",
                "port": 5432,
                "user": "knx",
                "password": "s3cret",
                "database": "knx_telegrams",
                "tls": True,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        pytest.param("", {}, id="empty"),
        # Invalid port makes urlparse.port raise ValueError -> {}
        pytest.param("postgresql://host:notaport/db", {}, id="invalid_port"),
        pytest.param(
            "postgresql://u:p@h:5432/db?sslmode=require",
            {
                "user": "u",
                "password": "p",
                "host": "h",
                "port": 5432,
                "database": "db",
                "tls": True,
            },
            id="full",
        ),
        pytest.param(
            "postgresql://user%40domain:p%40ss%25word@h:5432/db",
            {
                "user": "user@domain",
                "password": "p@ss%word",
                "host": "h",
                "port": 5432,
                "database": "db",
                "tls": False,
            },
            id="percent_encoded_credentials",
        ),
        pytest.param(
            "postgresql://u:p@[2001:db8::1]:5432/db",
            {
                "user": "u",
                "password": "p",
                "host": "2001:db8::1",
                "port": 5432,
                "database": "db",
                "tls": False,
            },
            id="ipv6_host",
        ),
        pytest.param(
            "postgresql://u:p@h:5432/db%3Fquery%23hash",
            {
                "user": "u",
                "password": "p",
                "host": "h",
                "port": 5432,
                "database": "db?query#hash",
                "tls": False,
            },
            id="percent_encoded_database",
        ),
    ],
)
def test_parse_dsn(dsn: str, expected: dict) -> None:
    """Test PostgreSQL DSN parsing, including malformed input."""
    assert _parse_dsn(dsn) == expected


@pytest.mark.parametrize(
    ("user", "password", "host", "database"),
    [
        pytest.param("simple", "plain", "localhost", "knx", id="plain"),
        pytest.param("user@domain", "p@ss", "localhost", "knx", id="at_sign"),
        pytest.param("user", "p@ss%word", "localhost", "knx", id="percent_sign"),
        pytest.param(
            "us:er", "p/a:s@s", "localhost", "knx", id="multiple_special_chars"
        ),
        pytest.param("user", "pass", "2001:db8::1", "knx", id="ipv6_host"),
        pytest.param(
            "user", "pass", "localhost", "knx?query#hash", id="database_special_chars"
        ),
    ],
)
def test_dsn_round_trip(user: str, password: str, host: str, database: str) -> None:
    """Test _build_dsn -> _parse_dsn -> _build_dsn produces identical DSNs.

    Catches double percent-encoding: urlparse returns percent-encoded values,
    so _parse_dsn must decode them before they are fed back into _build_dsn.
    IPv6 hosts must be bracketed in the netloc for the DSN to stay parseable.
    Database names with URL delimiters are percent-encoded to prevent truncation.
    """
    params = {
        "user": user,
        "password": password,
        "host": host,
        "port": 5432,
        "database": database,
        "tls": False,
    }
    dsn1 = _build_dsn(params)
    parsed = _parse_dsn(dsn1)
    dsn2 = _build_dsn(parsed)
    assert dsn1 == dsn2
