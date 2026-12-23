"""Test switching debug recording on and off per pipeline."""

from datetime import timedelta
from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from homeassistant.components.assist_pipeline import async_get_pipeline
from homeassistant.components.assist_pipeline.const import (
    CONF_DEBUG_RECORDING_DIR,
    DATA_CONFIG,
)
from homeassistant.components.assist_pipeline.debug_recording import (
    DEFAULT_RECORDING_DIR,
    KEY_DEBUG_RECORDING,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant

pytestmark = pytest.mark.usefixtures("init_components")


async def _async_get_state(client: MockHAClientWebSocket) -> dict[str, Any]:
    await client.send_json_auto_id({"type": "assist_pipeline/debug_recording/get"})
    msg = await client.receive_json()
    assert msg["success"]
    return msg["result"]


async def _async_set(
    client: MockHAClientWebSocket, pipeline_id: str, enabled: bool, **extra: Any
) -> dict[str, Any]:
    await client.send_json_auto_id(
        {
            "type": "assist_pipeline/debug_recording/set",
            "pipeline_id": pipeline_id,
            "enabled": enabled,
            **extra,
        }
    )
    return await client.receive_json()


async def test_debug_recording_off_by_default(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test no pipeline records until switched on."""
    client = await hass_ws_client(hass)

    assert await _async_get_state(client) == {
        "configured_in_yaml": False,
        "directory": hass.config.path(DEFAULT_RECORDING_DIR),
        "pipelines": {},
    }


async def test_debug_recording_switch_on_and_off(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pipeline is switched on for a limited time and off again."""
    pipeline_id = async_get_pipeline(hass).id
    client = await hass_ws_client(hass)
    freezer.move_to("2025-10-31 12:00:00+00:00")

    msg = await _async_set(client, pipeline_id, True)
    assert msg["success"]
    assert msg["result"]["pipelines"] == {pipeline_id: "2025-10-31T12:30:00+00:00"}

    msg = await _async_set(client, pipeline_id, False)
    assert msg["success"]
    assert msg["result"]["pipelines"] == {}


async def test_debug_recording_pipelines_are_independent(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test switching off one pipeline keeps the other recording."""
    first = async_get_pipeline(hass).id
    second = "conversation.home_assistant"
    client = await hass_ws_client(hass)

    assert (await _async_set(client, first, True))["success"]
    assert (await _async_set(client, second, True))["success"]

    msg = await _async_set(client, first, False)
    assert set(msg["result"]["pipelines"]) == {second}


async def test_debug_recording_expires(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recording stops when the time is up."""
    pipeline_id = async_get_pipeline(hass).id
    client = await hass_ws_client(hass)

    assert (await _async_set(client, pipeline_id, True, minutes=5))["success"]

    freezer.tick(timedelta(minutes=4))
    async_fire_time_changed(hass)
    assert (await _async_get_state(client))["pipelines"].keys() == {pipeline_id}

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    assert (await _async_get_state(client))["pipelines"] == {}


async def test_debug_recording_extended_by_switching_on_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching on again replaces the earlier timer."""
    pipeline_id = async_get_pipeline(hass).id
    client = await hass_ws_client(hass)

    for minutes in (5, 20):
        assert (await _async_set(client, pipeline_id, True, minutes=minutes))["success"]

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    assert (await _async_get_state(client))["pipelines"].keys() == {pipeline_id}


@pytest.mark.parametrize("pipeline_id", ["unknown", "conversation.missing"])
async def test_debug_recording_unknown_pipeline(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, pipeline_id: str
) -> None:
    """Test an unknown pipeline cannot be switched on."""
    client = await hass_ws_client(hass)

    msg = await _async_set(client, pipeline_id, True)
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"
    assert (await _async_get_state(client))["pipelines"] == {}


async def test_debug_recording_switch_off_unknown_pipeline(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a pipeline that no longer exists can still be switched off."""
    client = await hass_ws_client(hass)

    msg = await _async_set(client, "deleted", False)
    assert msg["success"]
    assert msg["result"]["pipelines"] == {}


async def test_debug_recording_expires_without_timer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recording is off after the deadline even if the timer did not fire."""
    client = await hass_ws_client(hass)
    assert (await _async_set(client, async_get_pipeline(hass).id, True))["success"]

    freezer.tick(timedelta(minutes=31))

    assert (await _async_get_state(client))["pipelines"] == {}


async def test_debug_recording_stops_on_shutdown(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test no recording timer outlives Home Assistant."""
    client = await hass_ws_client(hass)
    assert (await _async_set(client, async_get_pipeline(hass).id, True))["success"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert hass.data[KEY_DEBUG_RECORDING].expires_at == {}


async def test_debug_recording_yaml_is_read_only(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    tmp_path: Path,
) -> None:
    """Test a recording directory from YAML records always and cannot be changed."""
    hass.data[DATA_CONFIG][CONF_DEBUG_RECORDING_DIR] = str(tmp_path)
    client = await hass_ws_client(hass)

    assert await _async_get_state(client) == {
        "configured_in_yaml": True,
        "directory": str(tmp_path),
        "pipelines": {},
    }

    msg = await _async_set(client, async_get_pipeline(hass).id, True)
    assert not msg["success"]
    assert msg["error"]["code"] == "not_allowed"


@pytest.mark.parametrize("minutes", [0, 7 * 24 * 60 + 1])
async def test_debug_recording_invalid_duration(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, minutes: int
) -> None:
    """Test durations outside the allowed range are refused."""
    client = await hass_ws_client(hass)

    msg = await _async_set(client, async_get_pipeline(hass).id, True, minutes=minutes)
    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


@pytest.mark.parametrize(
    "message",
    [
        {"type": "assist_pipeline/debug_recording/get"},
        {
            "type": "assist_pipeline/debug_recording/set",
            "pipeline_id": "any",
            "enabled": True,
        },
    ],
)
async def test_debug_recording_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    message: dict[str, Any],
) -> None:
    """Test non-admin users cannot read or change debug recording."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json_auto_id(message)
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"
