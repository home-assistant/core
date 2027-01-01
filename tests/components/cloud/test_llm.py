"""Tests for the cloud LLM tools."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

from hass_nabucasa.iot_base import DisconnectReason
from hass_nabucasa.remote import CertificateStatus
import probatio
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.alexa import errors as alexa_errors
from homeassistant.components.cloud.const import DOMAIN
from homeassistant.components.cloud.prefs import CloudPreferences
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

GET_STATUS_TOOL = "cloud__get_status"
UPDATE_PREFERENCES_TOOL = "cloud__update_preferences"
ALEXA_CONFIG = "homeassistant.components.cloud.alexa_config.CloudAlexaConfig"


@pytest.fixture
async def setup_cloud(hass: HomeAssistant, cloud: MagicMock) -> None:
    """Set up the cloud integration without a login."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    assert await async_setup_component(hass, "llm", {})
    await hass.async_block_till_done()
    cloud.expiration_date = datetime(2027, 1, 1, tzinfo=UTC)


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


@pytest.mark.usefixtures("setup_cloud")
async def test_tool_exposure(
    hass: HomeAssistant, hass_admin_user: MockUser, snapshot: SnapshotAssertion
) -> None:
    """Test the tools are only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [GET_STATUS_TOOL, UPDATE_PREFERENCES_TOOL]
    assert {
        tool.name: {
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in tools
    } == snapshot


@pytest.mark.usefixtures("setup_cloud")
async def test_get_status_logged_out(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the status of an instance without a login."""
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    tool_result = await llm_api.async_call_tool(llm.ToolInput(GET_STATUS_TOOL, {}))

    assert tool_result == llm.ToolResult(data={"logged_in": False})


@pytest.mark.usefixtures("setup_cloud")
async def test_get_status(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    cloud: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the status of an instance with a login."""
    await cloud.login("test-user", "test-pass")
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    tool_result = await llm_api.async_call_tool(llm.ToolInput(GET_STATUS_TOOL, {}))

    assert tool_result.error is False
    assert tool_result.data == snapshot


@pytest.mark.usefixtures("setup_cloud")
async def test_get_status_remote_access(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    cloud: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the status with remote access, a webhook and a lost connection."""
    await cloud.login("test-user", "test-pass")
    prefs: CloudPreferences = cloud.client.prefs
    await prefs.async_update(
        remote_enabled=True,
        google_secure_devices_pin="1234",
        cloudhooks={
            "secret-id": {
                "webhook_id": "secret-id",
                "cloudhook_id": "secret-cloudhook-id",
                "cloudhook_url": "https://hooks.example.com/secret",
                "managed": True,
            }
        },
    )
    cloud.remote.is_connected = True
    cloud.remote.instance_domain = "home.ui.example.com"
    cloud.remote.certificate_status = CertificateStatus.READY
    cloud.remote.certificate = MagicMock(
        expire_date=datetime(2027, 3, 1, tzinfo=UTC), fingerprint="secret-fingerprint"
    )
    cloud.iot.state = "disconnected"
    cloud.iot.last_disconnect_reason = DisconnectReason(False, "Connection lost")
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    tool_result = await llm_api.async_call_tool(llm.ToolInput(GET_STATUS_TOOL, {}))

    assert tool_result.data == snapshot
    assert "secret" not in str(tool_result.data)
    assert "1234" not in str(tool_result.data)
    assert "hello@home-assistant.io" not in str(tool_result.data)


@pytest.mark.usefixtures("setup_cloud")
async def test_get_status_remote_backend_not_loaded(
    hass: HomeAssistant, hass_admin_user: MockUser, cloud: MagicMock
) -> None:
    """Test the status has the saved URL while the remote backend is not loaded."""
    await cloud.login("test-user", "test-pass")
    prefs: CloudPreferences = cloud.client.prefs
    await prefs.async_update(remote_domain="home.ui.example.com")
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    tool_result = await llm_api.async_call_tool(llm.ToolInput(GET_STATUS_TOOL, {}))

    assert tool_result.data["remote"]["url"] == "https://home.ui.example.com"


async def test_update_preferences(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    setup_cloud: None,
    hass_admin_user: MockUser,
    cloud: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test only the given preferences change."""
    aioclient_mock.post("http://example.com/alexa_endpoint")
    await cloud.login("test-user", "test-pass")
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    tool_result = await llm_api.async_call_tool(
        llm.ToolInput(
            UPDATE_PREFERENCES_TOOL,
            {
                "alexa_enabled": False,
                "google_report_state": False,
                "remote_allow_remote_enable": False,
                "cloud_ice_servers_enabled": False,
                "tts_language": "nl-NL",
                "tts_voice": "ColetteNeural",
            },
        )
    )

    assert tool_result.error is False
    assert tool_result.data == snapshot
    prefs: CloudPreferences = cloud.client.prefs
    assert prefs.alexa_enabled is False
    assert prefs.google_enabled is True
    assert prefs.tts_default_voice == ("nl-NL", "ColetteNeural")


@pytest.mark.usefixtures("setup_cloud")
async def test_update_preferences_alexa_report_state(
    hass: HomeAssistant, hass_admin_user: MockUser, cloud: MagicMock
) -> None:
    """Test Alexa state reporting is turned on with a valid token."""
    await cloud.login("test-user", "test-pass")
    prefs: CloudPreferences = cloud.client.prefs
    await prefs.async_update(alexa_report_state=False)
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    with (
        patch(f"{ALEXA_CONFIG}.async_sync_entities"),
        patch(f"{ALEXA_CONFIG}.async_get_access_token"),
        patch(f"{ALEXA_CONFIG}.set_authorized") as set_authorized,
    ):
        tool_result = await llm_api.async_call_tool(
            llm.ToolInput(UPDATE_PREFERENCES_TOOL, {"alexa_report_state": True})
        )
        await hass.async_block_till_done()

    assert tool_result.data["alexa_report_state"] is True
    set_authorized.assert_called_once_with(True)


@pytest.mark.parametrize(
    ("token_error", "error", "authorized_calls"),
    [
        pytest.param(
            alexa_errors.RequireRelink,
            "must link the Home Assistant skill again",
            [False],
            id="relink",
        ),
        pytest.param(
            TimeoutError,
            "Timeout while checking the Alexa access token",
            [],
            id="timeout",
        ),
    ],
)
@pytest.mark.usefixtures("setup_cloud")
async def test_update_preferences_alexa_token_invalid(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    cloud: MagicMock,
    token_error: type[Exception],
    error: str,
    authorized_calls: list[bool],
) -> None:
    """Test Alexa state reporting stays off without a valid token."""
    await cloud.login("test-user", "test-pass")
    prefs: CloudPreferences = cloud.client.prefs
    await prefs.async_update(alexa_report_state=False)
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    with (
        patch(f"{ALEXA_CONFIG}.async_get_access_token", side_effect=token_error),
        patch(f"{ALEXA_CONFIG}.set_authorized") as set_authorized,
        pytest.raises(HomeAssistantError, match=error),
    ):
        await llm_api.async_call_tool(
            llm.ToolInput(UPDATE_PREFERENCES_TOOL, {"alexa_report_state": True})
        )

    assert [call.args[0] for call in set_authorized.mock_calls] == authorized_calls
    assert prefs.alexa_report_state is False


@pytest.mark.parametrize(
    ("id_token", "tool_args", "error"),
    [
        pytest.param(
            None, {"alexa_enabled": False}, "The user is not logged in", id="login"
        ),
        pytest.param("mock-token", {}, "Give at least one preference", id="nothing"),
        pytest.param(
            "mock-token",
            {"tts_language": "en-US"},
            "Give both tts_language",
            id="one_voice",
        ),
        pytest.param(
            "mock-token",
            {"tts_language": "en-US", "tts_voice": "Nobody"},
            "Invalid voice Nobody for language en-US",
            id="voice",
        ),
    ],
)
@pytest.mark.usefixtures("setup_cloud")
async def test_update_preferences_refused(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    cloud: MagicMock,
    id_token: str | None,
    tool_args: dict[str, Any],
    error: str,
) -> None:
    """Test a change that cannot be made changes nothing."""
    cloud.id_token = id_token
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    prefs: CloudPreferences = cloud.client.prefs
    before = prefs.as_dict()

    with pytest.raises(HomeAssistantError, match=error):
        await llm_api.async_call_tool(llm.ToolInput(UPDATE_PREFERENCES_TOOL, tool_args))

    assert prefs.as_dict() == before


@pytest.mark.usefixtures("setup_cloud")
@pytest.mark.parametrize(
    ("preference", "config_class"),
    [
        ("google_enabled", "google_config.CloudGoogleConfig"),
        ("alexa_enabled", "alexa_config.CloudAlexaConfig"),
    ],
)
async def test_update_preferences_enables_assistant(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    cloud: MagicMock,
    preference: str,
    config_class: str,
) -> None:
    """Test an assistant that was off at start gets the change that enables it."""
    await cloud.login("test-user", "test-pass")
    await cloud.client.prefs.async_update(**{preference: False})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)

    with patch(
        f"homeassistant.components.cloud.{config_class}._async_prefs_updated"
    ) as prefs_updated:
        tool_result = await llm_api.async_call_tool(
            llm.ToolInput(UPDATE_PREFERENCES_TOOL, {preference: True})
        )
        await hass.async_block_till_done()

    assert tool_result.error is False
    prefs_updated.assert_awaited_once()
