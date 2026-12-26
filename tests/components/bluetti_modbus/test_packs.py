"""Tests for the BLUETTI Modbus expansion packs."""

from typing import Any
from unittest.mock import patch

from bluetti_modbus_lib import AGGREGATE_SLAVE_ID
from freezegun.api import FrozenDateTimeFactory
from modbus_connection import (
    ModbusConnectionError,
    ModbusProtocolError,
    ModbusTimeoutError,
    ServerDeviceBusyError,
)
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    load_json_object_fixture,
)
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bluetti_modbus.const import DOMAIN, SCAN_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import SERIAL, SERIAL_ADDRESS, UNIT_ID, bluetti_data, seed_unit

# The three-pack Balco 260 of bluetti-community/bluetti-modbus#55: the built-in
# pack and three BC260 packs, the one at unit 41 not reporting.
PACK_COUNT_ADDRESS = 51001
FIRMWARE_ADDRESS = 51211
PACK_SERIAL_ADDRESSES = ("51206", "51207", "51208", "51209")
BUILT_IN_SOC_ENTITY = "sensor.balco_260_built_in_battery_soc"
PACK_1_SOC_ENTITY = "sensor.expansion_pack_1_soc"
PACK_2_SOC_ENTITY = "sensor.expansion_pack_2_soc"
PACK_3_SOC_ENTITY = "sensor.expansion_pack_3_soc"
# Every register of a pack but its serial number.
SILENT_PACK = dict.fromkeys((*range(51200, 51206), *range(51210, 51248)), 0)


@pytest.fixture
def three_packs(
    mock_modbus_connection: MockModbusConnection, mock_modbus_unit: MockModbusUnit
) -> None:
    """Attach the three expansion packs, and count them in the pack summary.

    Depends on the seeded unit so the pack count is set after the summary.
    """
    for unit_id, registers in load_json_object_fixture(
        "balco260_expansion_packs_registers.json", DOMAIN
    ).items():
        mock_modbus_connection.for_unit(int(unit_id)).load_raw(registers)
    mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID).holding[PACK_COUNT_ADDRESS] = 4


def _with_serial_of_pack_1(
    registers: dict[str, Any], pack: dict[str, Any]
) -> dict[str, Any]:
    return {
        "holding": pack["holding"]
        | {
            address: registers["41"]["holding"][address]
            for address in PACK_SERIAL_ADDRESSES
        }
    }


@pytest.fixture
def three_reporting_packs(
    three_packs: None, mock_modbus_connection: MockModbusConnection
) -> None:
    """Make the silent pack at unit 41 report too, with its own serial number."""
    registers = load_json_object_fixture(
        "balco260_expansion_packs_registers.json", DOMAIN
    )
    mock_modbus_connection.for_unit(41).load_raw(
        _with_serial_of_pack_1(registers, registers["42"])
    )


def _device_identifiers(
    device_registry: dr.DeviceRegistry, entry: MockConfigEntry
) -> set[str]:
    return {
        identifier
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        for _, identifier in device.identifiers
    }


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("three_packs", "entity_registry_enabled_by_default")
async def test_expansion_packs(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Each expansion pack is a device of its own, under the power station."""
    await setup_integration(hass, mock_config_entry)

    main = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), mock_config_entry.entry_id
    )
    assert main is not None
    packs = [
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, mock_config_entry.entry_id
        )
        if device.via_device_id == main.id
    ]
    assert sorted(packs, key=lambda device: device.name or "") == snapshot(
        name="devices"
    )
    for device in packs:
        for entity in er.async_entries_for_device(entity_registry, device.id):
            assert hass.states.get(entity.entity_id) == snapshot(name=entity.entity_id)


@pytest.mark.usefixtures("three_packs")
async def test_silent_pack_is_not_added(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A slot that answers only a serial number may be empty."""
    await setup_integration(hass, mock_config_entry)

    assert "4101" not in _device_identifiers(device_registry, mock_config_entry)
    assert hass.states.get(PACK_1_SOC_ENTITY) is None
    state = hass.states.get(PACK_2_SOC_ENTITY)
    assert state is not None
    assert state.state == "85"


@pytest.mark.usefixtures("three_packs")
async def test_pack_that_stops_answering(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A pack that stops answering goes unavailable alone, then comes back."""
    await setup_integration(hass, mock_config_entry)

    pack = mock_modbus_connection.for_unit(43)
    pack.fail_requests(ModbusTimeoutError("timed out"))
    await _tick(hass, freezer)
    await _tick(hass, freezer)

    # Logged once, however many polls the pack misses.
    assert caplog.text.count("Battery pack at unit 43 is unavailable") == 1

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    state = hass.states.get(PACK_2_SOC_ENTITY)
    assert state is not None
    assert state.state == "85"

    pack.fail_requests(None)
    await _tick(hass, freezer)
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"
    assert caplog.text.count("Battery pack at unit 43 is back online") == 1


@pytest.mark.usefixtures("three_packs")
async def test_pack_that_goes_silent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A pack that only answers its serial number is unavailable, logged once."""
    await setup_integration(hass, mock_config_entry)
    registers = await async_load_json_object_fixture(
        hass, "balco260_expansion_packs_registers.json", DOMAIN
    )

    pack = mock_modbus_connection.for_unit(43)
    pack.holding.update(SILENT_PACK)
    await _tick(hass, freezer)
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("Battery pack at unit 43 is unavailable") == 1
    assert "Battery pack at unit 43 is back online" not in caplog.text

    pack.load_raw(registers["43"])
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"
    assert caplog.text.count("Battery pack at unit 43 is back online") == 1


@pytest.mark.usefixtures("three_packs")
async def test_packs_without_the_pack_summary(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The packs are unavailable until the summary counts them again."""
    await setup_integration(hass, mock_config_entry)

    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.fail_requests(ModbusTimeoutError("timed out"))
    await _tick(hass, freezer)

    state = hass.states.get(PACK_2_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    summary.fail_requests(None)
    await _tick(hass, freezer)

    state = hass.states.get(PACK_2_SOC_ENTITY)
    assert state is not None
    assert state.state == "85"


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        pytest.param(ModbusTimeoutError("timed out"), 1, id="timeout"),
        pytest.param(ModbusProtocolError("truncated"), 2, id="protocol"),
        pytest.param(ModbusConnectionError("lost"), 2, id="connection"),
        pytest.param(ServerDeviceBusyError(6), 2, id="busy"),
    ],
)
@pytest.mark.usefixtures("three_packs")
async def test_failing_pack_is_retried_once_without_disconnecting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    attempts: int,
) -> None:
    """A failing pack is read again once, unless it timed out, on the same link."""
    await setup_integration(hass, mock_config_entry)
    pack = mock_modbus_connection.for_unit(43)
    pack.fail_requests(error)
    pack.read_events.clear()

    await _tick(hass, freezer)

    assert len(pack.read_events) == attempts
    assert pack.connected
    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("three_packs")
async def test_pack_that_answers_later_is_added(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack that did not answer at setup gets its entities once it does."""
    pack = mock_modbus_connection.for_unit(43)
    pack.fail_requests(ModbusTimeoutError("timed out"))
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PACK_3_SOC_ENTITY) is None

    pack.fail_requests(None)
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"


@pytest.mark.usefixtures("three_packs")
async def test_packs_that_swap_slots_keep_their_readings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Each pack's entities follow its serial number, not its slot."""
    await setup_integration(hass, mock_config_entry)

    registers = await async_load_json_object_fixture(
        hass, "balco260_expansion_packs_registers.json", DOMAIN
    )
    mock_modbus_connection.for_unit(42).load_raw(registers["43"])
    mock_modbus_connection.for_unit(43).load_raw(registers["42"])
    await _tick(hass, freezer)

    state = hass.states.get(PACK_2_SOC_ENTITY)
    assert state is not None
    assert state.state == "85"
    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"

    # A reload names the packs after the slots they are in now.
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for entity_id, soc, name in (
        (PACK_2_SOC_ENTITY, "85", "Expansion pack 3"),
        (PACK_3_SOC_ENTITY, "79", "Expansion pack 2"),
    ):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == soc
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.device_id is not None
        device = device_registry.async_get(entity.device_id)
        assert device is not None
        assert device.name == name


@pytest.mark.usefixtures("three_reporting_packs")
async def test_pack_moved_to_another_power_station(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack moved between two loaded entries gets its entities on the new one."""
    await setup_integration(hass, mock_config_entry)

    other_connection = MockModbusConnection()
    other_unit = other_connection.for_unit(UNIT_ID)
    seed_unit(other_unit)
    other_unit.holding[SERIAL_ADDRESS] = 5678
    other_connection.for_unit(AGGREGATE_SLAVE_ID).holding[PACK_COUNT_ADDRESS] = 2
    registers = await async_load_json_object_fixture(
        hass, "balco260_expansion_packs_registers.json", DOMAIN
    )
    other_connection.for_unit(41).load_raw(registers["43"])
    other_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="5678", title="Second Balco 260", data=bluetti_data()
    )
    with patch(
        "homeassistant.components.bluetti_modbus.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: other_connection.for_unit(
            unit_id
        ),
    ):
        await setup_integration(hass, other_entry)

    moved_soc_entity = f"{PACK_1_SOC_ENTITY}_2"
    state = hass.states.get(moved_soc_entity)
    assert state is not None
    assert state.state == "79"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4301"), other_entry.entry_id
    )
    assert device is not None
    entity = entity_registry.async_get(moved_soc_entity)
    assert entity is not None
    assert entity.device_id == device.id
    assert entity.unique_id == "5678_4301_b_soc"

    # The first power station keeps the packs at units 41 and 42.
    mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID).holding[PACK_COUNT_ADDRESS] = 3
    await _tick(hass, freezer)

    assert hass.states.get(PACK_3_SOC_ENTITY) is None
    state = hass.states.get(moved_soc_entity)
    assert state is not None
    assert state.state == "79"


@pytest.mark.parametrize("count", [1, 0])
async def test_no_expansion_pack_is_not_read(
    hass: HomeAssistant,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    count: int,
) -> None:
    """With no expansion pack counted, no expansion slot is read."""
    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.holding[PACK_COUNT_ADDRESS] = count
    await setup_integration(hass, mock_config_entry)

    for unit_id in range(41, 46):
        assert not mock_modbus_connection.for_unit(unit_id).read_events


@pytest.mark.usefixtures("three_reporting_packs")
async def test_slots_after_the_counted_packs_are_not_read(
    hass: HomeAssistant,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """No more slots are read once every counted pack reports."""
    await setup_integration(hass, mock_config_entry)

    assert mock_modbus_connection.for_unit(43).read_events
    assert not mock_modbus_connection.for_unit(44).read_events


@pytest.mark.usefixtures("three_reporting_packs")
async def test_detached_pack_is_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack that is no longer attached is removed, and added back on return."""
    await setup_integration(hass, mock_config_entry)
    attached = _device_identifiers(device_registry, mock_config_entry)
    assert {SERIAL, "4101", "4201", "4301"} <= attached

    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.holding[PACK_COUNT_ADDRESS] = 3
    await _tick(hass, freezer)

    assert _device_identifiers(device_registry, mock_config_entry) == (
        attached - {"4301"}
    )
    assert hass.states.get(PACK_3_SOC_ENTITY) is None
    state = hass.states.get(PACK_2_SOC_ENTITY)
    assert state is not None
    assert state.state == "85"
    assert hass.states.get(BUILT_IN_SOC_ENTITY) is not None

    summary.holding[PACK_COUNT_ADDRESS] = 4
    await _tick(hass, freezer)

    assert _device_identifiers(device_registry, mock_config_entry) == attached
    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"


@pytest.mark.usefixtures("three_reporting_packs")
async def test_pack_detached_while_not_loaded_is_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack detached while the entry was not loaded is removed at setup."""
    await setup_integration(hass, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.holding[PACK_COUNT_ADDRESS] = 1
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not {"4101", "4201", "4301"} & _device_identifiers(
        device_registry, mock_config_entry
    )


@pytest.mark.usefixtures("three_reporting_packs")
async def test_replaced_pack_is_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack swapped for another one is removed, though the count is the same."""
    await setup_integration(hass, mock_config_entry)
    attached = _device_identifiers(device_registry, mock_config_entry)

    mock_modbus_connection.for_unit(43).holding[int(PACK_SERIAL_ADDRESSES[0])] = 4401
    await _tick(hass, freezer)

    assert _device_identifiers(device_registry, mock_config_entry) == (
        attached - {"4301"} | {"4401"}
    )


@pytest.mark.parametrize(
    "pack_registers",
    [
        pytest.param({51206: 0}, id="no_serial"),
        pytest.param(SILENT_PACK, id="silent"),
    ],
)
@pytest.mark.usefixtures("three_reporting_packs")
async def test_pack_after_an_empty_slot_is_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    pack_registers: dict[int, int],
) -> None:
    """A pack stays available when a lower slot empties, whose pack is removed."""
    await setup_integration(hass, mock_config_entry)
    attached = _device_identifiers(device_registry, mock_config_entry)

    mock_modbus_connection.for_unit(41).holding.update(pack_registers)
    mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID).holding[PACK_COUNT_ADDRESS] = 3
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"
    assert _device_identifiers(device_registry, mock_config_entry) == (
        attached - {"4101"}
    )


@pytest.mark.parametrize(
    ("count", "failing_unit_id"),
    [
        pytest.param(4, UNIT_ID, id="power_station_fails"),
        pytest.param(4, AGGREGATE_SLAVE_ID, id="summary_fails"),
        pytest.param(4, 43, id="counted_pack_fails"),
        pytest.param(0, 43, id="no_pack_counted"),
    ],
)
@pytest.mark.usefixtures("three_reporting_packs")
async def test_pack_is_kept_while_the_attached_packs_are_unknown(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    count: int,
    failing_unit_id: int,
) -> None:
    """A pack is only removed once every counted pack reports."""
    await setup_integration(hass, mock_config_entry)
    attached = _device_identifiers(device_registry, mock_config_entry)

    mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID).holding[PACK_COUNT_ADDRESS] = (
        count
    )
    mock_modbus_connection.for_unit(failing_unit_id).fail_requests(
        ModbusTimeoutError("timed out")
    )
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert _device_identifiers(device_registry, mock_config_entry) == attached


@pytest.mark.usefixtures("three_reporting_packs")
async def test_remove_a_detached_pack_by_hand(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A detached pack can be removed while another one is silent."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    registers = await async_load_json_object_fixture(
        hass, "balco260_expansion_packs_registers.json", DOMAIN
    )
    # The pack at unit 41 is silent, the slot at unit 43 only kept the serial number.
    mock_modbus_connection.for_unit(41).load_raw(registers["41"])
    detached = mock_modbus_connection.for_unit(43)
    detached.holding.update(SILENT_PACK)
    summary = mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID)
    summary.holding[PACK_COUNT_ADDRESS] = 3
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    built_in = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{SERIAL}_battery"), mock_config_entry.entry_id
    )
    assert built_in is not None
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )

    client = await hass_ws_client(hass)
    responses = {
        next(iter(device.identifiers))[1]: await client.remove_device(device.id)
        for device in (*devices, built_in)
    }

    # Which of the two is the counted one is unknown.
    assert responses.pop("4101")["success"]
    assert responses.pop("4301")["success"]
    assert responses.keys() == {SERIAL, f"{SERIAL}_battery", "4201"}
    # Rejected by the integration, not an error raised while checking.
    assert {response["error"]["code"] for response in responses.values()} == {
        "home_assistant_error"
    }

    await _tick(hass, freezer)

    assert not {"4101", "4301"} & _device_identifiers(
        device_registry, mock_config_entry
    )

    detached.load_raw(registers["43"])
    summary.holding[PACK_COUNT_ADDRESS] = 4
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"


@pytest.mark.parametrize(
    "failing_unit_id",
    [
        pytest.param(UNIT_ID, id="power_station_fails"),
        pytest.param(AGGREGATE_SLAVE_ID, id="summary_fails"),
    ],
)
@pytest.mark.usefixtures("three_packs")
async def test_no_pack_is_removed_by_hand_after_a_failed_poll(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    failing_unit_id: int,
) -> None:
    """After a failed poll, which packs are attached is unknown."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    mock_modbus_connection.for_unit(43).holding.update(SILENT_PACK)
    await _tick(hass, freezer)
    pack = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4301"), mock_config_entry.entry_id
    )
    assert pack is not None
    mock_modbus_connection.for_unit(failing_unit_id).fail_requests(
        ModbusTimeoutError("timed out")
    )
    await _tick(hass, freezer)

    client = await hass_ws_client(hass)
    response = await client.remove_device(pack.id)

    assert response["success"] is False
    assert response["error"]["code"] == "home_assistant_error"


@pytest.mark.usefixtures("three_packs")
async def test_no_pack_is_removed_by_hand_while_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Without the entry loaded, which packs are attached is unknown."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    pack = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4301"), mock_config_entry.entry_id
    )
    assert pack is not None
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    client = await hass_ws_client(hass)
    response = await client.remove_device(pack.id)

    assert response["success"] is False
    # Rejected by the integration, not an error raised while checking.
    assert response["error"]["code"] == "home_assistant_error"


@pytest.mark.usefixtures("three_reporting_packs")
async def test_pack_firmware_version(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The firmware version follows an update, and is kept for a silent pack."""
    await setup_integration(hass, mock_config_entry)
    registers = await async_load_json_object_fixture(
        hass, "balco260_expansion_packs_registers.json", DOMAIN
    )
    pack = mock_modbus_connection.for_unit(41)

    def firmware() -> str | None:
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "4101"), mock_config_entry.entry_id
        )
        assert device is not None
        return device.sw_version

    assert firmware() == "20113.01.06"

    pack.holding[FIRMWARE_ADDRESS] += 1
    await _tick(hass, freezer)
    assert firmware() == "20113.01.07"

    pack.load_raw(registers["41"])
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert firmware() == "20113.01.07"


@pytest.mark.usefixtures("three_packs")
async def test_pack_values_in_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Each pack reporting in the last poll is in the diagnostics, serial redacted."""
    await setup_integration(hass, mock_config_entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert sorted(diag["packs"]) == ["42", "43"]
    for values in diag["packs"].values():
        assert values["b_serial"] == "**REDACTED**"
    assert diag["packs"]["42"]["b_soc"] == 85
