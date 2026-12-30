"""Tests for the async MQTT client wrapper."""

from unittest.mock import Mock

from paho.mqtt.client import MQTTMessage
from paho.mqtt.enums import CallbackAPIVersion, MQTTErrorCode
import pytest

from homeassistant.components.mqtt.async_client import AsyncMQTTClient

# QoS 0 PUBLISH packets with topic "t" and payloads "0" to "4"
PACKETS = b"".join(b"\x30\x04\x00\x01t%d" % i for i in range(5))


@pytest.fixture
def received() -> list[bytes]:
    """Return the list the client adds received payloads to."""
    return []


@pytest.fixture
def client(received: list[bytes]) -> AsyncMQTTClient:
    """Return a client with five packets waiting in the socket."""
    buffer = bytearray(PACKETS)

    def recv(size: int) -> bytes:
        if not buffer:
            raise BlockingIOError
        data = bytes(buffer[:size])
        del buffer[:size]
        return data

    def on_message(_client: AsyncMQTTClient, _userdata: None, msg: MQTTMessage) -> None:
        received.append(msg.payload)

    client = AsyncMQTTClient(CallbackAPIVersion.VERSION2)
    client.setup()
    client.on_message = on_message
    client._sock = Mock(recv=recv)
    return client


@pytest.mark.parametrize(
    ("max_packets", "expected"),
    [
        pytest.param(3, [b"0", b"1", b"2"], id="stops_at_limit"),
        pytest.param(500, [b"0", b"1", b"2", b"3", b"4"], id="reads_all_available"),
    ],
)
def test_loop_read_max_packets(
    client: AsyncMQTTClient,
    received: list[bytes],
    max_packets: int,
    expected: list[bytes],
) -> None:
    """Test loop_read reads up to max_packets packets."""
    assert client.loop_read(max_packets) is MQTTErrorCode.MQTT_ERR_SUCCESS
    assert received == expected


def test_loop_read_connection_lost(client: AsyncMQTTClient) -> None:
    """Test loop_read returns the error when the connection is lost."""
    client._sock.recv = Mock(return_value=b"")
    assert client.loop_read(500) is MQTTErrorCode.MQTT_ERR_CONN_LOST


def test_loop_read_without_socket(client: AsyncMQTTClient) -> None:
    """Test loop_read returns an error when there is no socket."""
    client._sock = None
    assert client.loop_read(500) is MQTTErrorCode.MQTT_ERR_NO_CONN
