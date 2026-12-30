"""Test function in gateway.py."""

import asyncio
from collections.abc import Callable, Generator
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from mysensors import BaseSyncGateway
from mysensors.sensor import Sensor
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.typing import MqttMockHAClient

from homeassistant.components.mysensors.const import (
    CONF_GATEWAY_TYPE,
    CONF_GATEWAY_TYPE_MQTT,
    CONF_RETAIN,
    CONF_TOPIC_IN_PREFIX,
    CONF_TOPIC_OUT_PREFIX,
    CONF_VERSION,
    DOMAIN,
)
from homeassistant.components.mysensors.gateway import is_serial_port
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import connect_forever

NOT_READY_TIMEOUT = 0.01
MQTT_ENTRY_DATA = {
    CONF_GATEWAY_TYPE: CONF_GATEWAY_TYPE_MQTT,
    CONF_DEVICE: "mqtt",
    CONF_VERSION: "2.3",
    CONF_TOPIC_IN_PREFIX: "in",
    CONF_TOPIC_OUT_PREFIX: "out",
    CONF_RETAIN: False,
}


@pytest.fixture
def gateway_not_ready(transport: MagicMock) -> Generator[list[asyncio.Task]]:
    """Make the gateway never finish connecting.

    Yield the tasks that run the connect attempts.
    """
    connect_tasks: list[asyncio.Task] = []

    async def track_connect() -> None:
        """Track the connect attempt and never finish it."""
        task = asyncio.current_task()
        assert task is not None
        connect_tasks.append(task)
        await connect_forever()

    transport.return_value.connect.side_effect = track_connect
    with patch(
        "homeassistant.components.mysensors.gateway.GATEWAY_READY_TIMEOUT",
        NOT_READY_TIMEOUT,
    ):
        yield connect_tasks


@pytest.mark.parametrize(
    ("port", "expect_valid"),
    [
        ("COM5", True),
        ("asdf", False),
        ("COM17", True),
        ("COM", False),
        ("/dev/ttyACM0", False),
    ],
)
def test_is_serial_port_windows(
    hass: HomeAssistant, port: str, expect_valid: bool
) -> None:
    """Test windows serial port."""

    with patch("sys.platform", "win32"):
        try:
            is_serial_port(port)
        except probatio.Invalid:
            assert not expect_valid
        else:
            assert expect_valid


def test_is_serial_port_unix() -> None:
    """Test that a unix serial port is validated as a device."""
    with (
        patch("sys.platform", "linux"),
        patch(
            "homeassistant.components.mysensors.gateway.cv.isdevice",
            return_value="/dev/ttyACM0",
        ) as is_device,
    ):
        assert is_serial_port("/dev/ttyACM0") == "/dev/ttyACM0"

    is_device.assert_called_once_with("/dev/ttyACM0")


async def test_tcp_gateway(
    hass: HomeAssistant,
    tcp_transport: MagicMock,
    tcp_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setting up and unloading a TCP gateway."""
    tcp_entry.add_to_hass(hass)

    # The mocked gateway connects at once. Fail fast if it does not.
    with patch("homeassistant.components.mysensors.gateway.GATEWAY_READY_TIMEOUT", 1):
        assert await hass.config_entries.async_setup(tcp_entry.entry_id)
        await hass.async_block_till_done()

    assert tcp_entry.state is ConfigEntryState.LOADED
    assert "not connected after" not in caplog.text
    assert tcp_transport.call_count == 1
    gateway = tcp_transport.call_args[0][0]
    assert gateway.server_address == ("127.0.0.1", 5004)

    assert await hass.config_entries.async_unload(tcp_entry.entry_id)

    assert tcp_entry.state is ConfigEntryState.NOT_LOADED
    assert tcp_transport.return_value.disconnect.call_count == 1


async def test_mqtt_gateway_without_mqtt(hass: HomeAssistant) -> None:
    """Test that the MQTT gateway is not set up without the MQTT integration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MQTT_ENTRY_DATA,
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == "Gateway setup failed"


@pytest.mark.usefixtures("gateway_not_ready")
async def test_gateway_ready_timeout(
    hass: HomeAssistant,
    serial_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that setup continues when the gateway does not connect in time."""
    serial_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(serial_entry.entry_id)
    await hass.async_block_till_done()

    assert serial_entry.state is ConfigEntryState.LOADED
    assert (
        "Gateway /test/device not connected after "
        f"{NOT_READY_TIMEOUT} secs so continuing with setup" in caplog.text
    )

    assert await hass.config_entries.async_unload(serial_entry.entry_id)


async def test_unload_with_pending_start(
    hass: HomeAssistant,
    transport: MagicMock,
    gateway_not_ready: list[asyncio.Task],
    serial_entry: MockConfigEntry,
) -> None:
    """Test that unloading cancels a gateway start that is still pending."""
    serial_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(serial_entry.entry_id)
    await hass.async_block_till_done()

    assert len(gateway_not_ready) == 1
    connect_task = gateway_not_ready[0]
    assert not connect_task.done()

    assert await hass.config_entries.async_unload(serial_entry.entry_id)
    await asyncio.wait([connect_task], timeout=1)

    assert connect_task.cancelled()
    assert transport.return_value.disconnect.call_count == 1


async def test_home_assistant_stop(
    hass: HomeAssistant, transport: MagicMock, integration: MockConfigEntry
) -> None:
    """Test that the gateway is stopped when Home Assistant stops."""
    assert transport.return_value.disconnect.call_count == 0

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert transport.return_value.disconnect.call_count == 1


async def test_persistent_node_without_sketch_name(
    hass: HomeAssistant,
    transport: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    door_sensor: Sensor,
    serial_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a persistent node without sketch name is not discovered."""
    door_sensor.sketch_name = None
    serial_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(serial_entry.entry_id)
    await hass.async_block_till_done()

    assert serial_entry.state is ConfigEntryState.LOADED
    assert 1 in transport.call_args[0][0].sensors
    assert "Node 1 is missing sketch name" in caplog.text
    assert not dr.async_entries_for_config_entry(device_registry, serial_entry.entry_id)
    assert not er.async_entries_for_config_entry(entity_registry, serial_entry.entry_id)


@pytest.mark.usefixtures("door_sensor")
async def test_message_without_handler(
    hass: HomeAssistant,
    gateway: BaseSyncGateway,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a message type without a handler is ignored."""
    gateway.tasks.ota.respond_fw_config.return_value = None
    states = hass.states.async_all()

    # A stream firmware config request
    receive_message("1;255;4;0;0;010001000100FFFF\n")
    await hass.async_block_till_done()

    assert gateway.tasks.ota.respond_fw_config.call_count == 1
    assert "Node update: node 1 child 255" in caplog.text
    assert hass.states.async_all() == states
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_mqtt_gateway(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the MQTT gateway subscribes and publishes through MQTT."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MQTT_ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    with (
        patch("mysensors.task.OTAFirmware", autospec=True),
        patch("mysensors.task.load_fw", autospec=True),
        patch("mysensors.task.Persistence", autospec=True) as persistence_class,
        # Fail fast if setup waits for a gateway ready message.
        patch("homeassistant.components.mysensors.gateway.GATEWAY_READY_TIMEOUT", 1),
    ):
        persistence = persistence_class.return_value
        persistence.schedule_save_sensors = AsyncMock()
        persistence.safe_load_sensors = MagicMock()
        persistence.save_sensors = MagicMock()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # MQTT gateways don't send a gateway ready message, so setup doesn't wait.
        assert "not connected after" not in caplog.text

        subscribed_topics = [
            call.args[0] for call in mqtt_mock.async_subscribe.call_args_list
        ]
        assert "in/+/+/3/+/+" in subscribed_topics

        # A time request is answered by publishing the current time
        async_fire_mqtt_message(hass, "in/1/255/3/0/1", "")
        await hass.async_block_till_done()

    published_topics = [call.args[0] for call in mqtt_mock.async_publish.call_args_list]
    assert "out/1/255/3/0/1" in published_topics
