"""Tests for the SMA Home Manager 2.0 (Speedwire) support."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import ipaddress
import socket
import struct
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from pytest_homeassistant.plugins import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.sma import speedwire
from homeassistant.components.sma.const import (
    CONF_DEVICE_TYPE,
    CONF_SERIAL,
    DEFAULT_SCAN_INTERVAL,
    DEVICE_TYPE_HOMEMANAGER,
    DOMAIN,
)
from homeassistant.components.sma.speedwire import HomeManagerTelegram, parse_telegram
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

SERIAL = 3009879169


def _actual(channel: int, raw: int) -> bytes:
    """Build an actual-value record: channel, type 0x04, pad, u32 value."""
    return struct.pack(">HBB", channel, 0x04, 0) + struct.pack(">I", raw)


def _counter(channel: int, raw: int) -> bytes:
    """Build a counter record: channel, type 0x08, pad, u64 value (Ws)."""
    return struct.pack(">HBB", channel, 0x08, 0) + struct.pack(">Q", raw)


def _telegram(serial: int, records: bytes, protocol: int = 0x6069) -> bytes:
    """Build an energy meter telegram with the given records."""
    header = bytearray(28)
    header[0:4] = b"SMA\x00"
    header[12:14] = struct.pack(">H", len(records) + 12)
    header[14:16] = struct.pack(">H", 0x0010)
    header[16:18] = struct.pack(">H", protocol)
    header[20:24] = struct.pack(">I", serial)
    header[24:28] = struct.pack(">I", 42000)
    return bytes(header) + records


RECORDS = b"".join(
    [
        _actual(1, 6761),  # import 676.1 W
        _actual(2, 0),  # export 0.0 W
        _actual(14, 49935),  # 49.935 Hz
        _actual(21, 590),  # L1 import 59.0 W
        _actual(22, 0),  # L1 export 0.0 W
        _actual(31, 1259),  # L1 current 1.259 A
        _actual(32, 232085),  # L1 voltage 232.085 V
        _actual(41, 0),  # L2 import 0.0 W
        _actual(42, 120),  # L2 export 12.0 W
        _actual(51, 933),  # L2 current 0.933 A
        _actual(52, 231323),  # L2 voltage 231.323 V
        _actual(61, 6292),  # L3 import 629.2 W
        _actual(62, 0),  # L3 export 0.0 W
        _actual(71, 2991),  # L3 current 2.991 A
        _actual(72, 232305),  # L3 voltage 232.305 V
        _counter(1, 1234 * 3_600_000),  # 1234 kWh imported
        _counter(2, 56 * 3_600_000),  # 56 kWh exported
    ]
)


def test_parse_telegram_decodes_values() -> None:
    """Decode a telegram with power, phase, frequency and energy records."""
    telegram = parse_telegram(_telegram(SERIAL, RECORDS))

    assert telegram is not None
    assert telegram.serial == SERIAL
    assert telegram.timestamp == 42000
    values = telegram.values
    assert values["power_import"] == pytest.approx(676.1)
    assert values["power_export"] == pytest.approx(0.0)
    assert values["frequency"] == pytest.approx(49.935)
    assert values["L1_power_import"] == pytest.approx(59.0)
    assert values["L1_current"] == pytest.approx(1.259)
    assert values["L1_voltage"] == pytest.approx(232.085)
    assert values["L2_power_export"] == pytest.approx(12.0)
    assert values["L3_power_import"] == pytest.approx(629.2)
    assert values["L3_voltage"] == pytest.approx(232.305)
    assert values["energy_import"] == pytest.approx(1234.0)
    assert values["energy_export"] == pytest.approx(56.0)


def test_parse_telegram_rejects_other_protocol() -> None:
    """Other Speedwire telegrams (e.g. inverter data 0x6065) are ignored."""
    assert parse_telegram(_telegram(SERIAL, RECORDS, protocol=0x6065)) is None


def test_parse_telegram_rejects_non_sma_data() -> None:
    """Datagrams without the SMA signature are ignored."""
    assert parse_telegram(b"HTTP/1.1 200 OK\r\n" + b"\x00" * 40) is None
    assert parse_telegram(b"SMA") is None


def test_parse_telegram_ignores_unknown_channels() -> None:
    """Records for unknown channels do not produce values."""
    telegram = parse_telegram(_telegram(SERIAL, _actual(999, 1)))

    assert telegram is not None
    assert telegram.values == {}


def test_parse_telegram_truncated_record() -> None:
    """A telegram cut off in the middle of a record is parsed without error."""
    telegram = parse_telegram(_telegram(SERIAL, RECORDS)[:-3])

    assert telegram is not None
    assert telegram.serial == SERIAL
    assert telegram.values["power_import"] == pytest.approx(676.1)


@pytest.fixture
def mock_listener() -> MagicMock:
    """Patch the Speedwire listener and return its transport mock."""
    transport = MagicMock()
    with patch(
        "homeassistant.components.sma.async_listen",
        AsyncMock(return_value=transport),
    ) as listen:
        listen.transport = transport
        yield listen


async def test_menu_offers_device_types(hass: HomeAssistant) -> None:
    """The first step offers both device types."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert set(result["menu_options"]) == {"webconnect", "homemanager"}


async def test_homemanager_single_device_creates_entry(
    hass: HomeAssistant, mock_listener: MagicMock
) -> None:
    """A single discovered Home Manager is set up without asking."""
    with patch(
        "homeassistant.components.sma.config_flow.async_discover_serials",
        AsyncMock(return_value={SERIAL}),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "homemanager"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"SMA Home Manager 2.0 ({SERIAL})"
    assert result["data"] == {
        CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER,
        CONF_SERIAL: str(SERIAL),
    }


async def test_homemanager_multiple_devices_select(
    hass: HomeAssistant, mock_listener: MagicMock
) -> None:
    """With several Home Managers, the user picks one from a dropdown."""
    with patch(
        "homeassistant.components.sma.config_flow.async_discover_serials",
        AsyncMock(return_value={SERIAL, 1234567890}),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "homemanager"}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "homemanager_select"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SERIAL: str(SERIAL)}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SERIAL] == str(SERIAL)


async def test_homemanager_no_device_found(hass: HomeAssistant) -> None:
    """No telegrams during discovery aborts the flow."""
    with patch(
        "homeassistant.components.sma.config_flow.async_discover_serials",
        AsyncMock(return_value=set()),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "homemanager"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_homemanager_found"


async def test_homemanager_cannot_bind(hass: HomeAssistant) -> None:
    """A socket error during discovery aborts with a clear reason."""
    with patch(
        "homeassistant.components.sma.config_flow.async_discover_serials",
        AsyncMock(side_effect=OSError("address in use")),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "homemanager"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_bind"


async def test_homemanager_already_configured(hass: HomeAssistant) -> None:
    """A Home Manager that is already set up is not offered again."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.sma.config_flow.async_discover_serials",
        AsyncMock(return_value={SERIAL}),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "homemanager"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_homemanager_sensors_update_from_telegram(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_listener: MagicMock
) -> None:
    """Telegrams from the configured serial update the sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    push = mock_listener.call_args.args[1]
    push(
        HomeManagerTelegram(
            serial=SERIAL,
            timestamp=42000,
            values={
                "power_import": 676.1,
                "power_export": 0.0,
                "L1_power_import": 59.0,
                "L1_power_export": 0.0,
                "frequency": 49.935,
            },
        )
    )
    await hass.async_block_till_done()

    def _state(unique_id: str) -> str | None:
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id is not None
        state = hass.states.get(entity_id)
        return state.state if state else None

    assert _state(f"{SERIAL}_power_net") == "676.1"
    assert _state(f"{SERIAL}_power_import") == "676.1"
    assert _state(f"{SERIAL}_power_export") == "0.0"
    assert _state(f"{SERIAL}_L1_power_net") == "59.0"
    assert _state(f"{SERIAL}_frequency") == "49.935"


async def test_homemanager_ignores_other_serials(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_listener: MagicMock
) -> None:
    """Telegrams from another Home Manager do not change this entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    push = mock_listener.call_args.args[1]
    push(
        HomeManagerTelegram(
            serial=1234567890, timestamp=1, values={"power_import": 5.0}
        )
    )
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{SERIAL}_power_import"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "unavailable"


async def test_homemanager_unavailable_without_any_telegram(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_listener: MagicMock
) -> None:
    """A Home Manager that is offline at startup leaves its sensors unavailable."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{SERIAL}_power_import"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "unavailable"


async def test_homemanager_reconfigure_aborts(hass: HomeAssistant) -> None:
    """Reconfiguring a Home Manager entry explains that there is nothing to change."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_homemanager"


async def test_homemanager_unload_closes_listener(
    hass: HomeAssistant, mock_listener: MagicMock
) -> None:
    """Unloading the entry stops the multicast listener."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    mock_listener.transport.close.assert_called_once()


def test_parse_telegram_truncated_actual_record() -> None:
    """An actual-value record cut short stops parsing without error."""
    telegram = parse_telegram(_telegram(SERIAL, _actual(1, 6761)[:6]))

    assert telegram is not None
    assert "power_import" not in telegram.values


def test_parse_telegram_truncated_counter_record() -> None:
    """A counter record cut short stops parsing without error."""
    telegram = parse_telegram(_telegram(SERIAL, _counter(1, 3_600_000)[:10]))

    assert telegram is not None
    assert "energy_import" not in telegram.values


def test_parse_telegram_skips_unknown_record_type() -> None:
    """Records of an unknown type are skipped by their 8-byte header."""
    records = struct.pack(">HBB", 5, 0x01, 0) + b"\x00\x00\x00\x00" + _actual(1, 100)
    telegram = parse_telegram(_telegram(SERIAL, records))

    assert telegram is not None
    assert telegram.values == {"power_import": 10.0}


def test_parse_telegram_ignores_counter_on_unknown_channel() -> None:
    """Counter records for channels we do not map produce no values."""
    telegram = parse_telegram(_telegram(SERIAL, _counter(99, 3_600_000)))

    assert telegram is not None
    assert telegram.values == {}


def test_protocol_forwards_valid_telegram() -> None:
    """The datagram protocol passes parsed telegrams to its callback."""
    received: list[HomeManagerTelegram] = []
    protocol = speedwire._SpeedwireProtocol(received.append)

    protocol.datagram_received(
        _telegram(SERIAL, _actual(1, 100)), ("192.168.178.116", 9522)
    )
    protocol.datagram_received(b"not speedwire", ("192.168.178.116", 9522))

    assert [t.serial for t in received] == [SERIAL]


def test_protocol_drops_malformed_telegram() -> None:
    """A telegram that fails to decode is dropped without raising."""
    received: list[HomeManagerTelegram] = []
    protocol = speedwire._SpeedwireProtocol(received.append)

    with patch(
        "homeassistant.components.sma.speedwire.parse_telegram",
        side_effect=struct.error("truncated"),
    ):
        protocol.datagram_received(_telegram(SERIAL, RECORDS), ("10.0.0.1", 9522))

    assert received == []


def test_create_multicast_socket_joins_group_on_each_address() -> None:
    """The socket binds the Speedwire port and joins the group on every IPv4 address."""
    with patch("homeassistant.components.sma.speedwire.socket.socket") as socket_cls:
        sock = socket_cls.return_value

        result = speedwire._create_multicast_socket(["192.168.1.10", "10.0.0.5"])

    assert result is sock
    sock.bind.assert_called_once_with(("", speedwire.SPEEDWIRE_PORT))
    for ip in ("192.168.1.10", "10.0.0.5"):
        membership = struct.pack(
            "4s4s",
            socket.inet_aton(speedwire.SPEEDWIRE_MCAST_GROUP),
            socket.inet_aton(ip),
        )
        sock.setsockopt.assert_any_call(
            socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership
        )
    sock.setblocking.assert_called_once_with(False)
    sock.close.assert_not_called()


def test_create_multicast_socket_skips_failing_interface() -> None:
    """An interface that refuses the membership does not stop the others."""
    with patch("homeassistant.components.sma.speedwire.socket.socket") as socket_cls:
        sock = socket_cls.return_value
        bad_ip_membership = struct.pack(
            "4s4s",
            socket.inet_aton(speedwire.SPEEDWIRE_MCAST_GROUP),
            socket.inet_aton("10.0.0.5"),
        )

        def _setsockopt(level: int, option: int, value: bytes) -> None:
            if option == socket.IP_ADD_MEMBERSHIP and value == bad_ip_membership:
                raise OSError("no multicast on this interface")

        sock.setsockopt.side_effect = _setsockopt

        result = speedwire._create_multicast_socket(["192.168.1.10", "10.0.0.5"])

    assert result is sock
    sock.close.assert_not_called()


def test_create_multicast_socket_fails_without_any_interface() -> None:
    """If no interface accepts the membership, the socket is closed and OSError raised."""
    with patch("homeassistant.components.sma.speedwire.socket.socket") as socket_cls:
        sock = socket_cls.return_value
        sock.setsockopt.side_effect = [None, None, OSError("no multicast")]

        with pytest.raises(OSError):
            speedwire._create_multicast_socket(["192.168.1.10"])

    sock.close.assert_called_once()


async def test_async_listen_returns_transport(hass: HomeAssistant) -> None:
    """async_listen creates the datagram endpoint on the IPv4 multicast socket."""
    transport = MagicMock()
    endpoint = AsyncMock(return_value=(transport, None))
    sock = MagicMock()
    create_socket = MagicMock(return_value=sock)
    with (
        patch(
            "homeassistant.components.sma.speedwire.async_get_enabled_source_ips",
            AsyncMock(
                return_value=[
                    ipaddress.ip_address("192.168.1.10"),
                    ipaddress.ip_address("fe80::1"),
                ]
            ),
        ),
        patch(
            "homeassistant.components.sma.speedwire._create_multicast_socket",
            create_socket,
        ),
        patch.object(asyncio.get_running_loop(), "create_datagram_endpoint", endpoint),
    ):
        result = await speedwire.async_listen(hass, lambda _telegram: None)

    assert result is transport
    assert endpoint.call_args.kwargs["sock"] is sock
    assert list(create_socket.call_args.args[0]) == ["192.168.1.10"]


async def test_async_discover_serials(hass: HomeAssistant) -> None:
    """Discovery collects the serials of telegrams seen during the timeout."""
    transport = MagicMock()
    callbacks: list[Callable[[HomeManagerTelegram], None]] = []

    async def _fake_listen(
        _hass: HomeAssistant,
        cb: Callable[[HomeManagerTelegram], None],
    ) -> MagicMock:
        callbacks.append(cb)
        return transport

    async def _fake_sleep(_seconds: float) -> None:
        for serial in (SERIAL, SERIAL, 1234567890):
            callbacks[0](HomeManagerTelegram(serial=serial, timestamp=1, values={}))

    with (
        patch("homeassistant.components.sma.speedwire.async_listen", _fake_listen),
        patch("homeassistant.components.sma.speedwire.asyncio.sleep", _fake_sleep),
    ):
        serials = await speedwire.async_discover_serials(hass, 0)

    assert serials == {SERIAL, 1234567890}
    transport.close.assert_called_once()


async def test_homemanager_setup_retries_when_bind_fails(
    hass: HomeAssistant, mock_listener: MagicMock
) -> None:
    """If the multicast socket cannot be opened, setup is retried later."""
    mock_listener.side_effect = OSError("address in use")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_homemanager_unavailable_after_timeout(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_listener: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Sensors stay available for 60 s after the latest telegram, then go unavailable."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{SERIAL}_power_import"
    )
    assert entity_id is not None

    push = mock_listener.call_args.args[1]
    push(HomeManagerTelegram(serial=SERIAL, timestamp=1, values={"power_import": 1.0}))
    await hass.async_block_till_done()

    # A second telegram at +30 s moves the deadline to +90 s.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    push(HomeManagerTelegram(serial=SERIAL, timestamp=2, values={"power_import": 2.0}))
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=59))  # +89 s
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "2.0"

    freezer.tick(timedelta(seconds=2))  # +91 s
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unavailable"


async def test_homemanager_stop_closes_listener(
    hass: HomeAssistant, mock_listener: MagicMock
) -> None:
    """Stopping Home Assistant stops the multicast listener."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    push = mock_listener.call_args.args[1]
    for timestamp in (1, 2):  # the second one leaves a publish pending
        push(
            HomeManagerTelegram(
                serial=SERIAL, timestamp=timestamp, values={"power_import": 1.0}
            )
        )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_listener.transport.close.assert_called_once()


async def test_homemanager_manual_update_keeps_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_listener: MagicMock
) -> None:
    """A manual entity update does not mark the push-only sensors unavailable."""
    await async_setup_component(hass, HA_DOMAIN, {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    push = mock_listener.call_args.args[1]
    push(HomeManagerTelegram(serial=SERIAL, timestamp=1, values={"power_import": 5.0}))
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{SERIAL}_power_import"
    )
    assert entity_id is not None
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )

    assert hass.states.get(entity_id).state == "5.0"
    assert entry.runtime_data.last_update_success


FULL_TELEGRAM = HomeManagerTelegram(
    serial=SERIAL,
    timestamp=1,
    values={
        "power_import": 676.1,
        "power_export": 0.0,
        "energy_import": 1234.0,
        "energy_export": 567.0,
        "frequency": 49.935,
        **{
            f"{phase}_{key}": value
            for phase in ("L1", "L2", "L3")
            for key, value in (
                ("power_import", 200.0),
                ("power_export", 0.0),
                ("current", 0.9),
                ("voltage", 230.0),
            )
        },
    },
)


async def test_homemanager_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_listener: MagicMock,
) -> None:
    """Snapshot the Home Manager sensors after one full telegram."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    mock_listener.call_args.args[1](FULL_TELEGRAM)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_homemanager_updates_are_averaged(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_listener: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Telegrams are published every 5 s, averaged, with the latest counters."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE_TYPE: DEVICE_TYPE_HOMEMANAGER, CONF_SERIAL: str(SERIAL)},
        unique_id=str(SERIAL),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def _state(key: str) -> str:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{SERIAL}_{key}"
        )
        assert entity_id is not None
        return hass.states.get(entity_id).state

    push = mock_listener.call_args.args[1]

    def _push(timestamp: int, power: float, energy: float) -> None:
        push(
            HomeManagerTelegram(
                serial=SERIAL,
                timestamp=timestamp,
                values={"power_import": power, "energy_import": energy},
            )
        )

    # The first telegram is shown right away.
    _push(1, 1.0, 100.0)
    await hass.async_block_till_done()
    assert _state("power_import") == "1.0"

    for timestamp, power, energy in ((2, 2.0, 101.0), (3, 4.0, 102.0), (4, 6.0, 103.0)):
        _push(timestamp, power, energy)
    await hass.async_block_till_done()
    assert _state("power_import") == "1.0"

    freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state("power_import") == "4.0"
    assert _state("energy_import") == "103.0"
    assert _state("frequency") == "unknown"

    # After an outage, the next telegram is shown right away again.
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state("power_import") == "unavailable"
    _push(5, 8.0, 104.0)
    await hass.async_block_till_done()
    assert _state("power_import") == "8.0"
