"""Test the flume config flow."""

from collections.abc import Generator
from contextlib import contextmanager
from http import HTTPStatus
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant import config_entries
from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import (
    BRIDGE_DEVICE,
    DEVICE_LIST,
    DEVICE_LIST_URL,
    TOKEN_URL,
    USER_ID,
    calls_to,
    encode_access_token,
    mock_login,
    sequence,
)

VALIDATION_ERRORS = [
    ({"exc": TimeoutError()}, "cannot_connect"),
    (
        {"json": {"data": [], "pagination": {"next": f"/users/{USER_ID}/devices"}}},
        "unknown",
    ),
]


@contextmanager
def _patch_device_list(aioclient_mock: AiohttpClientMocker) -> Generator[None]:
    """Return a device list and patch the entry setup."""
    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.request(
        "GET", DEVICE_LIST_URL, status=HTTPStatus.OK, json={"data": DEVICE_LIST}
    )
    with patch("homeassistant.components.flume.async_setup_entry", return_value=None):
        yield


@pytest.mark.usefixtures("access_token", "device_list")
async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form and can setup from user input."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.flume.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_CLIENT_ID: "client_id",
                CONF_CLIENT_SECRET: "client_secret",
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "test-username"
    assert result2["data"] == {
        CONF_USERNAME: "test-username",
        CONF_PASSWORD: "test-password",
        CONF_CLIENT_ID: "client_id",
        CONF_CLIENT_SECRET: "client_secret",
    }
    assert result2["result"].unique_id == "test-username"
    assert len(mock_setup_entry.mock_calls) == 1


async def test_invalid_username(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Reject an unsafe username before requesting credentials from Flume."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    data = {
        CONF_USERNAME: "a/b",
        CONF_PASSWORD: "test-password",
        CONF_CLIENT_ID: "client_id",
        CONF_CLIENT_SECRET: "client_secret",
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    assert result["errors"] == {CONF_USERNAME: "invalid_username"}
    assert not aioclient_mock.mock_calls

    with _patch_device_list(aioclient_mock):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**data, CONF_USERNAME: "test-username"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "test-username"


@pytest.mark.usefixtures("access_token")
async def test_form_invalid_auth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test we handle invalid auth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        status=HTTPStatus.UNAUTHORIZED,
        json={"message": "Failure"},
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_CLIENT_ID: "client_id",
            CONF_CLIENT_SECRET: "client_secret",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"password": "invalid_auth"}

    with _patch_device_list(aioclient_mock):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_CLIENT_ID: "client_id",
                CONF_CLIENT_SECRET: "client_secret",
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("access_token")
@pytest.mark.parametrize(("failure", "error"), VALIDATION_ERRORS)
async def test_form_validation_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, failure: dict, error: str
) -> None:
    """Let the user retry discovery after a timeout or a pagination loop."""
    aioclient_mock.get(DEVICE_LIST_URL, **failure)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_CLIENT_ID: "client_id",
            CONF_CLIENT_SECRET: "client_secret",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": error}

    with _patch_device_list(aioclient_mock):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_CLIENT_ID: "client_id",
                CONF_CLIENT_SECRET: "client_secret",
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("access_token", "device_list_unauthorized")
async def test_reauth(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Test we can reauth."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "test@test.org",
            CONF_CLIENT_ID: "client_id",
            CONF_CLIENT_SECRET: "client_secret",
        },
        unique_id="test@test.org",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PASSWORD: "test-password",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"password": "invalid_auth"}

    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        exc=TimeoutError(),
    )

    result3 = await hass.config_entries.flow.async_configure(
        result2["flow_id"], {CONF_PASSWORD: "test-password"}
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["errors"] == {"base": "cannot_connect"}

    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        status=HTTPStatus.OK,
        json={
            "data": DEVICE_LIST,
        },
    )

    with (
        patch(
            "homeassistant.components.flume.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {
                CONF_PASSWORD: "test-password",
            },
        )

    assert mock_setup_entry.called
    assert result4["type"] is FlowResultType.ABORT
    assert result4["reason"] == "reauth_successful"


@pytest.mark.usefixtures("access_token")
async def test_form_no_devices(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a device list response that contains no values will raise an error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        status=HTTPStatus.OK,
        json={"data": []},
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_CLIENT_ID: "client_id",
            CONF_CLIENT_SECRET: "client_secret",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    with _patch_device_list(aioclient_mock):
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "test-username",
                CONF_PASSWORD: "test-password",
                CONF_CLIENT_ID: "client_id",
                CONF_CLIENT_SECRET: "client_secret",
            },
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(("failure", "error"), VALIDATION_ERRORS)
async def test_reauth_with_cached_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
    failure: dict,
    error: str,
) -> None:
    """Only publish a new password grant after successful device validation."""
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    saved = {"access_token": encode_access_token(), "refresh_token": "valid"}
    await hass.async_add_executor_job(path.write_text, json.dumps(saved))
    aioclient_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    flow = await config_entry.start_reauth_flow(hass)
    replacement = {
        "access_token": encode_access_token(expires_in=3600),
        "refresh_token": "new",
    }
    aioclient_mock.clear_requests()
    aioclient_mock.post(TOKEN_URL, json={"data": [replacement]})
    aioclient_mock.get(
        DEVICE_LIST_URL,
        side_effect=sequence(failure, {"json": {"data": [BRIDGE_DEVICE]}}),
    )
    failed = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    assert failed["errors"] == {"base": error}
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == saved
    assert config_entry.state is config_entries.ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert config_entry.state is config_entries.ConfigEntryState.LOADED
    assert len(calls_to(aioclient_mock, TOKEN_URL)) == 2
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["grant_type"] == "password"
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["password"] == "new-password"
    assert (
        calls_to(aioclient_mock, DEVICE_LIST_URL)[-1][3]["Authorization"]
        == f"Bearer {replacement['access_token']}"
    )
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement
