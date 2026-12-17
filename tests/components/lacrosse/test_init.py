"""Tests for the LaCrosse integration setup."""

import asyncio
import logging
import threading
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from serial import SerialException

from homeassistant.components.lacrosse.const import DOMAIN, sensor_entity_key
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentryDataWithId,
)
from homeassistant.const import ATTR_ENTITY_ID, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.setup import async_setup_component

from .conftest import ENTRY_DATA


async def test_receivers_with_same_sensor_key(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_subentries: list[ConfigSubentryDataWithId],
) -> None:
    """Test identical sensor keys on different receivers remain independent."""
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "device": "/dev/ttyUSB1"},
        subentries_data=mock_subentries,
    )

    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        second_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(second_entry.entry_id)
        await hass.async_block_till_done()

        for entry in (config_entry, second_entry):
            for subentry in entry.subentries.values():
                entity_id = entity_registry.async_get_entity_id(
                    "sensor",
                    DOMAIN,
                    f"{entry.entry_id}_{sensor_entity_key(subentry.subentry_id, 'temperature')}",
                )
                assert entity_id is not None
                entity = entity_registry.async_get(entity_id)
                assert entity.config_entry_id == entry.entry_id
                assert entity.config_subentry_id == subentry.subentry_id
                assert hass.states.get(entity_id) is not None

        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert len(entity_registry.entities) == 12


async def test_readings_are_isolated_by_receiver_and_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_subentries: list[ConfigSubentryDataWithId],
) -> None:
    """Test readings only update matching sensors on the receiving device."""
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "device": "/dev/ttyUSB1"},
        subentries_data=mock_subentries,
    )
    receivers = [MagicMock(), MagicMock()]

    assert await async_setup_component(hass, "homeassistant", {})
    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        side_effect=receivers,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        second_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(second_entry.entry_id)
        await hass.async_block_till_done()

        first_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{config_entry.entry_id}_sensor_1_temperature"
        )
        second_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{second_entry.entry_id}_sensor_1_temperature"
        )
        other_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{config_entry.entry_id}_sensor_2_temperature"
        )
        assert first_id and second_id and other_id

        reading = MagicMock(
            sensorid=1,
            temperature=21.5,
            humidity=54,
            low_battery=False,
            new_battery=False,
        )
        receivers[0].register_all.call_args.args[0](reading, None)
        await hass.async_block_till_done()
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: [first_id, second_id, other_id]},
            blocking=True,
        )
        assert hass.states.get(first_id).state == "21.5"
        assert hass.states.get(second_id).state == "unknown"
        assert hass.states.get(other_id).state == "unknown"

        reading.temperature = 18.0
        receivers[1].register_all.call_args.args[0](reading, None)
        await hass.async_block_till_done()
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: [first_id, second_id]},
            blocking=True,
        )
        assert hass.states.get(first_id).state == "21.5"
        assert hass.states.get(second_id).state == "18.0"


async def test_setup_and_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setting up and unloading a config entry."""
    entry = config_entry
    receiver = MagicMock()

    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        return_value=receiver,
    ) as mock_lacrosse:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        mock_lacrosse.assert_called_once_with("/dev/ttyUSB0", 57600)
        receiver.open.assert_called_once()
        receiver.led_mode_state.assert_called_once_with(True)
        receiver.set_frequency.assert_called_once_with(868300)
        assert type(receiver.set_frequency.call_args.args[0]) is int
        receiver.set_datarate.assert_called_once_with(57600)
        receiver.set_toggle_interval.assert_called_once_with(5)
        receiver.set_toggle_mask.assert_called_once_with(255)
        receiver.start_scan.assert_called_once()
        receiver.register_all.assert_called_once()
        receiver.register_callback.assert_not_called()

        entity_id = entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_{sensor_entity_key('sensor_1', 'temperature')}",
        )
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.unique_id == (
            f"{entry.entry_id}_{sensor_entity_key('sensor_1', 'temperature')}"
        )

        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "sensor_1"), entry.entry_id
        )
        assert device is not None
        assert entity_entry.device_id == device.id
        assert device.config_subentry_id == entity_entry.config_subentry_id
        assert device.config_subentry_id in entry.subentries
        assert hass.states.get(entity_id) is not None

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert receiver.close.call_count == 1


async def test_sensor_entity_id_survives_sensor_id_change_and_reload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test subentry-based entity IDs survive a sensor ID change and reload."""
    entry = config_entry
    subentry = entry.subentries["sensor_1"]
    unique_id = (
        f"{entry.entry_id}_{sensor_entity_key(subentry.subentry_id, 'temperature')}"
    )

    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, subentry.subentry_id), entry.entry_id
        )
        assert device is not None
        assert device.model == "Sensor ID 1"
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id is not None
        assert (
            er.async_get_full_entity_name(hass, entity_registry.async_get(entity_id))
            == "Outdoor Temperature"
        )

        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {"id": 7},
        )
        assert result["reason"] == "reconfigure_successful"
        assert subentry.unique_id == "7"

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id).unique_id == unique_id
    updated_device = device_registry.async_get(device.id)
    assert updated_device.identifiers == {(DOMAIN, subentry.subentry_id)}
    assert updated_device.model == "Sensor ID 7"


@pytest.mark.parametrize(
    ("sensor_input", "expected_name"),
    [
        pytest.param({"id": 1}, "LaCrosse sensor 1", id="generated-name"),
        pytest.param({"id": 1, "name": "Outdoor"}, "Outdoor", id="custom-name"),
    ],
)
async def test_ui_sensor_reconfigure_preserves_names_and_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: DeviceRegistry,
    sensor_input: dict[str, int | str],
    expected_name: str,
) -> None:
    """Test ID changes preserve names and disabled settings after reload."""
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)
    entry.add_to_hass(hass)
    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "sensor"), context={"source": SOURCE_USER}
        )
        await hass.config_entries.subentries.async_configure(
            result["flow_id"], sensor_input
        )
        await hass.async_block_till_done()
        subentry = next(iter(entry.subentries.values()))
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, subentry.subentry_id), entry.entry_id
        )
        assert device is not None
        assert device.name == expected_name
        entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        assert len(entities) == 3
        entity_registry.async_update_entity(
            entities[0].entity_id,
            name="My measurement",
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        original = {
            entity.entity_id: (entity.unique_id, entity.name, entity.disabled_by)
            for entity in er.async_entries_for_config_entry(
                entity_registry, entry.entry_id
            )
        }
        original_data = dict(subentry.data)
        result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"id": 7}
        )
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()

    assert subentry.title == expected_name
    assert subentry.data == {**original_data, "id": 7}
    updated_device = device_registry.async_get(device.id)
    assert updated_device.name == expected_name
    assert updated_device.identifiers == {(DOMAIN, subentry.subentry_id)}
    assert {
        entity.entity_id: (entity.unique_id, entity.name, entity.disabled_by)
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    } == original


@pytest.mark.parametrize(
    ("subentry_id", "original_name", "other_subentry_id", "other_name"),
    [
        pytest.param(
            "sensor_1", "Outdoor", "sensor_2", "LaCrosse sensor 2", id="named"
        ),
        pytest.param(
            "sensor_2", "LaCrosse sensor 2", "sensor_1", "Outdoor", id="generated"
        ),
    ],
)
async def test_sensor_names_stay_in_sync(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: DeviceRegistry,
    subentry_id: str,
    original_name: str,
    other_subentry_id: str,
    other_name: str,
) -> None:
    """Test device and sensor subentry renames and resets stay in sync."""
    subentry = config_entry.subentries[subentry_id]
    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, subentry.subentry_id), config_entry.entry_id
        )
        assert device is not None
        assert device.name == subentry.title == original_name

        device_registry.async_update_device(device.id, name_by_user="Test")
        await hass.async_block_till_done()
        assert subentry.title == "Test"

        hass.config_entries.async_update_subentry(config_entry, subentry, title="Blub")
        await hass.async_block_till_done()
        assert device_registry.async_get(device.id).name_by_user == "Blub"

        device_registry.async_update_device(device.id, name_by_user=None)
        await hass.async_block_till_done()
        assert subentry.title == original_name
        assert device_registry.async_get(device.id).name_by_user is None

        hass.config_entries.async_update_subentry(config_entry, subentry, title="Other")
        await hass.async_block_till_done()
        assert device_registry.async_get(device.id).name_by_user == "Other"
        hass.config_entries.async_update_subentry(config_entry, subentry, title="")
        await hass.async_block_till_done()
        assert subentry.title == original_name
        assert device_registry.async_get(device.id).name_by_user is None
        assert config_entry.subentries[other_subentry_id].title == other_name


@pytest.mark.parametrize(
    "sensor_type",
    [
        pytest.param("temperature", id="temperature"),
        pytest.param("humidity", id="humidity"),
        pytest.param("battery", id="battery"),
    ],
)
async def test_yaml_import_keeps_legacy_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sensor_type: str,
) -> None:
    """Test YAML import keeps the legacy entity ID based on its sensor key."""
    with (
        patch(
            "homeassistant.components.lacrosse.config_flow.usb.get_serial_by_id",
            return_value="/dev/ttyUSB0",
        ),
        patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"),
    ):
        await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={
                **ENTRY_DATA,
                "sensors": {sensor_type: {"id": 1, "type": sensor_type}},
            },
        )
        await hass.async_block_till_done()

    assert entity_registry.async_get(f"sensor.{sensor_type}") is not None


async def test_ui_sensors_on_yaml_entry_use_subentry_entity_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test UI-added sensors are namespaced even on a YAML-imported entry."""
    with (
        patch(
            "homeassistant.components.lacrosse.config_flow.usb.get_serial_by_id",
            return_value="/dev/ttyUSB0",
        ),
        patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={
                **ENTRY_DATA,
                "sensors": {"battery": {"id": 1, "type": "battery"}},
            },
        )
        entry = result["result"]
        for sensor_id in (2, 3):
            result = await hass.config_entries.subentries.async_init(
                (entry.entry_id, "sensor"), context={"source": SOURCE_USER}
            )
            result = await hass.config_entries.subentries.async_configure(
                result["flow_id"],
                {
                    "id": sensor_id,
                    "name": "Outdoor",
                },
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    sensor_subentry_ids = {
        subentry.unique_id: subentry.subentry_id
        for subentry in entry.subentries.values()
    }
    expected_entity_ids = {
        (f"{entry.entry_id}_battery", "sensor.battery"),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['1']}_temperature",
            "sensor.battery_temperature",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['1']}_humidity",
            "sensor.battery_humidity",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['2']}_temperature",
            "sensor.outdoor_temperature",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['2']}_humidity",
            "sensor.outdoor_humidity",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['2']}_battery",
            "sensor.outdoor_battery",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['3']}_temperature",
            "sensor.outdoor_temperature_2",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['3']}_humidity",
            "sensor.outdoor_humidity_2",
        ),
        (
            f"{entry.entry_id}_{sensor_subentry_ids['3']}_battery",
            "sensor.outdoor_battery_2",
        ),
    }

    assert {
        (entity.unique_id, entity.entity_id) for entity in entities
    } == expected_entity_ids
    assert len(entities) == 9


async def test_remove_sensor_subentry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test deleting a running sensor subentry removes its device permanently."""
    entry = config_entry
    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "sensor_1"), entry.entry_id
        )
        assert device is not None
        subentry_id = "sensor_1"
        assert hass.config_entries.async_remove_subentry(entry, subentry_id)
        await hass.async_block_till_done()
        assert set(entry.subentries) == {"sensor_2"}
        assert device_registry.async_get(device.id) is None
        remaining_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "sensor_2"), entry.entry_id
        )
        assert remaining_device is not None
        temperature_entity_id = entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_{sensor_entity_key(subentry_id, 'temperature')}",
        )
        assert temperature_entity_id is None
        assert entry.state is ConfigEntryState.LOADED
        assert await hass.config_entries.async_reload(entry.entry_id)
        assert device_registry.async_get(device.id) is None
        assert hass.config_entries.async_remove_subentry(entry, "sensor_2")
        await hass.async_block_till_done()
        assert not entry.subentries
        assert device_registry.async_get(remaining_device.id) is None
        assert entry.state is ConfigEntryState.LOADED


async def test_add_sensor_to_running_hub(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test adding a sensor reloads a running hub and creates its device."""
    entry = config_entry
    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "sensor"), context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {"id": 3},
        )
        await hass.async_block_till_done()
        subentry = next(
            subentry
            for subentry in entry.subentries.values()
            if subentry.unique_id == "3"
        )
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, subentry.subentry_id), entry.entry_id
        )
        assert device is not None
        assert device.config_subentry_id == subentry.subentry_id
        entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        assert len(entities) == 9
        assert {
            entity.config_subentry_id
            for entity in entities
            if entity.device_id == device.id
        } == {subentry.subentry_id}
        temperature_entity_id = entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_{sensor_entity_key(subentry.subentry_id, 'temperature')}",
        )
        assert temperature_entity_id is not None
        assert hass.states.get(temperature_entity_id) is not None
        assert entry.state is ConfigEntryState.LOADED


async def test_close_receiver_on_home_assistant_stop(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the receiver closes when Home Assistant stops."""
    entry = config_entry
    receiver = MagicMock()

    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        return_value=receiver,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    receiver.close.assert_called_once()


@pytest.mark.parametrize(
    ("scan_error", "expected_debug"),
    [
        pytest.param(None, [], id="creation-succeeds"),
        pytest.param(
            SerialException("unavailable"),
            ["Unable to create LaCrosse receiver for cleanup"],
            id="creation-fails",
        ),
    ],
)
async def test_cancel_setup_during_receiver_creation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    scan_error: SerialException | None,
    expected_debug: list[str],
) -> None:
    """Test cancellation during receiver creation closes the receiver."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.lacrosse")
    receiver = MagicMock()
    receiver.start_scan.side_effect = scan_error
    open_started = threading.Event()
    finish_open = threading.Event()

    def open_receiver() -> None:
        open_started.set()
        assert finish_open.wait(5)

    receiver.open.side_effect = open_receiver
    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        return_value=receiver,
    ):
        setup = asyncio.create_task(
            hass.config_entries.async_setup(config_entry.entry_id)
        )
        try:
            assert await hass.async_add_executor_job(open_started.wait, 5)
            setup.cancel()
            await asyncio.sleep(0)
            receiver.close.assert_not_called()
        finally:
            finish_open.set()
        with pytest.raises(asyncio.CancelledError):
            await setup
        await hass.async_block_till_done()

    receiver.start_scan.assert_called_once()
    receiver.close.assert_called_once()
    assert not [
        record.getMessage()
        for record in caplog.records
        if record.name == "homeassistant.components.lacrosse"
        and record.levelno >= logging.WARNING
    ]
    assert [
        record.getMessage()
        for record in caplog.records
        if record.getMessage() == "Unable to create LaCrosse receiver for cleanup"
        and record.levelno == logging.DEBUG
    ] == expected_debug


async def test_cancel_setup_again_during_cleanup(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test repeated cancellation does not interrupt receiver cleanup."""
    receiver = MagicMock()
    open_started = threading.Event()
    finish_open = threading.Event()

    def open_receiver() -> None:
        open_started.set()
        assert finish_open.wait(5)

    receiver.open.side_effect = open_receiver
    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        return_value=receiver,
    ):
        setup = asyncio.create_task(
            hass.config_entries.async_setup(config_entry.entry_id)
        )
        try:
            assert await hass.async_add_executor_job(open_started.wait, 5)
            setup.cancel()
            await asyncio.sleep(0)
            setup.cancel()
            with pytest.raises(asyncio.CancelledError):
                await setup
            receiver.close.assert_not_called()
        finally:
            finish_open.set()
        await hass.async_block_till_done()

    receiver.start_scan.assert_called_once()
    receiver.close.assert_called_once()


async def test_setup_serial_error(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that an unavailable receiver retries setup."""
    entry = config_entry

    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse"
    ) as mock_lacrosse:
        mock_lacrosse.side_effect = SerialException("unavailable")
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_serial_error_during_scan(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that the receiver closes when starting the scan fails."""
    entry = config_entry
    receiver = MagicMock()
    receiver.start_scan.side_effect = SerialException("unavailable")

    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        return_value=receiver,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    receiver.close.assert_called_once()
