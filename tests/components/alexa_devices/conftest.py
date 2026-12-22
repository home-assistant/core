"""Alexa Devices tests configuration."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from aioamazondevices.structures import (
    AmazonDevice,
    AmazonSchedule,
    AmazonTimer,
    TimerChange,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.alexa_devices.const import (
    CONF_LOGIN_DATA,
    CONF_SITE,
    DOMAIN,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

from .const import (
    TEST_DEVICE_1,
    TEST_DEVICE_1_SENSORS,
    TEST_DEVICE_1_SN,
    TEST_DEVICE_2_SENSORS,
    TEST_DEVICE_2_SN,
    TEST_DEVICE_AQM_SENSORS,
    TEST_DEVICE_AQM_SN,
    TEST_DEVICE_GLOW_SENSORS,
    TEST_DEVICE_GLOW_SN,
    TEST_DEVICE_PLUG_SENSORS,
    TEST_DEVICE_PLUG_SN,
    TEST_DEVICE_THERMOSTAT_SENSORS,
    TEST_DEVICE_THERMOSTAT_SN,
    TEST_NOTIFICATIONS,
    TEST_PASSWORD,
    TEST_TIMERS,
    TEST_USER_ID,
    TEST_USERNAME,
    TEST_VOCAL_RECORD_INITIAL,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.alexa_devices.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_amazon_devices_client() -> Generator[AsyncMock]:
    """Mock an Alexa Devices client."""
    with (
        patch(
            "homeassistant.components.alexa_devices.coordinator.AmazonEchoApi",
            autospec=True,
        ) as mock_client,
        patch(
            "homeassistant.components.alexa_devices.config_flow.AmazonEchoApi",
            new=mock_client,
        ),
    ):
        client = mock_client.return_value
        client.login = AsyncMock()
        client.login.login_mode_interactive.return_value = {
            "customer_info": {"user_id": TEST_USER_ID},
            CONF_SITE: "https://www.amazon.com",
        }
        client.get_devices_data.return_value = {
            TEST_DEVICE_1_SN: deepcopy(TEST_DEVICE_1)
        }
        client.sensors = {
            TEST_DEVICE_1_SN: deepcopy(TEST_DEVICE_1_SENSORS),
            TEST_DEVICE_2_SN: deepcopy(TEST_DEVICE_2_SENSORS),
            TEST_DEVICE_AQM_SN: deepcopy(TEST_DEVICE_AQM_SENSORS),
            TEST_DEVICE_GLOW_SN: deepcopy(TEST_DEVICE_GLOW_SENSORS),
            TEST_DEVICE_THERMOSTAT_SN: deepcopy(TEST_DEVICE_THERMOSTAT_SENSORS),
            TEST_DEVICE_PLUG_SN: deepcopy(TEST_DEVICE_PLUG_SENSORS),
        }
        client.get_default_device = AsyncMock(return_value=deepcopy(TEST_DEVICE_1))
        client.routines = ["Test Routine"]
        client.sync_history_state = AsyncMock(
            return_value={TEST_DEVICE_1_SN: TEST_VOCAL_RECORD_INITIAL}
        )
        client.on_history_event = MagicMock()
        client.on_volume_state_event = MagicMock()
        client.on_media_state_event = MagicMock()
        client.on_todo_event = MagicMock()
        client.on_notification_event = MagicMock()
        notification_event_handler: list[
            Callable[[dict[str, dict[str, AmazonSchedule]]], Awaitable[None]]
        ] = []
        client.on_notification_event.append.side_effect = (
            notification_event_handler.append
        )
        client.on_timers_event = MagicMock()
        timers_event_handler: list[
            Callable[[dict[str, list[AmazonTimer]]], Awaitable[None]]
        ] = []
        client.on_timers_event.append.side_effect = timers_event_handler.append

        async def _sync_notifications() -> None:
            # One fetch feeds both the notification and the timer event
            assert notification_event_handler, (
                "on_notification_event handler was not registered"
            )
            assert timers_event_handler, "on_timers_event handler was not registered"
            await notification_event_handler[0](deepcopy(TEST_NOTIFICATIONS))
            await timers_event_handler[0](deepcopy(TEST_TIMERS))

        client.sync_notifications = AsyncMock(side_effect=_sync_notifications)

        async def _change_timer(timer_id: str, delta: timedelta) -> TimerChange:
            # The library returns the resulting timer and the delta it actually
            # applied; the integration re-reads state via sync and only consumes
            # the applied delta.
            timer = next(
                timer
                for timers in TEST_TIMERS.values()
                for timer in timers
                if timer.id == timer_id
            )
            return TimerChange(timer=deepcopy(timer), applied=delta)

        client.change_timer.side_effect = _change_timer
        client.on_dnd_event = MagicMock()
        client.on_sensor_event = MagicMock()
        dnd_event_handler: list[Callable[[dict[str, bool]], Awaitable[None]]] = []
        client.on_dnd_event.append.side_effect = dnd_event_handler.append

        dnd_states: dict[str, bool] = {}

        async def _sync_dnd_state() -> None:
            assert dnd_event_handler, "on_dnd_event handler was not registered"
            dnd_states.clear()
            dnd_states.update(
                {
                    serial_num: False
                    for serial_num, device in client.get_devices_data.return_value.items()
                    if device.voice_control_supported
                }
            )
            await dnd_event_handler[0](dict(dnd_states))

        client.sync_dnd_state = AsyncMock(side_effect=_sync_dnd_state)

        async def _set_do_not_disturb(device: AmazonDevice, enable: bool) -> None:
            assert dnd_event_handler, "on_dnd_event handler was not registered"
            dnd_states[device.serial_number] = enable
            await dnd_event_handler[0](dict(dnd_states))

        client.set_do_not_disturb = AsyncMock(side_effect=_set_do_not_disturb)

        async def _start_http2_processing(*_args, **_kwargs) -> asyncio.Task[None]:
            async def _completed_task() -> None:
                return

            return asyncio.create_task(_completed_task())

        client.start_http2_processing = AsyncMock(side_effect=_start_http2_processing)
        client.stop_http2_processing = AsyncMock()
        client.send_sound_notification = AsyncMock()
        yield client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TEST_USERNAME,
        data={
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_LOGIN_DATA: {
                "session": "test-session",
                CONF_SITE: "https://www.amazon.com",
                "account_customer_id": "fake_customer_id",
                "customer_info": {
                    "given_name": "Fake",
                    "user_id": TEST_USER_ID,
                },
                "device_info": {"device_serial_number": "fake_serial_number"},
            },
        },
        unique_id=TEST_USER_ID,
        version=1,
        minor_version=4,
    )
