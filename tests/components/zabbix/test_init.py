"""Tests for Zabbix publishing and recovery."""

import asyncio
from datetime import timedelta
import json
import logging
import os
import socket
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


@pytest.mark.parametrize(
    ("error", "description"),
    [
        (
            UnicodeEncodeError("utf-8", "private\ud800", 7, 8, "private"),
            "could not encode outgoing data",
        ),
        (KeyError("private"), "could not process the request or response"),
        (socket.gaierror(-2, "private"), "host name resolution failed"),
        (ConnectionResetError("private"), "connection reset by peer"),
        (ConnectionRefusedError("private"), "connection refused"),
        (
            OSError({"response": "failed", "info": "private"}),
            "server returned an unsuccessful response",
        ),
        (
            ProcessingError("Error creating socket for private"),
            "could not create a network socket",
        ),
        (
            ProcessingError("private\nforged log entry"),
            "could not process the request or response",
        ),
        (json.JSONDecodeError("private", "private", 0), "response is not valid JSON"),
        (
            UnicodeDecodeError("utf-8", b"private", 0, 1, "private"),
            "response contains invalid text encoding",
        ),
    ],
)
async def test_safe_error_descriptions(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    description: str,
) -> None:
    """Describe discovery and measurement failures without exposing reply data."""
    caplog.set_level(logging.DEBUG, logger=zabbix.__name__)
    with (
        patch("homeassistant.components.zabbix.Sender") as sender,
        patch("homeassistant.components.zabbix.BATCH_BUFFER_SIZE", 1),
        patch.object(zabbix.ZabbixThread, "MAX_TRIES", 0),
    ):
        sender.return_value.send.side_effect = error
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: PUBLISHER})
        hass.states.async_set(ROOM, "1")
        hass.states.async_set(ROOM, "2")
        await hass.async_block_till_done()
        await hass.async_stop()

    records = [record for record in caplog.records if record.name == zabbix.__name__]
    errors = [
        record.getMessage() for record in records if record.levelno == logging.ERROR
    ]
    assert len(errors) == 2
    assert "discovery items" in errors[0]
    assert "measurements" in errors[1]
    assert all(description in message for message in errors)
    assert any(
        record.levelno == logging.DEBUG and record.getMessage() == errors[1]
        for record in records
    )
    formatter = logging.Formatter()
    for record in records:
        assert record.exc_info is None
        assert "private" not in formatter.format(record)
        assert "Invalid Zabbix response" not in record.getMessage()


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
    assert (
        "Zabbix accepted all discovery items in this batch (batches with rejections=2)"
        in caplog.messages
    )
    assert (
        "Zabbix accepted all measurements in this batch (batches with rejections=2)"
        in caplog.messages
    )


@pytest.mark.parametrize("error", [ProcessingError("offline"), TimeoutError()])
async def test_repeated_outages(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """Retry the entire batch and log changes in the cause of an outage."""
    caplog.set_level(logging.INFO, logger=zabbix.__name__)
    attempts: asyncio.Queue[list[tuple[str, str, str]]] = asyncio.Queue()
    accepted = Mock(processed=2, failed=0)
    partial = Mock(processed=1, failed=1)
    # Each group contains the sender replies for one state change.
    connection_error = ProcessingError("Couldn't connect to all of cluster nodes: []")
    replies = (
        [ValueError()],
        [ValueError()],
        [ProcessingError("Received unexpected response: id=1")] * 4,
        [ProcessingError("Received unexpected response: id=2")] * 4,
        [connection_error] * 4,
        [OSError(5, "offline")] * 4,
        [TimeoutError()] * 4,
        [OSError(5, "still offline")] * 4,
        [OSError(6, "offline")] * 4,
        [error, partial],
        [OSError(5, "offline")] * 4,
        [accepted],
    )
    reply = Mock(
        side_effect=[
            Mock(processed=1, failed=0),
            partial,
            *(result for group in replies for result in group),
        ]
    )

    def send(items: list[ItemValue]) -> Mock:
        batch = [(item.host, item.key, item.value) for item in items]
        hass.loop.call_soon_threadsafe(attempts.put_nowait, batch)
        return reply()

    with (
        patch("homeassistant.components.zabbix.Sender") as sender,
        patch("homeassistant.components.zabbix.BATCH_TIMEOUT", 0),
        patch("homeassistant.components.zabbix.RETRY_DELAY", 0),
    ):
        sender.return_value.send.side_effect = send
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: PUBLISHER})
        hass.states.async_set(ROOM, "0", {"temperature": 21})
        async with asyncio.timeout(5):
            [(host, key, payload)] = await attempts.get()
            assert (host, key) == ("test", DISCOVERY)
            assert json.loads(payload) == [
                {"{#KEY}": ROOM},
                {"{#KEY}": "sensor.room/temperature"},
            ]
            assert await attempts.get() == [
                ("test", VALUE, "0.0"),
                ("test", "homeassistant.float[sensor.room/temperature]", "21.0"),
            ]
            for value, group in enumerate(replies, start=1):
                hass.states.async_set(ROOM, str(value), {"temperature": 21 + value})
                expected = [
                    ("test", VALUE, str(float(value))),
                    (
                        "test",
                        "homeassistant.float[sensor.room/temperature]",
                        str(21.0 + value),
                    ),
                ]
                for _ in group:
                    assert await attempts.get() == expected
        await hass.async_stop()
        assert attempts.empty()
    assert [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == zabbix.__name__ and record.levelno >= logging.INFO
    ] == [
        (logging.WARNING, "Zabbix accepted 1 of 2 measurements"),
        (
            logging.ERROR,
            "Zabbix error for measurements: could not process the request or response (ValueError)",
        ),
        (
            logging.ERROR,
            "Failed to send Zabbix measurements: response is missing processing statistics (ProcessingError)",
        ),
        (
            logging.ERROR,
            "Failed to send Zabbix measurements: could not connect to any Zabbix node (ProcessingError)",
        ),
        (
            logging.ERROR,
            f"Failed to send Zabbix measurements: {os.strerror(5)} (OSError, errno=5)",
        ),
        (
            logging.ERROR,
            "Failed to send Zabbix measurements: operation timed out (TimeoutError)",
        ),
        (
            logging.ERROR,
            f"Failed to send Zabbix measurements: {os.strerror(6)} (OSError, errno=6)",
        ),
        (logging.INFO, "Zabbix is responding again for measurements (failed sends=9)"),
        (
            logging.ERROR,
            f"Failed to send Zabbix measurements: {os.strerror(5)} (OSError, errno=5)",
        ),
        (logging.INFO, "Zabbix is responding again for measurements (failed sends=1)"),
        (
            logging.INFO,
            "Zabbix accepted all measurements in this batch (batches with rejections=2)",
        ),
    ]


def test_backlog() -> None:
    """Keep events queued for five minutes and drop expired events."""
    worker = zabbix.ZabbixThread(Mock(), Mock(), "test")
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
