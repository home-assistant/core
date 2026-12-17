"""Tests for the BLUETTI Modbus expansion packs."""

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
PACK_1_SOC_ENTITY = "sensor.expansion_pack_1_soc"
PACK_2_SOC_ENTITY = "sensor.expansion_pack_2_soc"
PACK_3_SOC_ENTITY = "sensor.expansion_pack_3_soc"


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
async def test_silent_pack_is_unavailable(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A pack that answers only its serial number is unavailable, not 0 %."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(PACK_1_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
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
    """Each pack's entities and name follow its serial number, not its slot."""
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

    # A reload builds the pack entities again, from the slots they are in now.
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for entity_id, soc, name in (
        (PACK_2_SOC_ENTITY, "85", "Expansion pack 2"),
        (PACK_3_SOC_ENTITY, "79", "Expansion pack 3"),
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


@pytest.mark.usefixtures("three_packs")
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
    # The first power station keeps the packs at units 41 and 42.
    mock_modbus_connection.for_unit(AGGREGATE_SLAVE_ID).holding[PACK_COUNT_ADDRESS] = 3
    await _tick(hass, freezer)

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

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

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


@pytest.mark.usefixtures("three_packs")
async def test_remove_a_pack_that_is_gone(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack no longer attached can be removed, an attached one cannot."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    gone = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, "9999")}
    )
    attached = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4201"), mock_config_entry.entry_id
    )
    assert attached is not None
    main = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), mock_config_entry.entry_id
    )
    assert main is not None
    built_in = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{SERIAL}_battery"), mock_config_entry.entry_id
    )
    assert built_in is not None

    client = await hass_ws_client(hass)
    for device, removable in (
        (gone, True),
        (attached, False),
        (main, False),
        (built_in, False),
    ):
        response = await client.remove_device(device.id)
        assert response["success"] is removable


@pytest.mark.usefixtures("three_packs")
async def test_remove_a_pack_while_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Without the entry loaded, which packs are attached is unknown."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    pack = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4201"), mock_config_entry.entry_id
    )
    assert pack is not None
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    client = await hass_ws_client(hass)
    response = await client.remove_device(pack.id)

    assert response["success"] is False
    # Rejected by the integration, not an error raised while checking.
    assert response["error"]["code"] == "home_assistant_error"


@pytest.mark.parametrize(
    "unit_id",
    [
        pytest.param(1, id="power_station"),
        pytest.param(AGGREGATE_SLAVE_ID, id="pack_summary"),
    ],
)
@pytest.mark.usefixtures("three_packs")
async def test_remove_a_pack_after_a_failed_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    unit_id: int,
) -> None:
    """After a failed poll, which packs are attached is unknown."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    gone = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, "9999")}
    )
    mock_modbus_connection.for_unit(unit_id).fail_requests(
        ModbusTimeoutError("timed out")
    )
    await _tick(hass, freezer)

    client = await hass_ws_client(hass)
    response = await client.remove_device(gone.id)

    assert response["success"] is False
    assert response["error"]["code"] == "home_assistant_error"


@pytest.mark.usefixtures("three_packs")
async def test_deleted_pack_comes_back_when_reconnected(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack deleted while away gets its device back once it answers again."""
    assert await async_setup_component(hass, "config", {})
    await setup_integration(hass, mock_config_entry)
    pack = mock_modbus_connection.for_unit(43)
    pack.fail_requests(ModbusTimeoutError("timed out"))
    await _tick(hass, freezer)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4301"), mock_config_entry.entry_id
    )
    assert device is not None

    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert response["success"]
    assert hass.states.get(PACK_3_SOC_ENTITY) is None

    pack.fail_requests(None)
    await _tick(hass, freezer)

    state = hass.states.get(PACK_3_SOC_ENTITY)
    assert state is not None
    assert state.state == "79"


@pytest.mark.usefixtures("three_packs")
async def test_silent_pack_gets_its_model_once_it_reports(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    mock_modbus_connection: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A pack first seen with its serial number only gets its model and firmware."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4101"), mock_config_entry.entry_id
    )
    assert device is not None
    assert (device.model, device.sw_version) == (None, None)

    # The pack at unit 41 starts reporting: the full block, its own serial kept.
    registers = await async_load_json_object_fixture(
        hass, "balco260_expansion_packs_registers.json", DOMAIN
    )
    serial = {
        address: registers["41"]["holding"][address]
        for address in ("51206", "51207", "51208", "51209")
    }
    mock_modbus_connection.for_unit(41).load_raw(
        {"holding": registers["42"]["holding"] | serial}
    )
    await _tick(hass, freezer)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "4101"), mock_config_entry.entry_id
    )
    assert device is not None
    assert (device.model, device.sw_version) == ("BC260", "20113.01.06")
    state = hass.states.get(PACK_1_SOC_ENTITY)
    assert state is not None
    assert state.state == "85"


@pytest.mark.usefixtures("three_packs")
async def test_pack_values_in_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Each pack read in the last poll is in the diagnostics, without its serial."""
    await setup_integration(hass, mock_config_entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)

    assert sorted(diag["packs"]) == ["41", "42", "43"]
    for values in diag["packs"].values():
        assert values["b_serial"] == "**REDACTED**"
    assert diag["packs"]["42"]["b_soc"] == 85
