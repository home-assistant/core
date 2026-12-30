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


async def test_show_set_form(hass: HomeAssistant) -> None:
    """Test that the setup form is served."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=config_entries.ConfigFlowContext(source=config_entries.SOURCE_USER),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=None,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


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
    hass: HomeAssistant, requests_mock: requests_mock.Mocker, login_requests_mock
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


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_success(hass: HomeAssistant, login_requests_mock, scheme: str) -> None:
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

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == user_input[CONF_URL]
    assert result["data"][CONF_USERNAME] == user_input[CONF_USERNAME]
    assert result["data"][CONF_PASSWORD] == user_input[CONF_PASSWORD]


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


@pytest.mark.parametrize(
    (
        "requests_mock_request_kwargs",
        "upnp_data",
        "expected_result",
        "expected_unique_id",
    ),
    [
        (
            {
                "method": ANY,
                "url": f"{FIXTURE_USER_INPUT[CONF_URL]}api/device/basic_information",
                "text": "<response><devicename>Mock device</devicename></response>",
            },
            {
                ATTR_UPNP_FRIENDLY_NAME: "Mobile Wi-Fi",
                ATTR_UPNP_SERIAL: "00000000",
            },
            {
                "type": FlowResultType.FORM,
                "step_id": "user",
                "errors": {},
            },
            "00000000",
        ),
        (
            {
                "method": ANY,
                "url": f"{FIXTURE_USER_INPUT[CONF_URL]}api/device/basic_information",
                "text": "<error><code>100002</code><message/></error>",
            },
            {
                ATTR_UPNP_FRIENDLY_NAME: "Mobile Wi-Fi",
                # No ATTR_UPNP_SERIAL
            },
            {
                "type": FlowResultType.FORM,
                "step_id": "user",
                "errors": {},
            },
            "uuid:XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX",
        ),
        (
            {
                "method": ANY,
                "url": f"{FIXTURE_USER_INPUT[CONF_URL]}api/device/basic_information",
                "exc": Exception("Something unexpected"),
            },
            {
                # Does not matter
            },
            {
                "type": FlowResultType.ABORT,
                "reason": "unsupported_device",
            },
            "uuid:XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX",
        ),
    ],
)
async def test_ssdp(
    hass: HomeAssistant,
    login_requests_mock,
    requests_mock_request_kwargs,
    upnp_data,
    expected_result,
    expected_unique_id: str,
) -> None:
    """Test SSDP discovery initiates config properly."""
    url = FIXTURE_USER_INPUT[CONF_URL][:-1]  # strip trailing slash for appending port
    context = config_entries.ConfigFlowContext(source=config_entries.SOURCE_SSDP)
    login_requests_mock.request(**requests_mock_request_kwargs)
    service_info = SsdpServiceInfo(
        ssdp_usn="mock_usn",
        ssdp_st="upnp:rootdevice",
        ssdp_location=f"{url}:60957/rootDesc.xml",
        upnp={
            ATTR_UPNP_DEVICE_TYPE: (
                "urn:schemas-upnp-org:device:InternetGatewayDevice:1"
            ),
            ATTR_UPNP_MANUFACTURER: "Huawei",
            ATTR_UPNP_MANUFACTURER_URL: "http://www.huawei.com/",
            ATTR_UPNP_MODEL_NAME: "Huawei router",
            ATTR_UPNP_MODEL_NUMBER: "12345678",
            ATTR_UPNP_PRESENTATION_URL: url,
            ATTR_UPNP_UDN: "uuid:XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX",
            **upnp_data,
        },
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context=context,
        data=service_info,
    )

    for k, v in expected_result.items():
        assert result[k] == v  # type: ignore[literal-required] # expected is a subset
    # pylint: disable-next=home-assistant-test-non-deterministic
    if result.get("data_schema"):
        assert result["data_schema"] is not None
        assert result["data_schema"]({})[CONF_URL] == url + "/"

    if result["type"] is FlowResultType.ABORT:
        return

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text="<response>OK</response>",
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == service_info.upnp[ATTR_UPNP_MODEL_NAME]
    assert result["result"].data[CONF_UPNP_UDN] == service_info.upnp[ATTR_UPNP_UDN]
    assert result["result"].unique_id == expected_unique_id


@pytest.mark.parametrize(
    ("login_response_text", "expected_result", "expected_entry_data"),
    [
        (
            "<response>OK</response>",
            {
                "type": FlowResultType.ABORT,
                "reason": "reauth_successful",
            },
            FIXTURE_USER_INPUT,
        ),
        (
            f"<error><code>{LoginErrorEnum.PASSWORD_WRONG}</code><message/></error>",
            {
                "type": FlowResultType.FORM,
                "errors": {CONF_PASSWORD: "incorrect_password"},
                "step_id": "reauth_confirm",
            },
            {**FIXTURE_USER_INPUT, CONF_PASSWORD: "invalid-password"},
        ),
    ],
)
async def test_reauth(
    hass: HomeAssistant,
    login_requests_mock,
    login_response_text,
    expected_result,
    expected_entry_data,
) -> None:
    """Test reauth."""
    mock_entry_data = {
        **FIXTURE_USER_INPUT,
        CONF_PASSWORD: "invalid-password",
        CONF_MAC: [],
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        unique_id=FIXTURE_UNIQUE_ID,
        data=mock_entry_data,
        title="Reauth canary",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["data_schema"] is not None
    assert result["data_schema"]({}) == {
        CONF_USERNAME: mock_entry_data[CONF_USERNAME],
        CONF_PASSWORD: mock_entry_data[CONF_PASSWORD],
    }
    assert not result["errors"]

    login_requests_mock.request(
        ANY,
        f"{FIXTURE_USER_INPUT[CONF_URL]}api/user/login",
        text=login_response_text,
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: FIXTURE_USER_INPUT[CONF_USERNAME],
            CONF_PASSWORD: FIXTURE_USER_INPUT[CONF_PASSWORD],
        },
    )
    await hass.async_block_till_done()

    for k, v in expected_result.items():
        assert result[k] == v  # type: ignore[literal-required] # expected is a subset
    for k, v in expected_entry_data.items():
        assert entry.data[k] == v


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
