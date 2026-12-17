"""Tests for Zabbix publishing and recovery."""

import asyncio
from datetime import timedelta
import json
import logging
import threading
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from zabbix_utils import ItemValue
from zabbix_utils.exceptions import APIRequestError, ProcessingError

from homeassistant.components import zabbix
from homeassistant.components.zabbix.const import DOMAIN
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

PUBLISHER = {CONF_HOST: "example.com", zabbix.CONF_PUBLISH_STATES_HOST: "test"}
ROOM = "sensor.room"
DISCOVERY = "homeassistant.floats_discovery"
VALUE = "homeassistant.float[sensor.room]"
CREDENTIALS = {CONF_USERNAME: "user", CONF_PASSWORD: "password"}


@pytest.fixture(autouse=True)
def clear_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate the API client's environment defaults."""
    for name in ("ZABBIX_TOKEN", "ZABBIX_USER", "ZABBIX_PASSWORD"):
        monkeypatch.delenv(name, raising=False)


async def test_environment_token(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publishers with an API token in the environment still load the API."""
    monkeypatch.setenv("ZABBIX_TOKEN", "test-token")
    with (
        patch("homeassistant.components.zabbix.ZabbixAPI") as api,
        patch("homeassistant.components.zabbix.Sender"),
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: PUBLISHER})
        assert hass.data[DOMAIN] is api.return_value


async def test_incomplete_credentials(hass: HomeAssistant) -> None:
    """Do not retry a login with a missing password."""
    with patch("homeassistant.components.zabbix.ZabbixAPI") as api:
        assert not await async_setup_component(
            hass, DOMAIN, {DOMAIN: PUBLISHER | {CONF_USERNAME: "user"}}
        )
        api.assert_not_called()


@pytest.mark.parametrize("count", [1, 250], ids=["new_entity", "multiple_batches"])
async def test_sender_only(hass: HomeAssistant, count: int) -> None:
    """Flush discovery and all queued measurements when stopping a publisher."""
    stopping = threading.Event()

    def send(items: list[ItemValue]) -> Mock:
        # Keep the first batch in flight until Home Assistant starts shutting down.
        stopping.wait(5)
        return Mock(processed=len(items), failed=0)

    with (
        patch("homeassistant.components.zabbix.ZabbixAPI") as api,
        patch("homeassistant.components.zabbix.Sender") as sender,
    ):
        sender.return_value.send.side_effect = send
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: PUBLISHER})
        api.assert_not_called()
        sender.assert_called_once_with(server="example.com", port=10051, timeout=5)
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, lambda _: stopping.set())
        for value in range(count):
            hass.states.async_set(ROOM, str(value))
        await hass.async_block_till_done()
        await hass.async_stop()

    items = [
        item
        for call in sender.return_value.send.call_args_list
        for item in call.args[0]
    ]
    assert items[0].key == DISCOVERY
    assert json.loads(items[0].value) == [{"{#KEY}": ROOM}]
    assert [(item.key, float(item.value)) for item in items[1:]] == [
        (VALUE, value) for value in range(count)
    ]


@pytest.mark.parametrize("error", [ProcessingError("offline"), TimeoutError()])
async def test_api_retry(
    hass: HomeAssistant, error: Exception, freezer: FrozenDateTimeFactory
) -> None:
    """Recover the trigger sensor after an API outage without duplicating the sender."""
    config = {
        DOMAIN: PUBLISHER | CREDENTIALS,
        "sensor": [{"platform": DOMAIN, "triggers": None}],
    }
    with (
        patch("homeassistant.components.zabbix.ZabbixAPI") as api,
        patch("homeassistant.components.zabbix.Sender") as sender,
    ):
        client = Mock()
        client.trigger.get.return_value = [{"triggerid": "1"}, {"triggerid": "2"}]
        api.side_effect = [error, client]
        sender.return_value.send.return_value = Mock(processed=1, failed=0)
        assert await async_setup_component(hass, DOMAIN, config)
        assert await async_setup_component(hass, "sensor", config)
        await hass.async_block_till_done()
        sender.assert_called_once()
        assert hass.states.get("sensor.zabbix") is None
        # The platform retries after 30 and 90 seconds, the API reconnects at 60.
        for _ in range(3):
            freezer.tick(30)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
        await async_update_entity(hass, "sensor.zabbix")
        assert hass.states.get("sensor.zabbix").state == "2"
        api.assert_called_with(
            url="http://example.com/zabbix", user="user", password="password"
        )
        sender.assert_called_once()


async def test_failed_login(hass: HomeAssistant) -> None:
    """Rejected credentials should not schedule a retry."""
    with patch(
        "homeassistant.components.zabbix.ZabbixAPI",
        side_effect=APIRequestError("denied"),
    ) as api:
        assert not await async_setup_component(
            hass, DOMAIN, {DOMAIN: PUBLISHER | CREDENTIALS}
        )
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()
        api.assert_called_once()


@pytest.fixture
def worker() -> zabbix.ZabbixThread:
    """Create a sender with an offline transport."""
    sender = Mock(socket_wrapper=None)
    sender.send.return_value = Mock(processed=1, failed=0)
    return zabbix.ZabbixThread(sender, Mock(), "test")


async def test_discovery_retry(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Retry discovery and refresh rejected items without replaying measurements."""
    caplog.set_level(logging.INFO, logger=zabbix.__name__)
    sent: asyncio.Queue[list[ItemValue]] = asyncio.Queue()
    accepted = Mock(processed=2, failed=0)
    partial = Mock(processed=1, failed=1)
    discovery_results = iter((partial, partial, accepted, accepted))
    measurement_results = iter(
        (accepted, accepted, accepted, partial, partial, accepted)
    )

    def send(items: list[ItemValue]) -> Mock:
        hass.loop.call_soon_threadsafe(sent.put_nowait, items)
        if items[0].key == DISCOVERY:
            return next(discovery_results)
        return next(measurement_results)

    with (
        patch("homeassistant.components.zabbix.Sender") as sender,
        patch("homeassistant.components.zabbix.BATCH_TIMEOUT", 0),
        patch("homeassistant.components.zabbix.time") as clock,
    ):
        clock.monotonic.return_value = 0
        sender.return_value.send.side_effect = send
        config = {DOMAIN: PUBLISHER | {zabbix.CONF_PUBLISH_STRING_STATES: True}}
        assert await async_setup_component(hass, DOMAIN, config)
        # Retry failed discovery after 5 minutes, then refresh it an hour after recovery.
        for now, discoveries in (
            (0, 1),
            (299, 0),
            (300, 1),
            (600, 1),
            (4199, 0),
            (4200, 1),
        ):
            clock.monotonic.return_value = now
            hass.states.async_set(ROOM, f"mode_{now}", {"temperature": now})
            async with asyncio.timeout(5):
                for _ in range(discoveries):
                    assert {
                        item.key: json.loads(item.value) for item in await sent.get()
                    } == {
                        DISCOVERY: [{"{#KEY}": "sensor.room/temperature"}],
                        "homeassistant.strings_discovery": [{"{#KEY}": ROOM}],
                    }
                assert {item.key: item.value for item in await sent.get()} == {
                    "homeassistant.float[sensor.room/temperature]": str(float(now)),
                    "homeassistant.string[sensor.room]": f"mode_{now}",
                }
        await hass.async_stop()
        assert sent.empty()

    assert caplog.messages.count("Zabbix accepted 1 of 2 discovery items") == 1
    assert caplog.messages.count("Zabbix accepted 1 of 2 measurements") == 1
    assert "Zabbix discovery resumed after 2 failed attempts" in caplog.messages
    assert "Zabbix resumed after 2 failed batches" in caplog.messages


async def test_repeated_outages(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Retry offline measurements, logging once per outage and once on recovery."""
    caplog.set_level(logging.INFO, logger=zabbix.__name__)
    attempts: asyncio.Queue[str] = asyncio.Queue()
    accepted = Mock(processed=1, failed=0)
    # Two exhausted batches, a successful retry and a second outage.
    reply = Mock(
        side_effect=[
            accepted,
            *[OSError("offline")] * 8,
            ProcessingError("offline"),
            accepted,
            *[OSError("offline")] * 4,
        ]
    )

    def send(items: list[ItemValue]) -> Mock:
        hass.loop.call_soon_threadsafe(attempts.put_nowait, items[0].key)
        return reply()

    with (
        patch("homeassistant.components.zabbix.Sender") as sender,
        patch("homeassistant.components.zabbix.BATCH_TIMEOUT", 0),
        patch("homeassistant.components.zabbix.RETRY_DELAY", 0),
    ):
        sender.return_value.send.side_effect = send
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: PUBLISHER})
        hass.states.async_set(ROOM, "0")
        assert await asyncio.wait_for(attempts.get(), timeout=5) == DISCOVERY
        for _ in range(4):
            assert await asyncio.wait_for(attempts.get(), timeout=5) == VALUE
        for value, count in ((1, 4), (2, 2), (3, 4)):
            hass.states.async_set(ROOM, str(value))
            for _ in range(count):
                assert await asyncio.wait_for(attempts.get(), timeout=5) == VALUE
        await hass.async_stop()
        assert attempts.empty()
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == zabbix.__name__ and record.levelno >= logging.INFO
    ] == [
        "Failed to send Zabbix measurements: offline",
        "Zabbix resumed after 2 failed batches",
        "Failed to send Zabbix measurements: offline",
    ]


def test_uncertain_delivery(worker: zabbix.ZabbixThread) -> None:
    """Do not replay a batch after a socket connected, even across chunks."""

    def send(_items: list[ItemValue]) -> None:
        worker.zabbix_sender.socket_wrapper(Mock(), {})
        raise ProcessingError("connection to the next chunk failed")

    worker.zabbix_sender.send.side_effect = send
    with patch("homeassistant.components.zabbix.RETRY_DELAY", 0):
        worker.write_to_zabbix([ItemValue("test", "key", 1)])
    worker.zabbix_sender.send.assert_called_once()


def test_backlog(worker: zabbix.ZabbixThread) -> None:
    """Keep events queued for five minutes and drop expired events."""
    old, recent = Mock(), Mock()
    worker.queue.put((0, old))
    worker.queue.put((60, recent))
    worker.queue.shutdown()
    with (
        patch("homeassistant.components.zabbix.time") as clock,
        patch.object(worker, "event_to_metrics", return_value=[]) as convert,
    ):
        clock.monotonic.return_value = 360
        worker.get_metrics()
    convert.assert_called_once_with(recent, set(), set())
