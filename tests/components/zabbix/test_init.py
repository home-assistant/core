"""Tests for Zabbix publishing and recovery."""

from datetime import timedelta
import json
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import async_fire_time_changed
from zabbix_utils import ItemValue
from zabbix_utils.exceptions import APIRequestError, ProcessingError

from homeassistant.components import zabbix
from homeassistant.components.zabbix import sensor
from homeassistant.components.zabbix.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import PlatformNotReady
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

PUBLISHER = {CONF_HOST: "example.com", zabbix.CONF_PUBLISH_STATES_HOST: "test"}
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


async def test_sender_only(hass: HomeAssistant) -> None:
    """A publisher without credentials only contacts the trapper."""
    with (
        patch("homeassistant.components.zabbix.ZabbixAPI") as api,
        patch("homeassistant.components.zabbix.Sender") as sender,
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: PUBLISHER})
        api.assert_not_called()
        sender.assert_called_once_with(server="example.com", port=10051, timeout=5)
        sender.return_value.send.return_value = Mock(processed=1, failed=0)
        hass.states.async_set("sensor.room", "21")
        await hass.async_block_till_done()
        await hass.async_stop()
    assert (
        sender.return_value.send.call_args.args[0][0].key
        == "homeassistant.float[sensor.room]"
    )


@pytest.mark.parametrize("error", [ProcessingError("offline"), TimeoutError()])
async def test_api_retry(hass: HomeAssistant, error: Exception) -> None:
    """An API outage should not block or duplicate state publishing."""
    with (
        patch("homeassistant.components.zabbix.ZabbixAPI") as api,
        patch("homeassistant.components.zabbix.Sender") as sender,
    ):
        client = Mock()
        api.side_effect = [error, client]
        assert await async_setup_component(
            hass, DOMAIN, {DOMAIN: PUBLISHER | CREDENTIALS}
        )
        sender.assert_called_once()
        with pytest.raises(PlatformNotReady):
            sensor.setup_platform(hass, {}, Mock())
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()
        assert hass.data[DOMAIN] is client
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


def test_discovery_retry(worker: zabbix.ZabbixThread) -> None:
    """Retry rejected discovery with all known keys at the next eligible batch."""
    worker.float_keys.add("sensor.room")
    worker.string_keys.add("sensor.mode")
    metrics = [ItemValue("test", "homeassistant.float[sensor.room]", 21)]
    send = worker.zabbix_sender.send
    accepted = Mock(processed=1, failed=0)
    send.side_effect = [
        Mock(processed=1, failed=1),
        accepted,
        accepted,
        Mock(processed=2, failed=0),
        accepted,
        accepted,
    ]
    with patch("homeassistant.components.zabbix.time") as clock:
        for now in (0, 299, 300, 301):
            clock.monotonic.return_value = now
            worker.write_to_zabbix(metrics)
    batches = [call.args[0] for call in send.call_args_list]
    assert len(batches) == 6
    for idx in (0, 3):
        assert {item.key: json.loads(item.value) for item in batches[idx]} == {
            "homeassistant.floats_discovery": [{"{#KEY}": "sensor.room"}],
            "homeassistant.strings_discovery": [{"{#KEY}": "sensor.mode"}],
        }
    assert batches[1:3] == batches[4:] == [metrics, metrics]


def test_rejected_values(worker: zabbix.ZabbixThread) -> None:
    """Refresh discovery after rejection without replaying the rejected values."""
    worker.float_keys.add("sensor.room")
    send = worker.zabbix_sender.send
    accepted = Mock(processed=1, failed=0)
    send.side_effect = [
        accepted,
        Mock(processed=0, failed=1),
        accepted,
        accepted,
        accepted,
    ]
    with patch("homeassistant.components.zabbix.time") as clock:
        for now in (0, 3599, 3600):
            clock.monotonic.return_value = now
            worker.write_to_zabbix(
                [ItemValue("test", "homeassistant.float[sensor.room]", now)]
            )
    assert [call.args[0][0].key for call in send.call_args_list] == [
        "homeassistant.floats_discovery",
        "homeassistant.float[sensor.room]",
        "homeassistant.float[sensor.room]",
        "homeassistant.floats_discovery",
        "homeassistant.float[sensor.room]",
    ]


def test_connection_retry(worker: zabbix.ZabbixThread) -> None:
    """Retry connection failures before any values have been sent."""
    send = worker.zabbix_sender.send
    send.side_effect = [ProcessingError("offline"), Mock(processed=1, failed=0)]
    with patch("homeassistant.components.zabbix.RETRY_DELAY", 0):
        worker.write_to_zabbix([ItemValue("test", "key", 1)])
    assert send.call_count == 2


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
    worker.queue.put(None)
    with (
        patch("homeassistant.components.zabbix.time") as clock,
        patch.object(worker, "event_to_metrics", return_value=[]) as convert,
    ):
        clock.monotonic.return_value = 360
        worker.get_metrics()
    convert.assert_called_once_with(recent, set(), set())
