"""Tests for setting up the KEBA charging station integration."""

import errno
import socket
from typing import Any
from unittest.mock import ANY, MagicMock, call

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.keba.const import DOMAIN, KebaService
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN, NotifyService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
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
    "refresh_interval": 30,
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
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test setup connects, requests the station's data, then starts polling."""
    assert mock_config_entry.state is ConfigEntryState.LOADED
    setup_keba.setup.assert_awaited_once_with(ANY, None)
    # The initial request during setup, then the first poll.
    assert setup_keba.request_data.await_count == 2
    assert hass.services.has_service(DOMAIN, KebaService.REQUEST_DATA)
    assert hass.services.has_service(NOTIFY_DOMAIN, NotifyService.NOTIFY)
    assert hass.states.get("sensor.keba_p30_charging_power") is not None

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SERIAL), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "KEBA P30"
    assert device.manufacturer == "KEBA"
    assert device.serial_number == SERIAL
    assert device.sw_version == "P30 v 3.10.53 (230713-211537)"


@pytest.mark.parametrize(
    ("product", "slug"),
    [
        ("KEBA P30", "keba_p30"),
        ("KEBA P20", "keba_p20"),
        ("BMW Wallbox", "bmw_wallbox"),
    ],
)
async def test_entity_names(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    keba_data: dict[str, Any],
    entity_registry: er.EntityRegistry,
    product: str,
    slug: str,
) -> None:
    """Test a new install gets the entity IDs and names a YAML install had."""
    keba_data["Product"] = product
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)

    for platform, suffix, object_id, name in ENTITIES:
        entity_id = f"{platform}.{slug}_{object_id}"
        assert (
            entity_registry.async_get_entity_id(
                platform, DOMAIN, f"keba_wallbox_{SERIAL}_{suffix}"
            )
            == entity_id
        )
        assert hass.states.get(entity_id).name == f"{product} {name}"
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
    mock_keba.set_failsafe.assert_not_awaited()
    mock_keba.request_data.assert_not_awaited()
    # The library binds the port before it fails; a retry could not bind it again.
    mock_keba.transports[0].close.assert_called_once_with()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)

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
    mock_keba.set_failsafe.assert_not_awaited()
    assert mock_keba.request_data.await_count == 1
    mock_keba.transports[0].close.assert_called_once_with()


async def test_setup_another_station_at_the_host(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    keba_data: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a station with another serial number does not take over the entry."""
    keba_data["Serial"] = "87654321"
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    mock_keba.set_failsafe.assert_not_awaited()
    mock_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, mock_keba, 30) == 0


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
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the entry frees the UDP port, and removes device and entities."""
    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await async_settle(hass)

    setup_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0
    assert not device_registry.devices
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


async def test_home_assistant_stop(
    hass: HomeAssistant, setup_keba: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test stopping Home Assistant stops polling and frees the UDP port."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await async_settle(hass)

    setup_keba.transports[0].close.assert_called_once_with()
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0


async def test_unload_during_a_command(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a command that is running while the entry unloads restarts no polling."""

    async def unload(*args: Any) -> None:
        await hass.config_entries.async_unload(mock_config_entry.entry_id)

    setup_keba.enable.side_effect = unload

    await hass.services.async_call(DOMAIN, KebaService.ENABLE, blocking=True)
    await async_settle(hass)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert await async_polls_within(hass, freezer, setup_keba, 30) == 0


async def test_polls_every_refresh_interval(
    hass: HomeAssistant, setup_keba: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test the polling loop requests the station's data every 5 seconds."""
    assert await async_seconds_until_poll(hass, freezer, setup_keba) == 5
    assert await async_seconds_until_poll(hass, freezer, setup_keba) == 5


@pytest.mark.parametrize(
    ("keba_options", "expected_delay"),
    [
        ({"refresh_interval": 2}, 5),
        ({"refresh_interval": 5}, 5),
        ({"refresh_interval": 30}, 30),
    ],
)
async def test_refresh_interval_has_a_floor(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    freezer: FrozenDateTimeFactory,
    expected_delay: int,
) -> None:
    """Test the polling interval is the configured one, but never under 5 seconds."""
    assert await async_seconds_until_poll(hass, freezer, setup_keba) == expected_delay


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


@pytest.mark.parametrize("host", [HOST, "p30.home.arpa"])
async def test_yaml_import(
    hass: HomeAssistant,
    mock_keba: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    host: str,
) -> None:
    """Test YAML is imported with its host and options, and flagged as deprecated."""
    await _async_setup_yaml(hass, {CONF_HOST: host, **YAML_OPTIONS})

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert entries[0].title == "KEBA P30"
    assert entries[0].unique_id == SERIAL
    assert entries[0].data == {CONF_HOST: host}
    assert entries[0].options == YAML_OPTIONS
    # The import's connection was closed before the entry opened its own.
    assert mock_keba.open_transports_at_setup == [0, 0]
    mock_keba.set_failsafe.assert_awaited_once_with(60, 10, 1)
    assert await async_seconds_until_poll(hass, freezer, mock_keba) == 30
    await hass.services.async_call(DOMAIN, KebaService.AUTHORIZE, blocking=True)
    mock_keba.start.assert_awaited_once_with("1234ABCD")
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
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
        "refresh_interval": 5,
    }
    mock_keba.set_failsafe.assert_awaited_once_with(0, 0, 0)


async def test_yaml_import_out_of_range_failsafe(
    hass: HomeAssistant, mock_keba: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test YAML with a failsafe the library rejects imports, and warns as before."""
    mock_keba.set_failsafe.side_effect = ValueError("timeout out of range")

    await _async_setup_yaml(
        hass, {CONF_HOST: HOST, "failsafe": True, "failsafe_timeout": 5}
    )

    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options["failsafe_timeout"] == 5
    mock_keba.set_failsafe.assert_awaited_once_with(5, 6, 0)
    assert "Could not set failsafe mode timeout out of range" in caplog.text
    assert hass.states.get("sensor.keba_p30_charging_power") is not None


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
    for platform, suffix, _, name in ENTITIES:
        unique_id = f"keba_wallbox_{SERIAL}_{suffix}"
        entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
        assert entity_id == legacy[suffix]
        registry_entry = entity_registry.async_get(entity_id)
        assert registry_entry.config_entry_id == entry.entry_id
        assert registry_entry.device_id is not None
        if suffix == "energy_target":
            assert registry_entry.disabled_by is er.RegistryEntryDisabler.USER
            assert hass.states.get(entity_id) is None
        elif suffix == "charging_power":
            # Core puts the device name in front of a name set by the user.
            assert hass.states.get(entity_id).name == "KEBA P30 Wallbox power"
        else:
            assert hass.states.get(entity_id).name == f"KEBA P30 {name}"

    plug = entity_registry.async_get(legacy["plug_state"])
    assert plug.area_id == area.id
    assert plug.icon == "mdi:ev-plug-type2"
    assert plug.labels == {label.label_id}

    # Long-term statistics follow the entity ID, the unit and the state class.
    total = hass.states.get(renamed)
    assert total.state == "4855.65"
    assert total.attributes["unit_of_measurement"] == "kWh"
    assert total.attributes["state_class"] == "total_increasing"
    assert total.attributes["device_class"] == "energy"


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
