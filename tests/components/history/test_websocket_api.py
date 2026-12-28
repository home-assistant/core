"""The tests the History component websocket_api."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import ANY, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockUser, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import (
    async_recorder_block_till_done,
    async_wait_recording_done,
)
from pytest_homeassistant.typing import WebSocketGenerator
from sqlalchemy.exc import OperationalError

from homeassistant.components import history
from homeassistant.components.history import DOMAIN, websocket_api
from homeassistant.components.recorder import history as recorder_history
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


def listeners_without_writes(listeners: dict[str, int]) -> dict[str, int]:
    """Return listeners without final write listeners.

    We are not testing for these.
    """
    return {
        key: value
        for key, value in listeners.items()
        if key != EVENT_HOMEASSISTANT_FINAL_WRITE
    }


@contextmanager
def assert_no_listener_leak(hass: HomeAssistant) -> Iterator[None]:
    """Capture bus listeners on entry, assert no leak on exit.

    EVENT_STATE_CHANGED is excluded because unrelated components can
    asynchronously add or remove state_changed listeners during a test.
    """
    excluded = {EVENT_HOMEASSISTANT_FINAL_WRITE, EVENT_STATE_CHANGED}

    def _snapshot() -> dict[str, int]:
        return {
            key: value
            for key, value in hass.bus.async_listeners().items()
            if key not in excluded
        }

    before = _snapshot()
    yield
    assert _snapshot() == before


@pytest.mark.usefixtures("hass_history")
def test_setup() -> None:
    """Test setup method of history."""
    # Verification occurs in the fixture


@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history_during_period."""
    now = dt_util.utcnow()

    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "on", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "off", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "off", attributes={"any": "changed"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "off", attributes={"any": "again"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "on", attributes={"any": "attr"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "end_time": now.isoformat(),
            "entity_ids": ["sensor.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}

    await client.send_json(
        {
            "id": 2,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2

    sensor_test_history = response["result"]["sensor.test"]
    assert len(sensor_test_history) == 3

    assert sensor_test_history[0]["s"] == "on"
    assert "a" not in sensor_test_history[0]  # no_attributes = True
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert "a" not in sensor_test_history[1]
    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[2]["s"] == "on"
    assert "a" not in sensor_test_history[2]

    await client.send_json(
        {
            "id": 3,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 3
    sensor_test_history = response["result"]["sensor.test"]

    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"any": "attr"}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)
    assert sensor_test_history[1]["a"] == {"any": "attr"}

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {"any": "attr"}

    await client.send_json(
        {
            "id": 4,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.test"],
            "include_start_time_state": True,
            "significant_changes_only": True,
            "no_attributes": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 4
    sensor_test_history = response["result"]["sensor.test"]

    assert len(sensor_test_history) == 3

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"any": "attr"}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)
    assert sensor_test_history[1]["a"] == {"any": "attr"}

    assert sensor_test_history[2]["s"] == "on"
    assert sensor_test_history[2]["a"] == {"any": "attr"}


@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period_impossible_conditions(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history_during_period returns when condition cannot be true."""
    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "on", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "off", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "off", attributes={"any": "changed"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "off", attributes={"any": "again"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.test", "on", attributes={"any": "attr"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    after = dt_util.utcnow()

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/history_during_period",
            "start_time": after.isoformat(),
            "end_time": after.isoformat(),
            "entity_ids": ["sensor.test"],
            "include_start_time_state": False,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["result"] == {}

    future = dt_util.utcnow() + timedelta(hours=10)

    await client.send_json(
        {
            "id": 2,
            "type": "history/history_during_period",
            "start_time": future.isoformat(),
            "entity_ids": ["sensor.test"],
            "include_start_time_state": True,
            "significant_changes_only": True,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2
    assert response["result"] == {}


@pytest.mark.parametrize(
    "time_zone", ["UTC", "Europe/Berlin", "America/Chicago", "US/Hawaii"]
)
@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period_significant_domain(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    time_zone,
) -> None:
    """Test history_during_period with climate domain."""
    await hass.config.async_set_time_zone(time_zone)
    now = dt_util.utcnow()

    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "on", attributes={"temperature": "1"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "off", attributes={"temperature": "2"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "off", attributes={"temperature": "3"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "off", attributes={"temperature": "4"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "on", attributes={"temperature": "5"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "end_time": now.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}

    await client.send_json(
        {
            "id": 2,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2

    sensor_test_history = response["result"]["climate.test"]
    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert "a" in sensor_test_history[1]
    assert sensor_test_history[1]["s"] == "off"
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {}

    await client.send_json(
        {
            "id": 3,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 3
    sensor_test_history = response["result"]["climate.test"]

    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"temperature": "1"}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)
    assert sensor_test_history[1]["a"] == {"temperature": "2"}

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {"temperature": "5"}

    await client.send_json(
        {
            "id": 4,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": True,
            "no_attributes": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 4
    sensor_test_history = response["result"]["climate.test"]

    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"temperature": "1"}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)
    assert sensor_test_history[1]["a"] == {"temperature": "2"}

    assert sensor_test_history[2]["s"] == "off"
    assert sensor_test_history[2]["a"] == {"temperature": "3"}

    assert sensor_test_history[3]["s"] == "off"
    assert sensor_test_history[3]["a"] == {"temperature": "4"}

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {"temperature": "5"}

    # Test we impute the state time state
    later = dt_util.utcnow()
    await client.send_json(
        {
            "id": 5,
            "type": "history/history_during_period",
            "start_time": later.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": True,
            "no_attributes": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 5
    sensor_test_history = response["result"]["climate.test"]

    assert len(sensor_test_history) == 1

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"temperature": "5"}
    assert sensor_test_history[0]["lu"] == later.timestamp()
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)


@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period_bad_start_time(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history_during_period bad state time."""
    await async_setup_component(
        hass,
        DOMAIN,
        {"history": {}},
    )

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/history_during_period",
            "entity_ids": ["sensor.pet"],
            "start_time": "cats",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_start_time"


@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period_bad_end_time(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history_during_period bad end time."""
    now = dt_util.utcnow()

    await async_setup_component(
        hass,
        DOMAIN,
        {"history": {}},
    )

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/history_during_period",
            "entity_ids": ["sensor.pet"],
            "start_time": now.isoformat(),
            "end_time": "dogs",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_end_time"


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_historical_only(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream."""
    now = dt_util.utcnow()
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.three", "off", attributes={"any": "changed"})
    sensor_three_last_updated_timestamp = hass.states.get(
        "sensor.three"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.four", "off", attributes={"any": "again"})
    sensor_four_last_updated_timestamp = hass.states.get(
        "sensor.four"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)
    end_time = dt_util.utcnow()

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["sensor.one", "sensor.two", "sensor.three", "sensor.four"],
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()

    assert response == {
        "event": {
            "end_time": pytest.approx(sensor_four_last_updated_timestamp),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.four": [
                    {
                        "lu": pytest.approx(sensor_four_last_updated_timestamp),
                        "s": "off",
                    }
                ],
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
                ],
                "sensor.three": [
                    {
                        "lu": pytest.approx(sensor_three_last_updated_timestamp),
                        "s": "off",
                    }
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_end_time_ignores_failed_stream(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the end time only uses the states read again after streaming fails."""
    now = dt_util.utcnow()
    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on")
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off")
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_wait_recording_done(hass)
    end_time = dt_util.utcnow()

    def _yield_discarded_state_then_fail(
        *args: Any, **kwargs: Any
    ) -> Iterator[tuple[str, list[dict[str, Any]]]]:
        yield (
            "sensor.one",
            [{"lu": (end_time + timedelta(days=1)).timestamp(), "s": "on"}],
        )
        raise OperationalError("SELECT", {}, Exception())

    attempts = iter(
        [_yield_discarded_state_then_fail, recorder_history._iter_entity_states]
    )

    def _next_attempt(*args: Any, **kwargs: Any) -> Any:
        return next(attempts)(*args, **kwargs)

    client = await hass_ws_client()
    with patch.object(
        recorder_history,
        "_iter_entity_states",
        side_effect=_next_attempt,
    ) as mock_iter_entity_states:
        await client.send_json(
            {
                "id": 1,
                "type": "history/stream",
                "entity_ids": ["sensor.one", "sensor.two"],
                "start_time": now.isoformat(),
                "end_time": end_time.isoformat(),
                "include_start_time_state": True,
                "significant_changes_only": False,
                "no_attributes": True,
                "minimal_response": True,
            }
        )
        response = await client.receive_json()
        assert response["success"]

        response = await client.receive_json()

    assert mock_iter_entity_states.call_count == 2
    assert response["event"] == {
        "end_time": pytest.approx(sensor_two_last_updated_timestamp),
        "start_time": pytest.approx(now.timestamp()),
        "states": {
            "sensor.one": [
                {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
            ],
            "sensor.two": [
                {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
            ],
        },
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_significant_domain_historical_only(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the stream with climate domain with historical states only."""
    now = dt_util.utcnow()

    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "on", attributes={"temperature": "1"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "off", attributes={"temperature": "2"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "off", attributes={"temperature": "3"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "off", attributes={"temperature": "4"})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("climate.test", "on", attributes={"temperature": "5"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "end_time": now.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    async with asyncio.timeout(3):
        response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"
    async with asyncio.timeout(3):
        response = await client.receive_json()
    assert response == {
        "event": {
            "end_time": now.timestamp(),
            "start_time": now.timestamp(),
            "states": {},
        },
        "id": 1,
        "type": "event",
    }

    end_time = dt_util.utcnow()
    await client.send_json(
        {
            "id": 2,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    async with asyncio.timeout(3):
        response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2
    assert response["type"] == "result"

    async with asyncio.timeout(3):
        response = await client.receive_json()
    sensor_test_history = response["event"]["states"]["climate.test"]
    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert "a" in sensor_test_history[1]
    assert sensor_test_history[1]["s"] == "off"
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {}

    await client.send_json(
        {
            "id": 3,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": False,
        }
    )
    async with asyncio.timeout(3):
        response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 3
    assert response["type"] == "result"

    async with asyncio.timeout(3):
        response = await client.receive_json()
    sensor_test_history = response["event"]["states"]["climate.test"]

    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"temperature": "1"}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)
    assert sensor_test_history[1]["a"] == {"temperature": "2"}

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {"temperature": "5"}

    await client.send_json(
        {
            "id": 4,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": True,
            "no_attributes": False,
        }
    )
    async with asyncio.timeout(3):
        response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 4
    assert response["type"] == "result"

    async with asyncio.timeout(3):
        response = await client.receive_json()
    sensor_test_history = response["event"]["states"]["climate.test"]

    assert len(sensor_test_history) == 5

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"temperature": "1"}
    assert isinstance(sensor_test_history[0]["lu"], float)
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)

    assert sensor_test_history[1]["s"] == "off"
    assert isinstance(sensor_test_history[1]["lu"], float)
    assert "lc" not in sensor_test_history[1]  # skipped if the same a last_updated (lu)
    assert sensor_test_history[1]["a"] == {"temperature": "2"}

    assert sensor_test_history[2]["s"] == "off"
    assert sensor_test_history[2]["a"] == {"temperature": "3"}

    assert sensor_test_history[3]["s"] == "off"
    assert sensor_test_history[3]["a"] == {"temperature": "4"}

    assert sensor_test_history[4]["s"] == "on"
    assert sensor_test_history[4]["a"] == {"temperature": "5"}

    # Test we impute the state time state
    later = dt_util.utcnow()
    await client.send_json(
        {
            "id": 5,
            "type": "history/stream",
            "start_time": later.isoformat(),
            "end_time": later.isoformat(),
            "entity_ids": ["climate.test"],
            "include_start_time_state": True,
            "significant_changes_only": True,
            "no_attributes": False,
        }
    )
    async with asyncio.timeout(3):
        response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 5
    assert response["type"] == "result"

    async with asyncio.timeout(3):
        response = await client.receive_json()
    sensor_test_history = response["event"]["states"]["climate.test"]

    assert len(sensor_test_history) == 1

    assert sensor_test_history[0]["s"] == "on"
    assert sensor_test_history[0]["a"] == {"temperature": "5"}
    assert sensor_test_history[0]["lu"] == later.timestamp()
    assert "lc" not in sensor_test_history[0]  # skipped if the same a last_updated (lu)


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_bad_start_time(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream bad state time."""
    await async_setup_component(
        hass,
        DOMAIN,
        {"history": {}},
    )

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["climate.test"],
            "start_time": "cats",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_start_time"


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_end_time_before_start_time(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with an end_time before the start_time."""
    end_time = dt_util.utcnow() - timedelta(seconds=2)
    start_time = dt_util.utcnow() - timedelta(seconds=1)

    await async_setup_component(
        hass,
        DOMAIN,
        {"history": {}},
    )

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["climate.test"],
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_end_time"


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_bad_end_time(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream bad end time."""
    now = dt_util.utcnow()

    await async_setup_component(
        hass,
        DOMAIN,
        {"history": {}},
    )

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["climate.test"],
            "start_time": now.isoformat(),
            "end_time": "dogs",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_end_time"


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live_no_attributes_minimal_response(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with live data, no_attributes and minimal_response."""
    now = dt_util.utcnow()
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["sensor.one", "sensor.two"],
            "start_time": now.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    first_end_time = sensor_two_last_updated_timestamp

    assert response == {
        "event": {
            "end_time": pytest.approx(first_end_time),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "one", attributes={"any": "attr"})
    hass.states.async_set("sensor.two", "two", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)

    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "one"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "two"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with history and live data."""
    now = dt_util.utcnow()
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["sensor.one", "sensor.two"],
            "start_time": now.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": False,
            "minimal_response": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    first_end_time = sensor_two_last_updated_timestamp

    assert response == {
        "event": {
            "end_time": pytest.approx(first_end_time),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {
                        "a": {"any": "attr"},
                        "lu": pytest.approx(sensor_one_last_updated_timestamp),
                        "s": "on",
                    }
                ],
                "sensor.two": [
                    {
                        "a": {"any": "attr"},
                        "lu": pytest.approx(sensor_two_last_updated_timestamp),
                        "s": "off",
                    }
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"diff": "attr"})
    hass.states.async_set("sensor.two", "two", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)

    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    sensor_one_last_changed_timestamp = hass.states.get(
        "sensor.one"
    ).last_changed_timestamp
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "sensor.one": [
                    {
                        "lc": pytest.approx(sensor_one_last_changed_timestamp),
                        "lu": pytest.approx(sensor_one_last_updated_timestamp),
                        "s": "on",
                        "a": {"diff": "attr"},
                    }
                ],
                "sensor.two": [
                    {
                        "lu": pytest.approx(sensor_two_last_updated_timestamp),
                        "s": "two",
                        "a": {"any": "attr"},
                    }
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live_minimal_response(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with history and live data and minimal_response."""
    now = dt_util.utcnow()
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["sensor.one", "sensor.two"],
            "start_time": now.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": False,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    first_end_time = sensor_two_last_updated_timestamp

    assert response == {
        "event": {
            "end_time": pytest.approx(first_end_time),
            "start_time": now.timestamp(),
            "states": {
                "sensor.one": [
                    {
                        "a": {"any": "attr"},
                        "lu": pytest.approx(sensor_one_last_updated_timestamp),
                        "s": "on",
                    }
                ],
                "sensor.two": [
                    {
                        "a": {"any": "attr"},
                        "lu": pytest.approx(sensor_two_last_updated_timestamp),
                        "s": "off",
                    }
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"diff": "attr"})
    hass.states.async_set("sensor.two", "two", attributes={"any": "attr"})
    # Only sensor.two has changed
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    hass.states.async_remove("sensor.one")
    hass.states.async_remove("sensor.two")
    await async_recorder_block_till_done(hass)

    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "sensor.two": [
                    {
                        "lu": pytest.approx(sensor_two_last_updated_timestamp),
                        "s": "two",
                        "a": {"any": "attr"},
                    }
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live_no_attributes(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with history and live data and no_attributes."""
    now = dt_util.utcnow()
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one", "sensor.two"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": False,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    first_end_time = sensor_two_last_updated_timestamp

    assert response == {
        "event": {
            "end_time": pytest.approx(first_end_time),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {
                        "a": {},
                        "lu": pytest.approx(sensor_one_last_updated_timestamp),
                        "s": "on",
                    }
                ],
                "sensor.two": [
                    {
                        "a": {},
                        "lu": pytest.approx(sensor_two_last_updated_timestamp),
                        "s": "off",
                    }
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "one", attributes={"diff": "attr"})
    hass.states.async_set("sensor.two", "two", attributes={"diff": "attr"})
    await async_recorder_block_till_done(hass)

    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "one"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "two"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live_no_attributes_minimal_response_specific_entities(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with no_attributes and minimal_response.

    Uses specific entities.
    """
    now = dt_util.utcnow()
    wanted_entities = ["sensor.two", "sensor.four", "sensor.one"]
    await async_setup_component(
        hass,
        DOMAIN,
        {history.DOMAIN: {}},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": wanted_entities,
            "start_time": now.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    first_end_time = sensor_two_last_updated_timestamp

    assert response == {
        "event": {
            "end_time": pytest.approx(first_end_time),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "one", attributes={"any": "attr"})
    hass.states.async_set("sensor.two", "two", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)

    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "one"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "two"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live_with_future_end_time(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with history and live data with future end time."""
    now = dt_util.utcnow()
    wanted_entities = ["sensor.two", "sensor.four", "sensor.one"]
    await async_setup_component(
        hass,
        DOMAIN,
        {history.DOMAIN: {}},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    future = now + timedelta(seconds=10)

    client = await hass_ws_client()
    init_listeners = hass.bus.async_listeners()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": wanted_entities,
            "start_time": now.isoformat(),
            "end_time": future.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    first_end_time = sensor_two_last_updated_timestamp

    assert response == {
        "event": {
            "end_time": pytest.approx(first_end_time),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "one", attributes={"any": "attr"})
    hass.states.async_set("sensor.two", "two", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)

    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "one"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "two"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    async_fire_time_changed(hass, future + timedelta(seconds=1))
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "future", attributes={"any": "attr"})
    # Check our listener got unsubscribed
    await async_wait_recording_done(hass)
    await async_recorder_block_till_done(hass)
    assert listeners_without_writes(
        hass.bus.async_listeners()
    ) == listeners_without_writes(init_listeners)


@pytest.mark.parametrize("include_start_time_state", [True, False])
@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_before_history_starts(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    include_start_time_state,
) -> None:
    """Test history stream before we have history."""
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)
    await async_wait_recording_done(hass)
    far_past = dt_util.utcnow() - timedelta(days=1000)
    far_past_end = far_past + timedelta(seconds=10)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["sensor.one"],
            "start_time": far_past.isoformat(),
            "end_time": far_past_end.isoformat(),
            "include_start_time_state": include_start_time_state,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    assert response == {
        "event": {
            "end_time": far_past_end.timestamp(),
            "start_time": far_past.timestamp(),
            "states": {},
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_for_entity_with_no_possible_changes(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with no possible changes.

    End time is less than or equal to now.
    """
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)
    await async_wait_recording_done(hass)

    last_updated = hass.states.get("sensor.one").last_updated
    start_time = last_updated + timedelta(seconds=10)
    end_time = start_time + timedelta(seconds=10)

    with freeze_time(end_time):
        client = await hass_ws_client()
        await client.send_json(
            {
                "id": 1,
                "type": "history/stream",
                "entity_ids": ["sensor.one"],
                "start_time": start_time.isoformat(),
                "end_time": end_time.isoformat(),
                "include_start_time_state": False,
                "significant_changes_only": False,
                "no_attributes": True,
                "minimal_response": True,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        assert response["id"] == 1
        assert response["type"] == "result"

        response = await client.receive_json()
        assert response == {
            "event": {
                "end_time": end_time.timestamp(),
                "start_time": start_time.timestamp(),
                "states": {},
            },
            "id": 1,
            "type": "event",
        }

        await client.send_json(
            {"id": 2, "type": "unsubscribe_events", "subscription": 1}
        )
        response = await client.receive_json()
        assert response["id"] == 2
        assert response["success"]


@pytest.mark.usefixtures("recorder_mock")
async def test_overflow_queue(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test overflowing the history stream queue."""
    now = dt_util.utcnow()
    wanted_entities = ["sensor.two", "sensor.four", "sensor.one"]

    unsub_calls = 0

    def spy_track_state_change_event(*args: Any, **kwargs: Any) -> Callable[[], None]:
        nonlocal unsub_calls
        real_unsub = async_track_state_change_event(*args, **kwargs)

        def wrapped_unsub() -> None:
            nonlocal unsub_calls
            unsub_calls += 1
            real_unsub()

        return wrapped_unsub

    with (
        patch.object(websocket_api, "MAX_PENDING_HISTORY_STATES", 5),
        patch.object(
            websocket_api,
            "async_track_state_change_event",
            spy_track_state_change_event,
        ),
    ):
        await async_setup_component(
            hass,
            DOMAIN,
            {history.DOMAIN: {}},
        )
        await async_setup_component(hass, "sensor", {})
        await async_recorder_block_till_done(hass)
        hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
        sensor_one_last_updated_timestamp = hass.states.get(
            "sensor.one"
        ).last_updated_timestamp
        await async_recorder_block_till_done(hass)
        hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
        sensor_two_last_updated_timestamp = hass.states.get(
            "sensor.two"
        ).last_updated_timestamp
        await async_recorder_block_till_done(hass)
        hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
        await async_wait_recording_done(hass)

        await async_wait_recording_done(hass)

        client = await hass_ws_client()

        with assert_no_listener_leak(hass):
            await client.send_json(
                {
                    "id": 1,
                    "type": "history/stream",
                    "entity_ids": wanted_entities,
                    "start_time": now.isoformat(),
                    "include_start_time_state": True,
                    "significant_changes_only": False,
                    "no_attributes": True,
                    "minimal_response": True,
                }
            )
            response = await client.receive_json()
            assert response["success"]
            assert response["id"] == 1
            assert response["type"] == "result"

            response = await client.receive_json()
            first_end_time = sensor_two_last_updated_timestamp

            assert response == {
                "event": {
                    "end_time": pytest.approx(first_end_time),
                    "start_time": pytest.approx(now.timestamp()),
                    "states": {
                        "sensor.one": [
                            {
                                "lu": pytest.approx(sensor_one_last_updated_timestamp),
                                "s": "on",
                            }
                        ],
                        "sensor.two": [
                            {
                                "lu": pytest.approx(sensor_two_last_updated_timestamp),
                                "s": "off",
                            }
                        ],
                    },
                },
                "id": 1,
                "type": "event",
            }

            await async_recorder_block_till_done(hass)
            # Overflow the queue
            for val in range(10):
                hass.states.async_set(
                    "sensor.one", str(val), attributes={"any": "attr"}
                )
                hass.states.async_set(
                    "sensor.two", str(val), attributes={"any": "attr"}
                )
            await async_recorder_block_till_done(hass)

    assert unsub_calls == 1


@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period_for_invalid_entity_ids(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history_during_period for valid and invalid entity ids."""
    now = dt_util.utcnow()

    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.three", "off", attributes={"any": "again"})
    await async_recorder_block_till_done(hass)
    await async_wait_recording_done(hass)
    await async_wait_recording_done(hass)

    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response == {
        "result": {
            "sensor.one": [
                {
                    "a": {},
                    "lu": pytest.approx(sensor_one_last_updated_timestamp),
                    "s": "on",
                }
            ],
        },
        "id": 1,
        "type": "result",
        "success": True,
    }

    await client.send_json(
        {
            "id": 2,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one", "sensor.two"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response == {
        "result": {
            "sensor.one": [
                {
                    "a": {},
                    "lu": pytest.approx(sensor_one_last_updated_timestamp),
                    "s": "on",
                }
            ],
            "sensor.two": [
                {
                    "a": {},
                    "lu": pytest.approx(sensor_two_last_updated_timestamp),
                    "s": "off",
                }
            ],
        },
        "id": 2,
        "type": "result",
        "success": True,
    }

    await client.send_json(
        {
            "id": 3,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sens!or.one", "two"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response == {
        "error": {
            "code": "invalid_entity_ids",
            "message": "Invalid entity_ids",
        },
        "id": 3,
        "type": "result",
        "success": False,
    }

    await client.send_json(
        {
            "id": 4,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one", "sensortwo."],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response == {
        "error": {
            "code": "invalid_entity_ids",
            "message": "Invalid entity_ids",
        },
        "id": 4,
        "type": "result",
        "success": False,
    }

    await client.send_json(
        {
            "id": 5,
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["one", ".sensortwo"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response == {
        "error": {
            "code": "invalid_entity_ids",
            "message": "Invalid entity_ids",
        },
        "id": 5,
        "type": "result",
        "success": False,
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_for_invalid_entity_ids(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream for invalid and valid entity ids."""

    now = dt_util.utcnow()
    await async_setup_component(
        hass,
        DOMAIN,
        {history.DOMAIN: {}},
    )

    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.one", "on", attributes={"any": "attr"})
    sensor_one_last_updated_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.three", "off", attributes={"any": "again"})
    await async_recorder_block_till_done(hass)
    await async_wait_recording_done(hass)

    await async_wait_recording_done(hass)

    client = await hass_ws_client()

    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()
    assert response == {
        "event": {
            "end_time": pytest.approx(sensor_one_last_updated_timestamp),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await client.send_json(
        {
            "id": 2,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one", "sensor.two"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 2
    assert response["type"] == "result"

    response = await client.receive_json()
    assert response == {
        "event": {
            "end_time": pytest.approx(sensor_two_last_updated_timestamp),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.one": [
                    {"lu": pytest.approx(sensor_one_last_updated_timestamp), "s": "on"}
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
                ],
            },
        },
        "id": 2,
        "type": "event",
    }

    await client.send_json(
        {
            "id": 3,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sens!or.one", "two"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response["id"] == 3
    assert response["type"] == "result"
    assert response == {
        "error": {
            "code": "invalid_entity_ids",
            "message": "Invalid entity_ids",
        },
        "id": 3,
        "type": "result",
        "success": False,
    }

    await client.send_json(
        {
            "id": 4,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.one", "sensortwo."],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response["id"] == 4
    assert response["type"] == "result"
    assert response == {
        "error": {
            "code": "invalid_entity_ids",
            "message": "Invalid entity_ids",
        },
        "id": 4,
        "type": "result",
        "success": False,
    }

    await client.send_json(
        {
            "id": 5,
            "type": "history/stream",
            "start_time": now.isoformat(),
            "entity_ids": ["one", ".sensortwo"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response["id"] == 5
    assert response["type"] == "result"
    assert response == {
        "error": {
            "code": "invalid_entity_ids",
            "message": "Invalid entity_ids",
        },
        "id": 5,
        "type": "result",
        "success": False,
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_historical_only_with_start_time_state_past(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test history stream."""
    await async_setup_component(
        hass,
        DOMAIN,
        {},
    )
    await async_setup_component(hass, "sensor", {})

    hass.states.async_set("sensor.one", "first", attributes={"any": "attr"})
    await async_recorder_block_till_done(hass)

    freezer.tick(timedelta(seconds=1))
    now = dt_util.utcnow()
    await async_recorder_block_till_done(hass)
    freezer.tick(timedelta(seconds=1))
    hass.states.async_set("sensor.one", "second", attributes={"any": "attr"})
    sensor_one_last_updated_second_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp

    freezer.tick(timedelta(seconds=1))
    hass.states.async_set("sensor.one", "third", attributes={"any": "attr"})
    sensor_one_last_updated_third_timestamp = hass.states.get(
        "sensor.one"
    ).last_updated_timestamp

    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.two", "off", attributes={"any": "attr"})
    sensor_two_last_updated_timestamp = hass.states.get(
        "sensor.two"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.three", "off", attributes={"any": "changed"})
    sensor_three_last_updated_timestamp = hass.states.get(
        "sensor.three"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.four", "off", attributes={"any": "again"})
    sensor_four_last_updated_timestamp = hass.states.get(
        "sensor.four"
    ).last_updated_timestamp
    await async_recorder_block_till_done(hass)
    hass.states.async_set("switch.excluded", "off", attributes={"any": "again"})
    await async_wait_recording_done(hass)

    freezer.tick(timedelta(seconds=1))
    end_time = dt_util.utcnow()

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["sensor.one", "sensor.two", "sensor.three", "sensor.four"],
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()

    assert response == {
        "event": {
            "end_time": pytest.approx(sensor_four_last_updated_timestamp),
            "start_time": pytest.approx(now.timestamp()),
            "states": {
                "sensor.four": [
                    {
                        "lu": pytest.approx(sensor_four_last_updated_timestamp),
                        "s": "off",
                    }
                ],
                "sensor.one": [
                    {
                        "lu": pytest.approx(now.timestamp()),
                        "s": "first",
                    },  # should use start time state
                    {
                        "lu": pytest.approx(sensor_one_last_updated_second_timestamp),
                        "s": "second",
                    },
                    {
                        "lu": pytest.approx(sensor_one_last_updated_third_timestamp),
                        "s": "third",
                    },
                ],
                "sensor.three": [
                    {
                        "lu": pytest.approx(sensor_three_last_updated_timestamp),
                        "s": "off",
                    }
                ],
                "sensor.two": [
                    {"lu": pytest.approx(sensor_two_last_updated_timestamp), "s": "off"}
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_live_chained_events(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test history stream with history with a chained event."""
    now = dt_util.utcnow()
    await async_setup_component(hass, DOMAIN, {})

    hass.states.async_set("binary_sensor.is_light", STATE_OFF)
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "history/stream",
            "entity_ids": ["binary_sensor.is_light"],
            "start_time": now.isoformat(),
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": False,
            "minimal_response": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["id"] == 1
    assert response["type"] == "result"

    response = await client.receive_json()

    assert response == {
        "event": {
            "end_time": ANY,
            "start_time": ANY,
            "states": {
                "binary_sensor.is_light": [
                    {
                        "a": {},
                        "lu": ANY,
                        "s": STATE_OFF,
                    },
                ],
            },
        },
        "id": 1,
        "type": "event",
    }

    await async_recorder_block_till_done(hass)

    @callback
    def auto_off_listener(event):
        hass.states.async_set("binary_sensor.is_light", STATE_OFF)

    async_track_state_change_event(hass, ["binary_sensor.is_light"], auto_off_listener)

    hass.states.async_set("binary_sensor.is_light", STATE_ON)

    response = await client.receive_json()
    assert response == {
        "event": {
            "states": {
                "binary_sensor.is_light": [
                    {
                        "lu": ANY,
                        "s": STATE_ON,
                        "a": {},
                    },
                    {
                        "lu": ANY,
                        "s": STATE_OFF,
                        "a": {},
                    },
                ],
            },
        },
        "id": 1,
        "type": "event",
    }


@pytest.mark.usefixtures("recorder_mock")
async def test_history_during_period_filters_unauthorized_entities(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    hass_read_only_access_token: str,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test history_during_period filters by per-entity read permissions."""
    assert not hass_read_only_user.is_admin
    hass_read_only_user.mock_policy(
        {"entities": {"entity_ids": {"sensor.allowed": True}}}
    )
    now = dt_util.utcnow()

    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.allowed", "on")
    hass.states.async_set("sensor.forbidden", "on")
    await async_wait_recording_done(hass)

    client = await hass_ws_client(access_token=hass_read_only_access_token)

    await client.send_json_auto_id(
        {
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.allowed", "sensor.forbidden"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert "sensor.forbidden" not in response["result"]
    assert "sensor.allowed" in response["result"]

    await client.send_json_auto_id(
        {
            "type": "history/history_during_period",
            "start_time": now.isoformat(),
            "entity_ids": ["sensor.forbidden"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}


@pytest.mark.usefixtures("recorder_mock")
async def test_history_stream_filters_unauthorized_entities(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    hass_read_only_access_token: str,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test history/stream filters by per-entity read permissions."""
    assert not hass_read_only_user.is_admin
    hass_read_only_user.mock_policy(
        {"entities": {"entity_ids": {"sensor.allowed": True}}}
    )
    now = dt_util.utcnow()

    await async_setup_component(hass, DOMAIN, {})
    await async_recorder_block_till_done(hass)
    hass.states.async_set("sensor.allowed", "on")
    hass.states.async_set("sensor.forbidden", "on")
    await async_wait_recording_done(hass)

    end_time = dt_util.utcnow() + timedelta(seconds=1)
    client = await hass_ws_client(access_token=hass_read_only_access_token)

    await client.send_json_auto_id(
        {
            "type": "history/stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["sensor.allowed", "sensor.forbidden"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    response = await client.receive_json()
    assert response["type"] == "event"
    assert "sensor.forbidden" not in response["event"]["states"]
    assert "sensor.allowed" in response["event"]["states"]

    await client.send_json_auto_id(
        {
            "type": "history/stream",
            "start_time": now.isoformat(),
            "end_time": end_time.isoformat(),
            "entity_ids": ["sensor.forbidden"],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "no_attributes": True,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    response = await client.receive_json()
    assert response["type"] == "event"
    assert response["event"]["states"] == {}

    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": response["id"]}
    )
    response = await client.receive_json()
    assert response["success"]
