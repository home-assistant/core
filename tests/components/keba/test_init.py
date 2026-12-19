"""Tests for setting up the KEBA charging station integration."""

import errno
import logging
import socket
from typing import Any
from unittest.mock import ANY, MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from keba_kecontact.keba_protocol import KebaProtocol
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.keba.const import DOMAIN, KebaService
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN, NotifyService
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    UnitOfEnergy,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    discovery,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component

from .conftest import (
    HOST,
    SERIAL,
    async_advance,
    async_polls_within,
    async_seconds_until_poll,
    async_settle,
)

# Platform, unique ID suffix, object ID suffix and name of the ten entities.
ENTITIES = [
    (Platform.BINARY_SENSOR, "device_state", "status", "Status"),
    (Platform.BINARY_SENSOR, "plug_state", "plug", "Plug"),
    (Platform.BINARY_SENSOR, "charging_state", "charging_state", "Charging State"),
    (Platform.BINARY_SENSOR, "failsafe_mode_state", "failsafe_mode", "Failsafe Mode"),
    (Platform.LOCK, "authentication", "authentication", "Authentication"),
    (Platform.SENSOR, "max_current", "max_current", "Max Current"),
    (Platform.SENSOR, "energy_target", "energy_target", "Energy Target"),
    (Platform.SENSOR, "charging_power", "charging_power", "Charging Power"),
    (Platform.SENSOR, "session_energy", "session_energy", "Session Energy"),
    (Platform.SENSOR, "total_energy", "total_energy", "Total Energy"),
]

YAML_OPTIONS = {
    "rfid": "1234ABCD",
    "failsafe": True,
    "failsafe_timeout": 60,
    "failsafe_fallback": 10,
    "failsafe_persist": 1,
}


def _legacy_entities(entity_registry: er.EntityRegistry) -> dict[str, str]:
    """Register the entities as a YAML install has them; return their entity IDs."""
    return {
        suffix: entity_registry.async_get_or_create(
            platform,
            DOMAIN,
            f"keba_wallbox_{SERIAL}_{suffix}",
            suggested_object_id=f"keba_p30_{object_id}",
            original_name=f"KEBA P30 {name}",
        ).entity_id
        for platform, suffix, object_id, name in ENTITIES
    }


async def _async_setup_yaml(hass: HomeAssistant, config: dict[str, Any]) -> None:
    """Set up the integration from YAML, and wait for the import."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
    await async_settle(hass)


async def test_setup(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup connects, requests the station's data, then starts polling."""
    assert mock_config_entry.state is ConfigEntryState.LOADED
    setup_keba.setup.assert_awaited_once_with(ANY, None)
    # The initial request during setup, then the first poll.
    assert setup_keba.request_data.await_count == 2
    assert hass.services.has_service(DOMAIN, KebaService.REQUEST_DATA)
    assert hass.services.has_service(NOTIFY_DOMAIN, NotifyService.NOTIFY)
    assert hass.states.get("sensor.keba_p30_charging_power") is not None
    assert len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    ) == len(ENTITIES)


async def test_setup_disables_failsafe_by_default(
    hass: HomeAssistant, setup_keba: MagicMock
) -> None:
    """Test setup switches failsafe off when it is not configured."""
    setup_keba.set_failsafe.assert_awaited_once_with(0, 0, 0)


@pytest.mark.parametrize("keba_options", [YAML_OPTIONS])
async def test_setup_applies_configured_failsafe(
    hass: HomeAssistant, setup_keba: MagicMock
) -> None:
    """Test setup applies the configured failsafe values."""
    setup_keba.set_failsafe.assert_awaited_once_with(60, 10, 1)


@pytest.mark.parametrize("keba_options", [{"failsafe": True, "failsafe_timeout": 5}])
async def test_setup_failsafe_rejected(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failsafe the library rejects is logged, and setup still succeeds."""
    mock_keba.set_failsafe.side_effect = ValueError("timeout out of range")
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)

    mock_keba.set_failsafe.assert_awaited_once_with(5, 6, 0)
    assert "Could not set failsafe mode timeout out of range" in caplog.text
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.keba_p30_charging_power") is not None


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("no reply"),
        OSError(errno.EADDRINUSE, "Address in use"),
        socket.gaierror(socket.EAI_NONAME, "Name does not resolve"),
    ],
)
async def test_setup_unreachable_station_is_retried(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Test an unreachable station is retried, with the UDP port free in between."""
    mock_keba.setup_error = error
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "cannot_connect"
    assert mock_config_entry.error_reason_translation_placeholders == {"host": HOST}
    mock_keba.set_failsafe.assert_not_awaited()
    mock_keba.request_data.assert_not_awaited()
    # The library binds the port before it fails; a retry could not bind it again.
    mock_keba.transports[0].close.assert_called_once_with()
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)
    assert exc_info.value.translation_key == "not_loaded"

    mock_keba.setup_error = None
    await async_advance(hass, freezer, 15)
    # The retry runs as a background task.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_keba.open_transports_at_setup == [0, 0]
    assert hass.states.get("sensor.keba_p30_charging_power") is not None
    assert await async_seconds_until_poll(hass, freezer, mock_keba) == 5


async def test_setup_without_serial(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    keba_data: dict[str, Any],
) -> None:
    """Test a station that reports a product but no serial number."""
    del keba_data["Serial"]
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "cannot_connect"
    assert mock_config_entry.error_reason_translation_placeholders == {"host": HOST}
    mock_keba.set_failsafe.assert_not_awaited()
    assert mock_keba.request_data.await_count == 1
    mock_keba.transports[0].close.assert_called_once_with()


async def test_setup_ignores_reports_of_an_earlier_connection(
    hass: HomeAssistant, mock_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test the library's shared report store is empty when the station is set up."""
    KebaProtocol.data.update({"Product": "KEBA P30", "Serial": "87654321"})
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)

    assert mock_keba.stale_data_at_setup == [{}]


async def test_unload(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading stops polling and frees the UDP port; the actions say why."""
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await async_settle(hass)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    setup_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0
    assert hass.states.get("sensor.keba_p30_charging_power").state == STATE_UNAVAILABLE

    # The actions and the display stay registered, and say why they cannot run.
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)
    assert exc_info.value.translation_key == "not_loaded"
    setup_keba.enable.assert_not_awaited()
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            NOTIFY_DOMAIN, NotifyService.NOTIFY, {"message": "Hello"}, blocking=True
        )
    assert exc_info.value.translation_key == "not_loaded"
    setup_keba.set_text.assert_not_awaited()


async def test_remove_entry(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the entry frees the UDP port, and removes the entities."""
    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await async_settle(hass)

    setup_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0
    assert not [
        registry_entry
        for registry_entry in entity_registry.entities.values()
        if registry_entry.platform == DOMAIN
    ]


async def test_reload(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    keba_data: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a reload leaves one connection, one polling loop and a working display."""
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await async_settle(hass)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert setup_keba.open_transports_at_setup == [0, 0]
    first_transport, second_transport = setup_keba.transports
    first_transport.close.assert_called_once_with()
    second_transport.close.assert_not_called()

    # One loop polls every 5 seconds; a loop left over from before would add to it.
    assert await async_polls_within(hass, freezer, setup_keba, 20) == 4

    keba_data["P"] = 3.6
    await async_advance(hass, freezer, 5)
    assert hass.states.get("sensor.keba_p30_charging_power").state == "3.6"

    await hass.services.async_call(
        NOTIFY_DOMAIN, NotifyService.NOTIFY, {"message": "Hello"}, blocking=True
    )
    setup_keba.set_text.assert_awaited_once_with("Hello", 2.0, 10.0)
    await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)
    assert setup_keba.enable.await_args_list == [call(True)]


async def test_reload_loads_the_notifier_once(
    hass: HomeAssistant, mock_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test the legacy notify platform is not loaded again at each setup."""
    mock_config_entry.add_to_hass(hass)

    with patch.object(
        discovery, "async_load_platform", wraps=discovery.async_load_platform
    ) as load_platform:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await async_settle(hass)
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await async_settle(hass)

    load_platform.assert_called_once()
    await hass.services.async_call(
        NOTIFY_DOMAIN, NotifyService.NOTIFY, {"message": "Hello"}, blocking=True
    )
    mock_keba.set_text.assert_awaited_once_with("Hello", 2.0, 10.0)


async def test_home_assistant_stop(
    hass: HomeAssistant, setup_keba: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test stopping Home Assistant stops polling and frees the UDP port."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await async_settle(hass)

    setup_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0


async def test_home_assistant_stop_during_a_command(
    hass: HomeAssistant, setup_keba: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a command that is running while Home Assistant stops restarts no polling."""

    async def stop(*args: Any) -> None:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    setup_keba.enable.side_effect = stop

    await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)
    await async_settle(hass)

    setup_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0


async def test_polls_every_refresh_interval(
    hass: HomeAssistant, setup_keba: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the polling loop requests the station's data every 5 seconds."""
    assert await async_seconds_until_poll(hass, freezer, setup_keba) == 5
    assert await async_seconds_until_poll(hass, freezer, setup_keba) == 5


async def test_command_switches_to_fast_polling(
    hass: HomeAssistant, setup_keba: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test a command polls at once, then four times 2 seconds apart, then every 5."""
    polls_before = setup_keba.request_data.await_count

    await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)
    await async_settle(hass)

    assert setup_keba.enable.await_args_list == [call(True)]
    assert setup_keba.request_data.await_count == polls_before + 1
    assert [
        await async_seconds_until_poll(hass, freezer, setup_keba) for _ in range(5)
    ] == [2, 2, 2, 2, 5]


async def test_removed_entity_stops_listening(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an entity that is removed no longer listens for the station's data."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.keba")
    await async_seconds_until_poll(hass, freezer, setup_keba)
    assert "Notifying 10 listeners" in caplog.text

    entity_registry.async_remove("sensor.keba_p30_charging_power")
    await hass.async_block_till_done()
    caplog.clear()
    await async_seconds_until_poll(hass, freezer, setup_keba)

    assert "Notifying 9 listeners" in caplog.text
    assert hass.states.get("sensor.keba_p30_charging_power") is None


@pytest.mark.parametrize("host", [HOST, "p30.home.arpa"])
async def test_yaml_import(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    host: str,
) -> None:
    """Test YAML is imported with its host and options, and flagged as deprecated."""
    await _async_setup_yaml(
        hass, {CONF_HOST: host, **YAML_OPTIONS, "refresh_interval": 30}
    )

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert entries[0].title == "KEBA P30"
    assert entries[0].unique_id == SERIAL
    assert entries[0].data == {CONF_HOST: host}
    # The refresh interval is no longer a setting.
    assert entries[0].options == YAML_OPTIONS
    # The import's connection was closed before the entry opened its own.
    assert mock_keba.open_transports_at_setup == [0, 0]
    mock_keba.set_failsafe.assert_awaited_once_with(60, 10, 1)
    assert await async_seconds_until_poll(hass, freezer, mock_keba) == 5
    await hass.services.async_call(DOMAIN, KebaService.AUTHORIZE, blocking=True)
    mock_keba.start.assert_awaited_once_with("1234ABCD")
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None
    assert issue.is_fixable is False
    assert len(issue_registry.issues) == 1


async def test_yaml_import_defaults(hass: HomeAssistant, mock_keba: MagicMock) -> None:
    """Test a YAML configuration with only a host imports the defaults."""
    await _async_setup_yaml(hass, {CONF_HOST: HOST})

    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options == {
        "rfid": "00845500",
        "failsafe": False,
        "failsafe_timeout": 30,
        "failsafe_fallback": 6,
        "failsafe_persist": 0,
    }
    mock_keba.set_failsafe.assert_awaited_once_with(0, 0, 0)


async def test_yaml_import_keeps_the_entities(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test a YAML install's entities keep their IDs and the user's settings."""
    legacy = _legacy_entities(entity_registry)
    area = area_registry.async_create("Garage")
    label = label_registry.async_create("EV")
    renamed = "sensor.wallbox_energy_total"
    entity_registry.async_update_entity(legacy["total_energy"], new_entity_id=renamed)
    legacy["total_energy"] = renamed
    entity_registry.async_update_entity(legacy["charging_power"], name="Wallbox power")
    entity_registry.async_update_entity(
        legacy["energy_target"], disabled_by=er.RegistryEntryDisabler.USER
    )
    entity_registry.async_update_entity(
        legacy["plug_state"],
        area_id=area.id,
        icon="mdi:ev-plug-type2",
        labels={label.label_id},
    )

    await _async_setup_yaml(hass, {CONF_HOST: HOST})

    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    keba_entries = [
        registry_entry
        for registry_entry in entity_registry.entities.values()
        if registry_entry.platform == DOMAIN
    ]
    assert len(keba_entries) == len(ENTITIES)
    for platform, suffix, _, _ in ENTITIES:
        unique_id = f"keba_wallbox_{SERIAL}_{suffix}"
        entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
        assert entity_id == legacy[suffix]
        registry_entry = entity_registry.async_get(entity_id)
        assert registry_entry.config_entry_id == entry.entry_id

    # The disabled entity stays disabled, and a name set by the user stays.
    expected_names = {
        legacy[suffix]: f"KEBA P30 {name}" for _, suffix, _, name in ENTITIES
    }
    del expected_names[legacy["energy_target"]]
    expected_names[legacy["charging_power"]] = "Wallbox power"
    assert {
        state.entity_id: state.name for state in hass.states.async_all()
    } == expected_names
    target = entity_registry.async_get(legacy["energy_target"])
    assert target.disabled_by is er.RegistryEntryDisabler.USER

    plug = entity_registry.async_get(legacy["plug_state"])
    assert plug.area_id == area.id
    assert plug.icon == "mdi:ev-plug-type2"
    assert plug.labels == {label.label_id}

    # Long-term statistics follow the entity ID, the unit and the state class.
    total = hass.states.get(renamed)
    assert total.state == "4855.65"
    assert (
        total.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfEnergy.KILO_WATT_HOUR
    )
    assert (
        total.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )
    assert (
        total.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENERGY
    )


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ConnectionError("no reply"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_yaml_import_unreachable_station(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    error: Exception,
    reason: str,
) -> None:
    """Test a failed import raises an issue, and leaves the registry as it was."""
    legacy = _legacy_entities(entity_registry)
    mock_keba.setup_error = error

    await _async_setup_yaml(hass, {CONF_HOST: HOST})

    assert not hass.config_entries.async_entries(DOMAIN)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{reason}"
    )
    assert issue is not None
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {
        "domain": DOMAIN,
        "integration_title": "Keba Charging Station",
        "host": HOST,
    }
    assert len(issue_registry.issues) == 1
    # Nothing is removed: the next start imports again and finds the entities.
    for platform, suffix, _, _ in ENTITIES:
        assert (
            entity_registry.async_get_entity_id(
                platform, DOMAIN, f"keba_wallbox_{SERIAL}_{suffix}"
            )
            == legacy[suffix]
        )
    mock_keba.transports[0].close.assert_called_once_with()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ConnectionError("no reply"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_setup_after_a_failed_yaml_import(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    error: Exception,
    reason: str,
) -> None:
    """Test setting up a station without a restart clears the failed import's issue."""
    mock_keba.setup_error = error
    await _async_setup_yaml(hass, {CONF_HOST: HOST})
    assert issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{reason}"
    )

    mock_keba.setup_error = None
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not issue_registry.issues


@pytest.mark.parametrize("keba_options", [{"rfid": "CAFE0001"}])
async def test_yaml_with_an_entry(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test YAML left in place after the import changes nothing, and stays flagged."""
    mock_config_entry.add_to_hass(hass)

    await _async_setup_yaml(hass, {CONF_HOST: "192.0.2.99", **YAML_OPTIONS})

    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data == {CONF_HOST: HOST}
    assert mock_config_entry.options == {"rfid": "CAFE0001"}
    # Only the entry connected; the import did not touch the UDP port.
    assert len(mock_keba.transports) == 1
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert len(issue_registry.issues) == 1
