"""The tests for the Datadog component."""

import threading
from unittest import mock
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    EVENT_STATE_CHANGED,
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.components.datadog.const import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_PREFIX,
    DEFAULT_RATE,
    DOMAIN,
    SEND_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_LOGBOOK_ENTRY, STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant

from .common import MOCK_DATA, MOCK_OPTIONS, create_mock_state


async def test_invalid_config(hass: HomeAssistant) -> None:
    """Test invalid configuration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host1": "host1"},
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_datadog_setup_full(hass: HomeAssistant) -> None:
    """Test setup with all data."""
    with (
        patch("homeassistant.components.datadog.DogStatsd") as mock_dogstatsd,
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                "host": "host",
                "port": 123,
            },
            options={
                "rate": 1,
                "prefix": "foo",
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert mock_dogstatsd.call_count == 1
        assert mock_dogstatsd.call_args == mock.call(
            host="host", port=123, namespace="foo", disable_telemetry=True
        )


async def test_datadog_setup_defaults(hass: HomeAssistant) -> None:
    """Test setup with defaults."""
    with (
        patch("homeassistant.components.datadog.DogStatsd") as mock_dogstatsd,
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_DATA,
            options=MOCK_OPTIONS,
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        assert mock_dogstatsd.call_count == 1
        assert mock_dogstatsd.call_args == mock.call(
            host="localhost", port=8125, namespace="hass", disable_telemetry=True
        )


async def test_logbook_entry(hass: HomeAssistant) -> None:
    """Test event listener."""
    with (
        patch("homeassistant.components.datadog.DogStatsd") as mock_statsd_class,
        patch(
            "homeassistant.components.datadog.config_flow.DogStatsd", mock_statsd_class
        ),
    ):
        mock_statsd = mock_statsd_class.return_value
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                "host": DEFAULT_HOST,
                "port": DEFAULT_PORT,
            },
            options={
                "rate": DEFAULT_RATE,
                "prefix": DEFAULT_PREFIX,
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        event = {
            "domain": "automation",
            "entity_id": "sensor.foo.bar",
            "message": "foo bar baz",
            "name": "triggered something",
        }
        hass.bus.async_fire(EVENT_LOGBOOK_ENTRY, event)
        await hass.async_block_till_done()

        assert mock_statsd.event.call_count == 1
        assert mock_statsd.event.call_args == mock.call(
            title="Home Assistant",
            message=f"%%% \n **{event['name']}** {event['message']} \n %%%",
            tags=["entity:sensor.foo.bar", "domain:automation"],
        )


async def test_state_changed(hass: HomeAssistant) -> None:
    """Test event listener."""
    with (
        patch("homeassistant.components.datadog.DogStatsd") as mock_statsd_class,
        patch(
            "homeassistant.components.datadog.config_flow.DogStatsd", mock_statsd_class
        ),
    ):
        mock_statsd = mock_statsd_class.return_value
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                "host": "host",
                "port": DEFAULT_PORT,
            },
            options={"prefix": "ha", "rate": DEFAULT_RATE},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        valid = {"1": 1, "1.0": 1.0, STATE_ON: 1, STATE_OFF: 0}

        attributes = {"elevation": 3.2, "temperature": 5.0, "up": True, "down": False}

        for in_, out in valid.items():
            state = create_mock_state("sensor.foobar", in_, attributes)
            hass.states.async_set(state.entity_id, state.state, state.attributes)
            await hass.async_block_till_done()
            assert mock_statsd.gauge.call_count == 5

            for attribute, value in attributes.items():
                value = int(value) if isinstance(value, bool) else value
                mock_statsd.gauge.assert_has_calls(
                    [
                        mock.call(
                            f"ha.sensor.{attribute}",
                            value,
                            sample_rate=1,
                            tags=[f"entity:{state.entity_id}"],
                        )
                    ]
                )

            assert mock_statsd.gauge.call_args == mock.call(
                "ha.sensor",
                out,
                sample_rate=1,
                tags=[f"entity:{state.entity_id}"],
            )

            mock_statsd.gauge.reset_mock()

        for invalid in ("foo", "", object):
            hass.states.async_set("domain.test", invalid, {})
            await hass.async_block_till_done()
            assert not mock_statsd.gauge.called


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test unloading the config entry cleans up properly."""
    client = mock.MagicMock()

    with (
        patch("homeassistant.components.datadog.DogStatsd", return_value=client),
        patch("homeassistant.components.datadog.initialize"),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_DATA,
            options=MOCK_OPTIONS,
        )
        entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.NOT_LOADED

    client.flush.assert_called_once()
    client.close_socket.assert_called_once()


async def test_state_changed_skips_unknown(hass: HomeAssistant) -> None:
    """Test state_changed_listener skips None and unknown states."""
    with (
        patch(
            "homeassistant.components.datadog.config_flow.DogStatsd"
        ) as mock_dogstatsd,
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_DATA,
            options=MOCK_OPTIONS,
        )
        entry.add_to_hass(hass)

        await hass.config_entries.async_setup(entry.entry_id)

        # Test None state
        hass.bus.async_fire(EVENT_STATE_CHANGED, {"new_state": None})
        await hass.async_block_till_done()
        assert not mock_dogstatsd.gauge.called

        # Test STATE_UNKNOWN
        unknown_state = mock.MagicMock()
        unknown_state.state = STATE_UNKNOWN
        hass.bus.async_fire(EVENT_STATE_CHANGED, {"new_state": unknown_state})
        await hass.async_block_till_done()
        assert not mock_dogstatsd.gauge.called


@pytest.mark.parametrize(
    ("resend_unchanged", "expected_calls"),
    [
        pytest.param(
            True,
            [mock.call("hass.sensor", 1.5, sample_rate=1, tags=["entity:sensor.foo"])],
            id="enabled",
        ),
        pytest.param(False, [], id="disabled"),
    ],
)
async def test_unchanged_states_resent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    resend_unchanged: bool,
    expected_calls: list[mock._Call],
) -> None:
    """Test unchanged states are resent on the send interval only when enabled."""
    with patch("homeassistant.components.datadog.DogStatsd") as mock_statsd_class:
        mock_statsd = mock_statsd_class.return_value
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_DATA,
            options={**MOCK_OPTIONS, "resend_unchanged": resend_unchanged},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        hass.states.async_set("sensor.foo", "1.5")
        await hass.async_block_till_done()
        mock_statsd.gauge.reset_mock()

        freezer.tick(SEND_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert mock_statsd.gauge.call_args_list == expected_calls


async def test_sends_are_ordered(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test sends run in order, off the event loop, without stacking resends."""
    started = threading.Event()
    release = threading.Event()
    sent: list[float | str] = []
    send_threads: set[int] = set()

    def blocking_gauge(metric: str, value: float, **kwargs: object) -> None:
        # Hold sends until released so newer sends and the unload queue behind.
        send_threads.add(threading.get_ident())
        started.set()
        release.wait(5)
        sent.append(value)

    with patch("homeassistant.components.datadog.DogStatsd") as mock_statsd_class:
        mock_statsd = mock_statsd_class.return_value
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_DATA,
            options={**MOCK_OPTIONS, "resend_unchanged": True},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        hass.states.async_set("sensor.foo", "1.5")
        await hass.async_block_till_done()
        mock_statsd.gauge.side_effect = blocking_gauge
        mock_statsd.close_socket.side_effect = lambda: sent.append("closed")

        freezer.tick(SEND_INTERVAL)
        async_fire_time_changed(hass)
        assert await hass.async_add_executor_job(started.wait, 5)

        # One more resend queues behind the held one; the next is skipped.
        for _ in range(2):
            freezer.tick(SEND_INTERVAL)
            async_fire_time_changed(hass)
        hass.states.async_set("sensor.foo", "2.5")
        unload = hass.async_create_task(
            hass.config_entries.async_unload(entry.entry_id)
        )
        # Nothing, including the client close, may finish before the held resend.
        assert sent == []
        release.set()
        assert await unload

    assert sent == [1.5, 1.5, 2.5, "closed"]
    assert hass.loop_thread_id not in send_threads


async def test_failed_send_does_not_drop_later_sends(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a failed send does not drop later sends or the client close."""
    started = threading.Event()
    release = threading.Event()
    sent: list[float | str] = []

    def blocking_gauge(metric: str, value: float, **kwargs: object) -> None:
        # Hold the first send so the failing one and the rest queue in one batch.
        started.set()
        release.wait(5)
        sent.append(value)

    with patch("homeassistant.components.datadog.DogStatsd") as mock_statsd_class:
        mock_statsd = mock_statsd_class.return_value
        mock_statsd.gauge.side_effect = blocking_gauge
        mock_statsd.event.side_effect = ValueError("Event payload is too big")
        mock_statsd.close_socket.side_effect = lambda: sent.append("closed")
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_DATA,
            options=MOCK_OPTIONS,
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        hass.states.async_set("sensor.foo", "1.5")
        assert await hass.async_add_executor_job(started.wait, 5)

        hass.bus.async_fire(EVENT_LOGBOOK_ENTRY, {"message": "x" * 9000})
        hass.states.async_set("sensor.foo", "2.5")
        unload = hass.async_create_task(
            hass.config_entries.async_unload(entry.entry_id)
        )
        release.set()
        assert await unload

    assert sent == [1.5, 2.5, "closed"]
    assert "Error sending to Datadog" in caplog.text
