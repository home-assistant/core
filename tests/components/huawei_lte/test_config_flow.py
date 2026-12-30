"""Tests for the Huawei LTE config flow."""

from typing import Any
from unittest.mock import patch
from urllib.parse import urlparse, urlunparse

from huawei_lte_api.enums.client import ResponseCodeEnum
from huawei_lte_api.enums.user import LoginErrorEnum, LoginStateEnum, PasswordTypeEnum
import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests.exceptions
from requests.exceptions import ConnectionError
import requests_mock
from requests_mock import ANY

from homeassistant import config_entries
from homeassistant.components.huawei_lte.const import (
    CONF_UNAUTHENTICATED_MODE,
    CONF_UPNP_UDN,
    DOMAIN,
)
from homeassistant.const import (
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_RECIPIENT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_DEVICE_TYPE,
    ATTR_UPNP_FRIENDLY_NAME,
    ATTR_UPNP_MANUFACTURER,
    ATTR_UPNP_MANUFACTURER_URL,
    ATTR_UPNP_MODEL_NAME,
    ATTR_UPNP_MODEL_NUMBER,
    ATTR_UPNP_PRESENTATION_URL,
    ATTR_UPNP_SERIAL,
    ATTR_UPNP_UDN,
    SsdpServiceInfo,
)

FIXTURE_UNIQUE_ID = "SERIALNUMBER"

FIXTURE_USER_INPUT: dict[str, Any] = {
    CONF_URL: "http://192.168.1.1/",
    CONF_VERIFY_SSL: False,
    CONF_USERNAME: "admin",
    CONF_PASSWORD: "secret",
}

FIXTURE_USER_INPUT_OPTIONS = {
    CONF_NAME: DOMAIN,
    CONF_RECIPIENT: ["+15555551234"],
}


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_success(
    hass: HomeAssistant, login_requests_mock: requests_mock.Mocker, scheme: str
) -> None:
    """Test successful flow provides entry creation data."""
    user_input = {
        **FIXTURE_USER_INPUT,
        CONF_URL: urlunparse(
            urlparse(FIXTURE_USER_INPUT[CONF_URL])._replace(scheme=scheme)
        ),
    }

    login_requests_mock.request(
        ANY,
        f"{user_input[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    login_requests_mock.request(
        ANY,
        f"{user_input[CONF_URL]}api/device/information",
        text=f"<response><SerialNumber>{FIXTURE_UNIQUE_ID}</SerialNumber></response>",
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=user_input,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == FIXTURE_UNIQUE_ID
    assert result["data"][CONF_URL] == user_input[CONF_URL]
    assert result["data"][CONF_USERNAME] == user_input[CONF_USERNAME]
    assert result["data"][CONF_PASSWORD] == user_input[CONF_PASSWORD]


async def test_disconnect_error(
    hass: HomeAssistant,
    login_requests_mock: requests_mock.Mocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing logout does not prevent setting up the entry."""
    url = FIXTURE_USER_INPUT[CONF_URL]
    login_requests_mock.request(
        ANY, f"{url}api/user/login", text="<response>OK</response>"
    )
    login_requests_mock.request(
        ANY,
        f"{url}api/device/information",
        text=f"<response><SerialNumber>{FIXTURE_UNIQUE_ID}</SerialNumber></response>",
    )
    login_requests_mock.request(
        ANY,
        f"{url}api/user/logout",
        text=(
            "<error><code>"
            f"{ResponseCodeEnum.ERROR_SYSTEM_UNKNOWN}"
            "</code><message/></error>"
        ),
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=FIXTURE_USER_INPUT,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == FIXTURE_UNIQUE_ID
    assert "Disconnect error" in caplog.text


async def test_urlize_plain_host(
    hass: HomeAssistant, requests_mock: requests_mock.Mocker
) -> None:
    """Test that plain host or IP gets converted to a URL."""
    requests_mock.request(ANY, ANY, exc=ConnectionError())
    host = "192.168.100.1"
    user_input = {**FIXTURE_USER_INPUT, CONF_URL: host}
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=user_input,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    # The form comes back offering the URL the plain host was turned into
    schema = result["data_schema"].schema
    url_key = next(key for key in schema if key == CONF_URL)
    assert url_key.default() == f"http://{host}/"


async def test_already_configured(
    hass: HomeAssistant,
    requests_mock: requests_mock.Mocker,
    login_requests_mock: requests_mock.Mocker,
) -> None:
    """Test we reject already configured devices."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=FIXTURE_UNIQUE_ID,
        data=FIXTURE_USER_INPUT,
        title="Already configured",
    ).add_to_hass(hass)

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/device/information",
        text=f"<response><SerialNumber>{FIXTURE_UNIQUE_ID}</SerialNumber></response>",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=FIXTURE_USER_INPUT,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("exception", "errors", "data_patch"),
    [
        (ConnectionError(), {CONF_URL: "unknown"}, {}),
        (requests.exceptions.SSLError(), {CONF_URL: "ssl_error_try_plain"}, {}),
        (
            requests.exceptions.SSLError(),
            {CONF_URL: "ssl_error_try_unverified"},
            {CONF_VERIFY_SSL: True},
        ),
    ],
)
async def test_connection_errors(
    hass: HomeAssistant,
    requests_mock: requests_mock.Mocker,
    exception: Exception,
    errors: dict[str, str],
    data_patch: dict[str, Any],
) -> None:
    """Test we show user form on various errors."""
    requests_mock.request(ANY, ANY, exc=exception)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=FIXTURE_USER_INPUT | data_patch,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == errors

    _mock_login_requests(requests_mock).request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=FIXTURE_USER_INPUT | data_patch,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


def _mock_login_requests(requests_mock: requests_mock.Mocker) -> requests_mock.Mocker:
    """Set up a requests_mock with base mocks for login tests."""
    https_url = urlunparse(
        urlparse(FIXTURE_USER_INPUT[CONF_URL])._replace(scheme="https")
    )
    for url in FIXTURE_USER_INPUT[CONF_URL], https_url:
        requests_mock.request(ANY, url, text='<meta name="csrf_token" content="x"/>')
        requests_mock.request(
            ANY,
            f"{url}api/user/challenge_login",
            text=(
                "<error><code>"
                f"{ResponseCodeEnum.ERROR_SYSTEM_NO_SUPPORT}"
                "</code><message/></error>"
            ),
        )
        requests_mock.request(
            ANY,
            f"{url}api/user/state-login",
            text=(
                f"<response><State>{LoginStateEnum.LOGGED_OUT}</State>"
                f"<password_type>{PasswordTypeEnum.SHA256}</password_type></response>"
            ),
        )
        requests_mock.request(
            ANY,
            f"{url}api/user/logout",
            text="<response>OK</response>",
        )
        for endpoint in (
            "device/information",
            "device/basic_information",
            "wlan/multi-basic-settings",
        ):
            requests_mock.request(
                ANY,
                f"{url}api/{endpoint}",
                text=(
                    "<error><code>"
                    f"{ResponseCodeEnum.ERROR_SYSTEM_NO_SUPPORT}"
                    "</code><message/></error>"
                ),
            )
    return requests_mock


@pytest.fixture
def login_requests_mock(requests_mock: requests_mock.Mocker) -> requests_mock.Mocker:
    """Set up a requests_mock with base mocks for login tests."""
    return _mock_login_requests(requests_mock)


@pytest.mark.parametrize(
    ("request_outcome", "fixture_override", "errors"),
    [
        (
            {
                "text": (
                    "<error><code>"
                    f"{LoginErrorEnum.USERNAME_WRONG}"
                    "</code><message/></error>"
                ),
            },
            {},
            {CONF_USERNAME: "incorrect_username"},
        ),
        (
            {
                "text": (
                    "<error><code>"
                    f"{LoginErrorEnum.PASSWORD_WRONG}"
                    "</code><message/></error>"
                ),
            },
            {},
            {CONF_PASSWORD: "incorrect_password"},
        ),
        (
            {
                "text": (
                    "<error><code>"
                    f"{LoginErrorEnum.USERNAME_PWD_WRONG}"
                    "</code><message/></error>"
                ),
            },
            {},
            {CONF_USERNAME: "invalid_auth"},
        ),
        (
            {
                "text": (
                    "<error><code>"
                    f"{LoginErrorEnum.USERNAME_PWD_OVERRUN}"
                    "</code><message/></error>"
                ),
            },
            {},
            {"base": "login_attempts_exceeded"},
        ),
        (
            {
                "text": (
                    "<error><code>"
                    f"{ResponseCodeEnum.ERROR_SYSTEM_UNKNOWN}"
                    "</code><message/></error>"
                ),
            },
            {},
            {"base": "response_error"},
        ),
        ({}, {CONF_URL: "/foo/bar"}, {CONF_URL: "invalid_url"}),
        (
            {
                "exc": requests.exceptions.Timeout,
            },
            {},
            {CONF_URL: "connection_timeout"},
        ),
    ],
)
async def test_login_error(
    hass: HomeAssistant,
    login_requests_mock: requests_mock.Mocker,
    request_outcome: dict[str, Any],
    fixture_override: dict[str, str],
    errors: dict[str, str],
) -> None:
    """Test we show user form with appropriate error on response failure."""
    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        **request_outcome,
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**FIXTURE_USER_INPUT, **fixture_override},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == errors

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=FIXTURE_USER_INPUT,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "request_outcome",
    [
        pytest.param(
            {
                "text": (
                    "<error><code>"
                    f"{ResponseCodeEnum.ERROR_SYSTEM_NO_SUPPORT}"
                    "</code><message/></error>"
                )
            },
            id="response_error",
        ),
        pytest.param({"exc": ConnectionError}, id="connection_error"),
        pytest.param({"text": "<response>"}, id="malformed_xml"),
        pytest.param({"text": "{"}, id="malformed_json"),
    ],
)
async def test_device_information_fallback(
    hass: HomeAssistant,
    login_requests_mock: requests_mock.Mocker,
    request_outcome: dict[str, Any],
) -> None:
    """Test basic information is used if device information cannot be fetched."""
    url = FIXTURE_USER_INPUT[CONF_URL]
    login_requests_mock.request(
        ANY, f"{url}api/user/login", text="<response>OK</response>"
    )
    login_requests_mock.request(ANY, f"{url}api/device/information", **request_outcome)
    login_requests_mock.request(
        ANY,
        f"{url}api/device/basic_information",
        text="<response><devicename>Mock device</devicename></response>",
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=FIXTURE_USER_INPUT,
        )
        await hass.async_block_till_done()

    # Without a serial number there is no unique ID to check
    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Mock device"


async def test_unexpected_device_information_error(
    hass: HomeAssistant, login_requests_mock: requests_mock.Mocker
) -> None:
    """Test an unexpected error is not swallowed and the session is logged out."""
    url = FIXTURE_USER_INPUT[CONF_URL]
    login_requests_mock.request(
        ANY, f"{url}api/user/login", text="<response>OK</response>"
    )
    login_requests_mock.request(
        ANY, f"{url}api/device/information", exc=RuntimeError("Unexpected")
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
    )

    with pytest.raises(RuntimeError):
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=FIXTURE_USER_INPUT,
        )

    assert login_requests_mock.request_history[-1].url == f"{url}api/user/logout"


def _ssdp_service_info(upnp_data: dict[str, str]) -> SsdpServiceInfo:
    """Return SSDP discovery info of a router."""
    url = FIXTURE_USER_INPUT[CONF_URL][:-1]  # strip trailing slash for appending port
    return SsdpServiceInfo(
        ssdp_usn="mock_usn",
        ssdp_st="upnp:rootdevice",
        ssdp_location=f"{url}:60957/rootDesc.xml",
        upnp={
            ATTR_UPNP_DEVICE_TYPE: "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
            ATTR_UPNP_MANUFACTURER: "Huawei",
            ATTR_UPNP_MANUFACTURER_URL: "http://www.huawei.com/",
            ATTR_UPNP_MODEL_NAME: "Huawei router",
            ATTR_UPNP_MODEL_NUMBER: "12345678",
            ATTR_UPNP_PRESENTATION_URL: url,
            ATTR_UPNP_UDN: "uuid:XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX",
            **upnp_data,
        },
    )


@pytest.mark.parametrize(
    ("basic_information", "upnp_data", "expected_unique_id"),
    [
        pytest.param(
            "<response><devicename>Mock device</devicename></response>",
            {
                ATTR_UPNP_FRIENDLY_NAME: "Mobile Wi-Fi",
                ATTR_UPNP_SERIAL: "00000000",
            },
            "00000000",
            id="serial",
        ),
        pytest.param(
            "<error><code>100002</code><message/></error>",
            {ATTR_UPNP_FRIENDLY_NAME: "Mobile Wi-Fi"},
            "uuid:XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX",
            id="udn",
        ),
    ],
)
async def test_ssdp(
    hass: HomeAssistant,
    login_requests_mock: requests_mock.Mocker,
    basic_information: str,
    upnp_data: dict[str, str],
    expected_unique_id: str,
) -> None:
    """Test SSDP discovery initiates config properly."""
    url = FIXTURE_USER_INPUT[CONF_URL]
    login_requests_mock.request(
        ANY, f"{url}api/device/basic_information", text=basic_information
    )
    service_info = _ssdp_service_info(upnp_data)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_SSDP),
        data=service_info,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    assert result["data_schema"] is not None
    assert result["data_schema"]({})[CONF_URL] == url

    login_requests_mock.request(
        ANY, f"{url}api/user/login", text="<response>OK</response>"
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == service_info.upnp[ATTR_UPNP_MODEL_NAME]
    assert result["result"].data[CONF_UPNP_UDN] == service_info.upnp[ATTR_UPNP_UDN]
    assert result["result"].unique_id == expected_unique_id


async def test_ssdp_login_error(
    hass: HomeAssistant, login_requests_mock: requests_mock.Mocker
) -> None:
    """Test the discovery flow recovers after a failed login."""
    url = FIXTURE_USER_INPUT[CONF_URL]
    login_requests_mock.request(
        ANY,
        f"{url}api/device/basic_information",
        text="<response><devicename>Mock device</devicename></response>",
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_SSDP),
        data=_ssdp_service_info({ATTR_UPNP_SERIAL: FIXTURE_UNIQUE_ID}),
    )

    login_requests_mock.request(
        ANY,
        f"{url}api/user/login",
        text=f"<error><code>{LoginErrorEnum.PASSWORD_WRONG}</code><message/></error>",
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={**FIXTURE_USER_INPUT, CONF_PASSWORD: "wrong-password"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_PASSWORD: "incorrect_password"}

    login_requests_mock.request(
        ANY, f"{url}api/user/login", text="<response>OK</response>"
    )
    with (
        patch("homeassistant.components.huawei_lte.async_setup"),
        patch("homeassistant.components.huawei_lte.async_setup_entry"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input=FIXTURE_USER_INPUT,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == FIXTURE_UNIQUE_ID


async def test_ssdp_unsupported_device(
    hass: HomeAssistant, login_requests_mock: requests_mock.Mocker
) -> None:
    """Test SSDP discovery of a device without a compatible API is aborted."""
    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/device/basic_information",
        exc=Exception("Something unexpected"),
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_SSDP),
        data=_ssdp_service_info({}),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"


async def test_ssdp_already_configured(hass: HomeAssistant) -> None:
    """Test SSDP discovery of a configured device updates its URL and UDN."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=FIXTURE_UNIQUE_ID,
        data={**FIXTURE_USER_INPUT, CONF_URL: "http://192.168.1.2/"},
    )
    entry.add_to_hass(hass)
    service_info = _ssdp_service_info({ATTR_UPNP_SERIAL: FIXTURE_UNIQUE_ID})

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_SSDP),
        data=service_info,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_URL] == FIXTURE_USER_INPUT[CONF_URL]
    assert entry.data[CONF_UPNP_UDN] == service_info.upnp[ATTR_UPNP_UDN]


def _add_reauth_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add a config entry with an outdated password."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        unique_id=FIXTURE_UNIQUE_ID,
        data={**FIXTURE_USER_INPUT, CONF_PASSWORD: "invalid-password", CONF_MAC: []},
        title="Reauth canary",
    )
    entry.add_to_hass(hass)
    return entry


async def test_reauth(
    hass: HomeAssistant, login_requests_mock: requests_mock.Mocker
) -> None:
    """Test reauth."""
    entry = _add_reauth_entry(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["data_schema"] is not None
    assert result["data_schema"]({}) == {
        CONF_USERNAME: FIXTURE_USER_INPUT[CONF_USERNAME],
        CONF_PASSWORD: "invalid-password",
    }
    assert not result["errors"]

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    with patch("homeassistant.components.huawei_lte.async_setup_entry"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: FIXTURE_USER_INPUT[CONF_USERNAME],
                CONF_PASSWORD: FIXTURE_USER_INPUT[CONF_PASSWORD],
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**FIXTURE_USER_INPUT, CONF_MAC: []}


async def test_reauth_wrong_password(
    hass: HomeAssistant, login_requests_mock: requests_mock.Mocker
) -> None:
    """Test reauth recovers after a wrong password."""
    entry = _add_reauth_entry(hass)
    result = await entry.start_reauth_flow(hass)
    user_input = {
        CONF_USERNAME: FIXTURE_USER_INPUT[CONF_USERNAME],
        CONF_PASSWORD: FIXTURE_USER_INPUT[CONF_PASSWORD],
    }

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text=f"<error><code>{LoginErrorEnum.PASSWORD_WRONG}</code><message/></error>",
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**user_input, CONF_PASSWORD: "wrong-password"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {CONF_PASSWORD: "incorrect_password"}
    assert entry.data[CONF_PASSWORD] == "invalid-password"

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    with patch("homeassistant.components.huawei_lte.async_setup_entry"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == FIXTURE_USER_INPUT[CONF_PASSWORD]


async def test_options(hass: HomeAssistant) -> None:
    """Test options produce expected data."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={**FIXTURE_USER_INPUT, CONF_MAC: []},
        options=FIXTURE_USER_INPUT_OPTIONS,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    recipient = "+15555550000"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={CONF_RECIPIENT: recipient}
    )
    assert result["data"][CONF_NAME] == DOMAIN
    assert result["data"][CONF_RECIPIENT] == [recipient]
    assert result["data"][CONF_UNAUTHENTICATED_MODE] is False
