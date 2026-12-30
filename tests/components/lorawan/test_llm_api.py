"""Tests for the LoRaWAN LLM API."""

from dataclasses import replace

from lorawan_connection import GatewayReception, JoinEvent, StatusEvent, UplinkEvent
import pytest
from pytest_homeassistant.common import MockUser
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lorawan.const import DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import RegisterBackend
from .helpers import DESCRIPTOR

LIST_DEVICES_TOOL = "lorawan__list_devices"


async def _async_get_api(
    hass: HomeAssistant, user: MockUser, api_id: str = DOMAIN
) -> llm.APIInstance:
    """Return an LLM API."""
    assert await async_setup_component(hass, DOMAIN, {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def test_api(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test the API has the tool, and only for admin users."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "LoRaWAN"
    assert [tool.name for tool in llm_api.tools] == [LIST_DEVICES_TOOL]
    assert llm_api.tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


async def test_not_in_home_assistant_api(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the tool is not in the Home Assistant API."""
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


async def test_list_devices_without_connection(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the list without a network server."""
    llm_api = await _async_get_api(hass, hass_admin_user)

    result = await llm_api.async_call_tool(llm.ToolInput(LIST_DEVICES_TOOL, {}))

    assert result == llm.ToolResult(data={"connections": [], "devices": []})


async def test_list_devices(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    registered_backend: RegisterBackend,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the devices are listed by name with their latest radio data."""
    silent = replace(DESCRIPTOR, dev_eui="0201010101010102", name="attic")
    backend, _ = await registered_backend("network", [DESCRIPTOR, silent])
    await registered_backend(
        "other", [replace(DESCRIPTOR, network_id="other", name="Barn")]
    )
    now = dt_util.parse_datetime("2026-10-16T12:00:00+00:00")
    assert now is not None
    backend.emit(
        UplinkEvent(
            descriptor=DESCRIPTOR,
            received_at=now,
            data=b"secret payload",
            receptions=(
                GatewayReception("nearby", -45, -1.5),
                GatewayReception("rooftop", -85, 4),
            ),
        )
    )
    backend.emit(JoinEvent(descriptor=DESCRIPTOR, received_at=now, dev_addr="abcdef01"))
    backend.emit(
        StatusEvent(
            descriptor=DESCRIPTOR,
            received_at=now,
            margin=2,
            battery_level=70,
            battery_level_unavailable=False,
        )
    )
    llm_api = await _async_get_api(hass, hass_admin_user)

    result = await llm_api.async_call_tool(llm.ToolInput(LIST_DEVICES_TOOL, {}))

    assert result.data == snapshot
    assert [
        (device["name"], device["connection"]) for device in result.data["devices"]
    ] == [("attic", "network"), ("Barn", "other"), ("Greenhouse", "network")]
    assert "secret payload" not in str(result.data)
    assert "abcdef01" not in str(result.data)
