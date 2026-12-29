"""Tests for the cloud LLM tools."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from hass_nabucasa.iot_base import DisconnectReason
from hass_nabucasa.remote import CertificateStatus
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.cloud.const import DOMAIN
from homeassistant.components.cloud.prefs import CloudPreferences
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

GET_STATUS_TOOL = "cloud__get_status"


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
async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [GET_STATUS_TOOL]
    assert tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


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
    cloud.remote.instance_domain = "secret.ui.example.com"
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
