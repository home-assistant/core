"""Tests for the MQTT LLM API."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_fire_mqtt_message,
    async_fire_time_changed,
)
from pytest_homeassistant.typing import MqttMockHAClientGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mqtt.const import DOMAIN
from homeassistant.components.mqtt.models import DATA_MQTT
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

LISTEN_TOOL = "mqtt__listen"


async def _async_get_api(
    hass: HomeAssistant, user: MockUser, api_id: str = DOMAIN
) -> llm.APIInstance:
    """Return an LLM API."""
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_start_listening(
    hass: HomeAssistant, hass_admin_user: MockUser, args: dict[str, Any]
) -> asyncio.Task[llm.ToolResult]:
    """Start a call of the listen tool, and wait until it listens."""
    llm_api = await _async_get_api(hass, hass_admin_user)
    # A background task, so that waiting for Home Assistant does not wait for it
    task = hass.async_create_background_task(
        llm_api.async_call_tool(llm.ToolInput(tool_name=LISTEN_TOOL, tool_args=args)),
        "listen",
    )
    await asyncio.sleep(0)
    return task


async def test_api(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API has the tool, and only for admin users."""
    await mqtt_mock_entry()
    llm_api = await _async_get_api(hass, hass_admin_user)
    assert llm_api.api.name == "MQTT"
    assert {
        tool.name: {
            "annotations": tool.annotations,
            "parameters": probatio.to_openapi(
                tool.parameters,
                custom_serializer=llm_api.custom_serializer,
                openapi_version="3.1.0",
            ),
        }
        for tool in llm_api.tools
    } == snapshot

    with pytest.raises(Unauthorized):
        await _async_get_api(hass, hass_read_only_user)


async def test_not_in_home_assistant_api(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test the tool is not in the Home Assistant API."""
    await mqtt_mock_entry()
    assert await async_setup_component(hass, "llm", {})
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    assert all(tool.integration != DOMAIN for tool in llm_api.tools)


async def test_api_stays_when_config_entry_unloads(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test a reload does not break requests that also use another API."""
    await mqtt_mock_entry()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)

    llm_api = await _async_get_api(hass, hass_admin_user)
    with pytest.raises(HomeAssistantError):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name=LISTEN_TOOL, tool_args={"topic": "home/#"})
        )


@pytest.mark.parametrize(
    ("args", "seconds"),
    [
        pytest.param({}, 5, id="default_duration"),
        pytest.param({"duration": 12}, 12, id="given_duration"),
    ],
)
async def test_listen(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    freezer: FrozenDateTimeFactory,
    args: dict[str, Any],
    seconds: int,
) -> None:
    """Test the messages on the topic are returned until the time is over."""
    await mqtt_mock_entry()
    task = await _async_start_listening(
        hass, hass_admin_user, {"topic": "home/+/state", **args}
    )

    client = hass.data[DATA_MQTT].client
    assert client.is_active_subscription("home/+/state")

    async_fire_mqtt_message(hass, "home/kitchen/state", "on", qos=1, retain=True)
    async_fire_mqtt_message(hass, "other/kitchen/state", "ignored")
    async_fire_mqtt_message(hass, "home/hall/state", b"\xff\x00off")
    async_fire_mqtt_message(hass, "home/attic/state", "x" * 1001)

    freezer.tick(timedelta(seconds=seconds - 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not task.done()

    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    result = await task

    assert result.data == {
        "topic": "home/+/state",
        "messages": [
            {
                "topic": "home/kitchen/state",
                "payload": "on",
                "payload_truncated": False,
                "qos": 1,
                "retain": True,
            },
            {
                "topic": "home/hall/state",
                "payload": "\ufffd\x00off",
                "payload_truncated": False,
                "qos": 0,
                "retain": False,
            },
            {
                "topic": "home/attic/state",
                "payload": "x" * 1000,
                "payload_truncated": True,
                "qos": 0,
                "retain": False,
            },
        ],
        "truncated": False,
    }

    assert not client.is_active_subscription("home/+/state")


async def test_listen_masks_credentials(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test values that look like credentials are masked in the payload."""
    await mqtt_mock_entry()
    task = await _async_start_listening(hass, hass_admin_user, {"topic": "home/#"})

    async_fire_mqtt_message(
        hass, "home/device", '{"password": "hunter2", "state": "online"}'
    )
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    result = await task

    assert [message["payload"] for message in result.data["messages"]] == [
        '{"password": "***", "state": "online"}'
    ]


async def test_listen_decodes_only_the_start_of_a_payload(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a large payload is cut before it is decoded."""
    await mqtt_mock_entry()
    task = await _async_start_listening(hass, hass_admin_user, {"topic": "home/#"})

    # 4 bytes for each character, so the start that is decoded fits the result
    async_fire_mqtt_message(hass, "home/exact", "\N{GRINNING FACE}" * 1000)
    async_fire_mqtt_message(hass, "home/large", "\N{GRINNING FACE}" * 1001)
    with patch(
        "homeassistant.components.mqtt.llm_api.mask_secrets_in_text",
        side_effect=lambda text: text,
    ) as mock_mask:
        async_fire_mqtt_message(hass, "home/image", b"\x00" * 100000)
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    result = await task

    assert len(mock_mask.mock_calls[0].args[0]) == 4000
    assert [
        (message["topic"], len(message["payload"]), message["payload_truncated"])
        for message in result.data["messages"]
    ] == [
        ("home/exact", 1000, False),
        ("home/large", 1000, True),
        ("home/image", 1000, True),
    ]


async def test_listen_not_connected(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test listening while the broker is not connected."""
    mqtt_mock = await mqtt_mock_entry()
    mqtt_mock.connected = False
    llm_api = await _async_get_api(hass, hass_admin_user)

    with pytest.raises(HomeAssistantError, match="not connected to the broker"):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name=LISTEN_TOOL, tool_args={"topic": "home/#"})
        )

    assert not hass.data[DATA_MQTT].client.is_active_subscription("home/#")


async def test_listen_stops_at_maximum(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test the call returns when it has the maximum number of messages."""
    await mqtt_mock_entry()
    task = await _async_start_listening(hass, hass_admin_user, {"topic": "home/#"})

    for number in range(55):
        async_fire_mqtt_message(hass, "home/counter", str(number))
    result = await task

    assert result.data["truncated"] is True
    assert [message["payload"] for message in result.data["messages"]] == [
        str(number) for number in range(50)
    ]


async def test_listen_mqtt_not_set_up(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test listening without a working MQTT integration."""
    assert await async_setup_component(hass, DOMAIN, {})
    llm_api = await _async_get_api(hass, hass_admin_user)

    with pytest.raises(HomeAssistantError, match="make sure MQTT is set up"):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name=LISTEN_TOOL, tool_args={"topic": "home/#"})
        )


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({}, id="without_topic"),
        pytest.param({"topic": "home/#/state"}, id="wildcard_not_at_end"),
        pytest.param({"topic": "home/kitchen+/state"}, id="wildcard_in_level"),
        pytest.param({"topic": ""}, id="empty_topic"),
        pytest.param({"topic": "home/#", "duration": 0}, id="duration_too_short"),
        pytest.param({"topic": "home/#", "duration": 31}, id="duration_too_long"),
        pytest.param({"topic": "home/#", "duration": "5"}, id="duration_type"),
        pytest.param({"topic": "home/#", "qos": 1}, id="unknown_argument"),
    ],
)
async def test_listen_invalid_arguments(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    args: dict[str, Any],
) -> None:
    """Test arguments that do not fit the schema of the tool."""
    await mqtt_mock_entry()
    llm_api = await _async_get_api(hass, hass_admin_user)

    with pytest.raises(probatio.Invalid):
        await llm_api.async_call_tool(
            llm.ToolInput(tool_name=LISTEN_TOOL, tool_args=args)
        )
