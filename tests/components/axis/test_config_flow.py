"""Test Axis config flow."""

from collections.abc import Callable
from hashlib import sha256
from ipaddress import ip_address
from typing import Any
from unittest.mock import patch
from urllib.request import parse_http_list, parse_keqv_list

import httpx2
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
import respx

from homeassistant.components import camera
from homeassistant.components.axis import config_flow
from homeassistant.components.axis.const import (
    CONF_COMPANION,
    CONF_STREAM_PROFILE,
    CONF_VIDEO_SOURCE,
    DEFAULT_STREAM_PROFILE,
    DEFAULT_VIDEO_SOURCE,
    DOMAIN,
)
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_SSDP,
    SOURCE_USER,
    SOURCE_ZEROCONF,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import BaseServiceInfo, FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    API_DISCOVERY_BASIC_DEVICE_INFO,
    BASIC_DEVICE_INFO_COMPANION_RESPONSE,
    BASIC_DEVICE_INFO_RESPONSE,
    BRAND_COMPANION_RESPONSE,
    BRAND_RESPONSE,
    DEFAULT_HOST,
    MAC,
    MODEL,
    NAME,
)

DHCP_FORMATTED_MAC = dr.format_mac(MAC).replace(":", "")


@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
@pytest.mark.parametrize("username", ["root", "user2"])
@respx.mock
async def test_credentials_update_camera_authentication(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    source: str,
    username: str,
) -> None:
    """Refresh snapshot authentication after changing alphanumeric credentials."""
    old_hub = config_entry_setup.runtime_data
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": config_entry_setup.entry_id},
        data=config_entry_setup.data,
    )
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_PROTOCOL: "http",
                CONF_HOST: DEFAULT_HOST,
                CONF_PORT: 80,
                CONF_USERNAME: username,
                CONF_PASSWORD: "pass2",
            },
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == f"{source}_successful"
    assert config_entry_setup.data[CONF_PASSWORD] == "pass2"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    camera_entity = camera.helper.get_camera_from_entity_id(hass, f"camera.{NAME}")
    assert await camera_entity.stream_source() == (
        f"rtsp://{username}:pass2@{DEFAULT_HOST}/axis-media/media.amp?videocodec=h264"
    )

    image = b"synthetic image"
    route = respx.get(f"http://{DEFAULT_HOST}/axis-cgi/jpg/image.cgi").mock(
        side_effect=[
            httpx2.Response(
                401,
                headers={
                    "WWW-Authenticate": 'Digest realm="axis", nonce="testnonce", '
                    'algorithm=SHA-256, qop="auth"',
                },
            ),
            httpx2.Response(200, content=image),
        ]
    )
    assert await camera_entity.async_camera_image() == image
    assert route.call_count == 2
    request = route.calls.last.request
    digest = parse_keqv_list(
        parse_http_list(request.headers["Authorization"].removeprefix("Digest "))
    )
    assert digest["username"] == username
    # Verify the response with the new password, using the client's random cnonce.
    ha1 = sha256(f"{username}:axis:pass2".encode()).hexdigest()
    ha2 = sha256(f"GET:{request.url.raw_path.decode()}".encode()).hexdigest()
    expected_response = sha256(
        f"{ha1}:testnonce:{digest['nc']}:{digest['cnonce']}:auth:{ha2}".encode()
    ).hexdigest()
    assert digest["response"] == expected_response
    assert config_entry_setup.runtime_data is not old_hub
    assert config_entry_setup.runtime_data.api.config.username == username
    assert config_entry_setup.runtime_data.api.config.password == "pass2"
    reload_entry.assert_awaited_once_with(config_entry_setup.entry_id)


@pytest.mark.parametrize(
    ("user_input", "expected_port"),
    [
        pytest.param({CONF_PROTOCOL: "https"}, 443, id="https_default_port"),
        pytest.param(
            {CONF_PROTOCOL: "https", CONF_PORT: 8443}, 8443, id="https_custom_port"
        ),
        pytest.param(
            {CONF_PROTOCOL: "http", CONF_PORT: 8080}, 8080, id="http_custom_port"
        ),
    ],
)
async def test_reconfigure_connection_settings(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    user_input: dict[str, Any],
    expected_port: int,
) -> None:
    """Rebuild clients when the protocol or port changes without new credentials."""
    old_hub = config_entry_setup.runtime_data
    result = await config_entry_setup.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    await hass.async_block_till_done()
    protocol = user_input[CONF_PROTOCOL]
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry_setup.data[CONF_PORT] == expected_port
    assert config_entry_setup.runtime_data is not old_hub
    assert config_entry_setup.runtime_data.api.config.web_proto == protocol
    assert config_entry_setup.runtime_data.api.config.port == expected_port
    camera_entity = camera.helper.get_camera_from_entity_id(hass, f"camera.{NAME}")
    assert camera_entity.image_source == (
        f"{protocol}://{DEFAULT_HOST}:{expected_port}/axis-cgi/jpg/image.cgi"
    )


@pytest.mark.parametrize(
    ("config_entry_data", "suggested_port"),
    [
        pytest.param(
            {
                CONF_PROTOCOL: "http",
                CONF_HOST: DEFAULT_HOST,
                CONF_USERNAME: "root",
                CONF_PASSWORD: "pass",
                CONF_PORT: 80,
                CONF_MODEL: MODEL,
                CONF_NAME: NAME,
            },
            None,
            id="default_port",
        ),
        pytest.param(
            {
                CONF_PROTOCOL: "http",
                CONF_HOST: DEFAULT_HOST,
                CONF_USERNAME: "root",
                CONF_PASSWORD: "pass",
                CONF_PORT: 8080,
                CONF_MODEL: MODEL,
                CONF_NAME: NAME,
            },
            8080,
            id="custom_port",
        ),
    ],
)
async def test_reconfigure_form_port(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    suggested_port: int | None,
) -> None:
    """Pre-fill only a custom port so a default port follows the protocol."""
    result = await config_entry_setup.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_PORT) == suggested_port


@pytest.mark.parametrize(
    "config_entry_data",
    [
        {
            CONF_PROTOCOL: "http",
            CONF_HOST: DEFAULT_HOST,
            CONF_USERNAME: "root",
            CONF_PASSWORD: "pass",
            CONF_PORT: 8080,
            CONF_MODEL: MODEL,
            CONF_NAME: NAME,
        }
    ],
)
async def test_reconfigure_cleared_port_after_cannot_connect(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Keep a cleared custom port empty after a failed reconfigure attempt."""
    result = await config_entry_setup.start_reconfigure_flow(hass)
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_PORT) == 8080

    user_input = {
        CONF_PROTOCOL: "https",
        CONF_HOST: DEFAULT_HOST,
        CONF_USERNAME: "root",
        CONF_PASSWORD: "pass",
    }
    with patch(
        "homeassistant.components.axis.config_flow.get_axis_api",
        side_effect=config_flow.CannotConnect,
    ) as mock_get_axis_api:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )

    assert mock_get_axis_api.call_args.args[1][CONF_PORT] == 443
    assert result["errors"] == {"base": "cannot_connect"}
    assert get_schema_suggested_value(result["data_schema"].schema, CONF_PORT) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry_setup.data[CONF_PROTOCOL] == "https"
    assert config_entry_setup.data[CONF_PORT] == 443


@pytest.mark.usefixtures("mock_default_requests")
async def test_flow_manual_configuration(hass: HomeAssistant) -> None:
    """Test that config flow works."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"M1065-LW - {dr.format_mac(MAC)}"
    assert result["data"] == {
        CONF_PROTOCOL: "http",
        CONF_HOST: "1.2.3.4",
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        CONF_PORT: 80,
        CONF_MODEL: "M1065-LW",
        CONF_NAME: f"M1065-LW - {dr.format_mac(MAC)}",
        CONF_COMPANION: False,
    }
    assert result["result"].unique_id == dr.format_mac(MAC)


@pytest.mark.parametrize(
    ("api_discovery_items", "basic_device_info_payload", "param_brand_payload"),
    [
        pytest.param(
            API_DISCOVERY_BASIC_DEVICE_INFO,
            BASIC_DEVICE_INFO_COMPANION_RESPONSE,
            BRAND_RESPONSE,
            id="basic_device_info",
        ),
        pytest.param(
            {}, BASIC_DEVICE_INFO_RESPONSE, BRAND_COMPANION_RESPONSE, id="param_cgi"
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_requests")
async def test_flow_companion_device(hass: HomeAssistant) -> None:
    """Test that config flow stores that the device is a Companion device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_COMPANION] is True
    assert result["result"].unique_id == dr.format_mac(MAC)
    assert result["result"].runtime_data.api.config.is_companion


async def test_manual_configuration_duplicate_fails(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    mock_requests: Callable[[str], None],
) -> None:
    """Test that config flow fails on already configured device."""
    assert config_entry_setup.data[CONF_HOST] == "1.2.3.4"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    mock_requests("2.3.4.5")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "2.3.4.5",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry_setup.data[CONF_HOST] == "1.2.3.4"


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (config_flow.AuthenticationRequired, "invalid_auth"),
        (config_flow.CannotConnect, "cannot_connect"),
    ],
)
@pytest.mark.usefixtures("mock_default_requests")
async def test_flow_fails_on_api(
    hass: HomeAssistant, exc: type[Exception], error: str
) -> None:
    """Test that config flow fails on faulty credentials."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.axis.config_flow.get_axis_api",
        side_effect=exc,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_PROTOCOL: "http",
                CONF_HOST: "1.2.3.4",
                CONF_USERNAME: "user",
                CONF_PASSWORD: "pass",
                CONF_PORT: 80,
            },
        )

    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("connection", "expected_port"),
    [
        pytest.param({CONF_PROTOCOL: "http"}, 80, id="http_default_port"),
        pytest.param({CONF_PROTOCOL: "https"}, 443, id="https_default_port"),
        pytest.param(
            {CONF_PROTOCOL: "http", CONF_PORT: 8080}, 8080, id="http_custom_port"
        ),
        pytest.param(
            {CONF_PROTOCOL: "https", CONF_PORT: 80}, 80, id="https_custom_port"
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_requests")
async def test_flow_protocol_default_port(
    hass: HomeAssistant, connection: dict[str, Any], expected_port: int
) -> None:
    """Use the protocol's default port unless a port was entered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        }
        | connection,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PROTOCOL] == connection[CONF_PROTOCOL]
    assert result["data"][CONF_PORT] == expected_port
    assert result["result"].unique_id == dr.format_mac(MAC)


@pytest.mark.usefixtures("mock_default_requests")
async def test_flow_keeps_input_after_cannot_connect(hass: HomeAssistant) -> None:
    """Show the entered values again after a failed connection attempt."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch(
        "homeassistant.components.axis.config_flow.get_axis_api",
        side_effect=config_flow.CannotConnect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_PROTOCOL: "http",
                CONF_HOST: "1.2.3.4",
                CONF_USERNAME: "user",
                CONF_PASSWORD: "pass",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_PROTOCOL) == "http"
    assert get_schema_suggested_value(schema, CONF_HOST) == "1.2.3.4"
    assert get_schema_suggested_value(schema, CONF_USERNAME) == "user"
    assert get_schema_suggested_value(schema, CONF_PASSWORD) == "pass"
    assert get_schema_suggested_value(schema, CONF_PORT) is None

    # The port is still empty, so switching to https uses its default
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "https",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PORT] == 443
    assert result["result"].unique_id == dr.format_mac(MAC)


async def test_reconfigure_keeps_input_after_cannot_connect(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    mock_requests: Callable[[str], None],
) -> None:
    """Show the entered values again after a failed reconfigure attempt."""
    result = await config_entry_setup.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.axis.config_flow.get_axis_api",
        side_effect=config_flow.CannotConnect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_PROTOCOL: "https",
                CONF_HOST: "2.3.4.5",
                CONF_USERNAME: "user2",
                CONF_PASSWORD: "pass2",
                CONF_PORT: 8443,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    schema = result["data_schema"].schema
    assert get_schema_suggested_value(schema, CONF_PROTOCOL) == "https"
    assert get_schema_suggested_value(schema, CONF_HOST) == "2.3.4.5"
    assert get_schema_suggested_value(schema, CONF_USERNAME) == "user2"
    assert get_schema_suggested_value(schema, CONF_PASSWORD) == "pass2"
    assert get_schema_suggested_value(schema, CONF_PORT) == 8443
    assert config_entry_setup.data[CONF_HOST] == DEFAULT_HOST

    mock_requests("2.3.4.5")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "https",
            CONF_HOST: "2.3.4.5",
            CONF_USERNAME: "user2",
            CONF_PASSWORD: "pass2",
            CONF_PORT: 8443,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry_setup.data[CONF_HOST] == "2.3.4.5"
    assert config_entry_setup.data[CONF_PORT] == 8443


@pytest.mark.usefixtures("mock_default_requests")
@pytest.mark.parametrize(
    ("param_brand_status_code", "basic_device_info_status_code"),
    [(200, 200), (404, 200), (404, 404)],
)
@pytest.mark.parametrize("param_properties_status_code", [404])
async def test_flow_aborts_if_no_serial_number(hass: HomeAssistant) -> None:
    """Test that config flow aborts if property_handler is not initialized and no serial is found."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_serial_number"


@pytest.mark.usefixtures("mock_default_requests")
@pytest.mark.parametrize(
    (
        "param_brand_status_code",
        "param_properties_status_code",
        "basic_device_info_status_code",
    ),
    [
        pytest.param(401, 401, 200, id="rejected"),
        pytest.param(403, 401, 200, id="brute_force_protection"),
        pytest.param(404, 404, 401, id="no_parameter_api"),
    ],
)
async def test_flow_rejected_credentials(hass: HomeAssistant) -> None:
    """Test that rejected credentials are reported when API discovery is public."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


@pytest.mark.usefixtures("mock_default_requests")
@pytest.mark.parametrize("api_discovery_items", [API_DISCOVERY_BASIC_DEVICE_INFO])
async def test_flow_succeeds_with_basic_device_info(
    hass: HomeAssistant,
) -> None:
    """Test that config flow succeeds when basic device info is present (positive path)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"M1065-LW - {dr.format_mac(MAC)}"
    assert result["data"][CONF_HOST] == "1.2.3.4"
    assert result["data"][CONF_MODEL] == "M1065-LW"
    assert result["data"][CONF_NAME] == f"M1065-LW - {dr.format_mac(MAC)}"
    assert result["result"].unique_id == dr.format_mac(MAC)


@pytest.mark.usefixtures("mock_default_requests")
async def test_flow_create_entry_multiple_existing_entries_of_same_model(
    hass: HomeAssistant,
) -> None:
    """Test that create entry can generate a name with other entries."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "M1065-LW 0", CONF_MODEL: "M1065-LW"},
    )
    entry.add_to_hass(hass)
    entry2 = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "M1065-LW 1", CONF_MODEL: "M1065-LW"},
    )
    entry2.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"M1065-LW - {dr.format_mac(MAC)}"
    assert result["data"] == {
        CONF_PROTOCOL: "http",
        CONF_HOST: "1.2.3.4",
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        CONF_PORT: 80,
        CONF_MODEL: "M1065-LW",
        CONF_NAME: f"M1065-LW - {dr.format_mac(MAC)}",
        CONF_COMPANION: False,
    }
    assert result["result"].unique_id == dr.format_mac(MAC)

    assert result["data"][CONF_NAME] == f"M1065-LW - {dr.format_mac(MAC)}"


async def test_reauth_flow_update_configuration(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    mock_requests: Callable[[str], None],
) -> None:
    """Test that config flow fails on already configured device."""
    assert config_entry_setup.data[CONF_HOST] == "1.2.3.4"
    assert config_entry_setup.data[CONF_USERNAME] == "root"
    assert config_entry_setup.data[CONF_PASSWORD] == "pass"

    result = await config_entry_setup.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    mock_requests("2.3.4.5")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "https",
            CONF_HOST: "2.3.4.5",
            CONF_USERNAME: "user2",
            CONF_PASSWORD: "pass2",
            CONF_PORT: 443,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry_setup.data[CONF_PROTOCOL] == "https"
    assert config_entry_setup.data[CONF_HOST] == "2.3.4.5"
    assert config_entry_setup.data[CONF_PORT] == 443
    assert config_entry_setup.data[CONF_USERNAME] == "user2"
    assert config_entry_setup.data[CONF_PASSWORD] == "pass2"


async def test_reconfiguration_flow_update_configuration(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    mock_requests: Callable[[str], None],
) -> None:
    """Test that config flow reconfiguration updates configured device."""
    assert config_entry_setup.data[CONF_HOST] == "1.2.3.4"
    assert config_entry_setup.data[CONF_USERNAME] == "root"
    assert config_entry_setup.data[CONF_PASSWORD] == "pass"

    result = await config_entry_setup.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    mock_requests("2.3.4.5")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "2.3.4.5",
            CONF_USERNAME: "user",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry_setup.data[CONF_PROTOCOL] == "http"
    assert config_entry_setup.data[CONF_HOST] == "2.3.4.5"
    assert config_entry_setup.data[CONF_PORT] == 80
    assert config_entry_setup.data[CONF_USERNAME] == "user"
    assert config_entry_setup.data[CONF_PASSWORD] == "pass"


@pytest.mark.parametrize(
    ("source", "discovery_info", "expected_title"),
    [
        (
            SOURCE_DHCP,
            DhcpServiceInfo(
                hostname=f"axis-{MAC}",
                ip=DEFAULT_HOST,
                macaddress=DHCP_FORMATTED_MAC,
            ),
            f"axis-{MAC}",
        ),
        (
            SOURCE_SSDP,
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                upnp={
                    "st": "urn:axis-com:service:BasicService:1",
                    "usn": (
                        f"uuid:Upnp-BasicDevice-1_0-{MAC}"
                        "::urn:axis-com:service:BasicService:1"
                    ),
                    "ext": "",
                    "server": (
                        "Linux/4.14.173-axis8, UPnP/1.0, Portable SDK for UPnP"
                        " devices/1.8.7"
                    ),
                    "deviceType": "urn:schemas-upnp-org:device:Basic:1",
                    "friendlyName": f"AXIS M1065-LW - {MAC}",
                    "manufacturer": "AXIS",
                    "manufacturerURL": "http://www.axis.com/",
                    "modelDescription": "AXIS M1065-LW Network Camera",
                    "modelName": "AXIS M1065-LW",
                    "modelNumber": "M1065-LW",
                    "modelURL": "http://www.axis.com/",
                    "serialNumber": MAC,
                    "UDN": f"uuid:Upnp-BasicDevice-1_0-{MAC}",
                    "serviceList": {
                        "service": {
                            "serviceType": "urn:axis-com:service:BasicService:1",
                            "serviceId": "urn:axis-com:serviceId:BasicServiceId",
                            "controlURL": "/upnp/control/BasicServiceId",
                            "eventSubURL": "/upnp/event/BasicServiceId",
                            "SCPDURL": "/scpd_basic.xml",
                        }
                    },
                    "presentationURL": f"http://{DEFAULT_HOST}:80/",
                },
            ),
            f"AXIS M1065-LW - {MAC}",
        ),
        (
            SOURCE_ZEROCONF,
            ZeroconfServiceInfo(
                ip_address=ip_address(DEFAULT_HOST),
                ip_addresses=[ip_address(DEFAULT_HOST)],
                port=80,
                hostname=f"axis-{MAC.lower()}.local.",
                type="_axis-video._tcp.local.",
                name=f"AXIS M1065-LW - {MAC}._axis-video._tcp.local.",
                properties={
                    "_raw": {"macaddress": MAC.encode()},
                    "macaddress": MAC,
                },
            ),
            f"AXIS M1065-LW - {MAC}",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_requests")
async def test_discovery_flow(
    hass: HomeAssistant,
    source: str,
    discovery_info: BaseServiceInfo,
    expected_title: str,
) -> None:
    """Test the different discovery flows for new devices work."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, data=discovery_info, context={"source": source}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0].get("context", {}).get("configuration_url") == "http://1.2.3.4:80"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROTOCOL: "http",
            CONF_HOST: "1.2.3.4",
            CONF_USERNAME: "user",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_title
    assert result["data"] == {
        CONF_PROTOCOL: "http",
        CONF_HOST: "1.2.3.4",
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        CONF_PORT: 80,
        CONF_MODEL: "M1065-LW",
        CONF_NAME: expected_title,
        CONF_COMPANION: False,
    }
    assert result["result"].unique_id == dr.format_mac(MAC)

    assert result["data"][CONF_NAME] == expected_title


@pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        (
            SOURCE_DHCP,
            DhcpServiceInfo(
                hostname=f"axis-{MAC}",
                ip=DEFAULT_HOST,
                macaddress=DHCP_FORMATTED_MAC,
            ),
        ),
        (
            SOURCE_SSDP,
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                upnp={
                    "friendlyName": f"AXIS M1065-LW - {MAC}",
                    "serialNumber": MAC,
                    "presentationURL": f"http://{DEFAULT_HOST}:80/",
                },
            ),
        ),
        (
            SOURCE_ZEROCONF,
            ZeroconfServiceInfo(
                ip_address=ip_address(DEFAULT_HOST),
                ip_addresses=[ip_address(DEFAULT_HOST)],
                hostname="mock_hostname",
                name=f"AXIS M1065-LW - {MAC}._axis-video._tcp.local.",
                port=80,
                properties={"macaddress": MAC},
                type="mock_type",
            ),
        ),
    ],
)
async def test_discovered_device_already_configured(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    source: str,
    discovery_info: BaseServiceInfo,
) -> None:
    """Test that discovery doesn't setup already configured devices."""
    assert config_entry_setup.data[CONF_HOST] == DEFAULT_HOST

    result = await hass.config_entries.flow.async_init(
        DOMAIN, data=discovery_info, context={"source": source}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry_setup.data[CONF_HOST] == DEFAULT_HOST


@pytest.mark.parametrize(
    ("source", "discovery_info", "expected_port"),
    [
        (
            SOURCE_DHCP,
            DhcpServiceInfo(
                hostname=f"axis-{MAC}",
                ip="2.3.4.5",
                macaddress=DHCP_FORMATTED_MAC,
            ),
            80,
        ),
        (
            SOURCE_SSDP,
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                upnp={
                    "friendlyName": f"AXIS M1065-LW - {MAC}",
                    "serialNumber": MAC,
                    "presentationURL": "http://2.3.4.5:8080/",
                },
            ),
            80,
        ),
        (
            SOURCE_ZEROCONF,
            ZeroconfServiceInfo(
                ip_address=ip_address("2.3.4.5"),
                ip_addresses=[ip_address("2.3.4.5")],
                hostname="mock_hostname",
                name=f"AXIS M1065-LW - {MAC}._axis-video._tcp.local.",
                port=8080,
                properties={"macaddress": MAC},
                type="mock_type",
            ),
            80,
        ),
    ],
)
async def test_discovery_flow_updated_configuration(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    mock_requests: Callable[[str], None],
    source: str,
    discovery_info: BaseServiceInfo,
    expected_port: int,
) -> None:
    """Test that discovery flow update configuration with new parameters."""
    assert config_entry_setup.data == {
        CONF_HOST: DEFAULT_HOST,
        CONF_PORT: 80,
        CONF_USERNAME: "root",
        CONF_PASSWORD: "pass",
        CONF_MODEL: MODEL,
        CONF_NAME: NAME,
        CONF_COMPANION: False,
    }

    mock_requests("2.3.4.5")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, data=discovery_info, context={"source": source}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry_setup.data == {
        CONF_HOST: "2.3.4.5",
        CONF_PORT: expected_port,
        CONF_USERNAME: "root",
        CONF_PASSWORD: "pass",
        CONF_MODEL: MODEL,
        CONF_NAME: NAME,
        CONF_COMPANION: False,
    }


@pytest.mark.parametrize(
    "axis_oui",
    ["00408C", "ACCC8E", "B8A44F", "E82725"],
)
async def test_discovery_flow_allowed_oui(hass: HomeAssistant, axis_oui: str) -> None:
    """Test that discovery flow accepts Axis OUI."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            upnp={
                "friendlyName": f"AXIS M1065-LW - {axis_oui}",
                "serialNumber": f"{axis_oui}123456",
                "presentationURL": "http://2.3.4.5:8080/",
            },
        ),
        context={"source": SOURCE_SSDP},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


@pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        (
            SOURCE_DHCP,
            DhcpServiceInfo(
                hostname="",
                ip="",
                macaddress=dr.format_mac("01234567890").replace(":", ""),
            ),
        ),
        (
            SOURCE_SSDP,
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                upnp={
                    "friendlyName": "",
                    "serialNumber": "01234567890",
                    "presentationURL": "",
                },
            ),
        ),
        (
            SOURCE_ZEROCONF,
            ZeroconfServiceInfo(
                ip_address=None,
                ip_addresses=[],
                hostname="mock_hostname",
                name="",
                port=0,
                properties={"macaddress": "01234567890"},
                type="mock_type",
            ),
        ),
    ],
)
async def test_discovery_flow_ignore_non_axis_device(
    hass: HomeAssistant, source: str, discovery_info: BaseServiceInfo
) -> None:
    """Test that discovery flow ignores devices with non Axis OUI."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, data=discovery_info, context={"source": source}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_axis_device"


@pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        (
            SOURCE_DHCP,
            DhcpServiceInfo(
                hostname=f"axis-{MAC}",
                ip="169.254.3.4",
                macaddress=DHCP_FORMATTED_MAC,
            ),
        ),
        (
            SOURCE_SSDP,
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                upnp={
                    "friendlyName": f"AXIS M1065-LW - {MAC}",
                    "serialNumber": MAC,
                    "presentationURL": "http://169.254.3.4:80/",
                },
            ),
        ),
        (
            SOURCE_ZEROCONF,
            ZeroconfServiceInfo(
                ip_address=ip_address("169.254.3.4"),
                ip_addresses=[ip_address("169.254.3.4")],
                hostname="mock_hostname",
                name=f"AXIS M1065-LW - {MAC}._axis-video._tcp.local.",
                port=80,
                properties={"macaddress": MAC},
                type="mock_type",
            ),
        ),
    ],
)
async def test_discovery_flow_ignore_link_local_address(
    hass: HomeAssistant, source: str, discovery_info: BaseServiceInfo
) -> None:
    """Test that discovery flow ignores devices with link local addresses."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, data=discovery_info, context={"source": source}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "link_local_address"


async def test_option_flow(
    hass: HomeAssistant, config_entry_setup: MockConfigEntry
) -> None:
    """Test config flow options."""
    assert CONF_STREAM_PROFILE not in config_entry_setup.options
    assert CONF_VIDEO_SOURCE not in config_entry_setup.options

    result = await hass.config_entries.options.async_init(config_entry_setup.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "configure_stream"
    assert set(result["data_schema"].schema[CONF_STREAM_PROFILE].container) == {
        DEFAULT_STREAM_PROFILE,
        "profile_1",
        "profile_2",
    }
    assert set(result["data_schema"].schema[CONF_VIDEO_SOURCE].container) == {
        DEFAULT_VIDEO_SOURCE,
        1,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_STREAM_PROFILE: "profile_1", CONF_VIDEO_SOURCE: 1},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_STREAM_PROFILE: "profile_1",
        CONF_VIDEO_SOURCE: 1,
    }
    assert config_entry_setup.options[CONF_STREAM_PROFILE] == "profile_1"
    assert config_entry_setup.options[CONF_VIDEO_SOURCE] == 1
