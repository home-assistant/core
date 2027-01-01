"""Tests for the Electra Smart climate entity."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from electrasmart.api import ElectraApiError, WriteResult
from electrasmart.device import OperationMode
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_HIGH,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.electrasmart.climate import ATTR_LAST_MODE
from homeassistant.components.electrasmart.const import (
    DOMAIN,
    PRESET_NONE,
    PRESET_SHABAT,
    SCAN_INTERVAL_SEC,
)
from homeassistant.components.electrasmart.store import ATTR_MACS, SAVE_DELAY
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_registry import EntityRegistry, RegistryEntryDisabler

from . import async_advance_to_next_poll

ENTITY_ID = "climate.living_room"


@pytest.mark.usefixtures("setup_integration")
async def test_turn_on_keeps_the_mode_the_ac_was_last_running_in(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Turning on must not force a mode on the device."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_on.assert_called_once_with()
    mock_device.set_mode.assert_not_called()
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_turn_on_falls_back_to_cool_when_no_mode_can_be_restored(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """A unit that reports no previous mode must still turn on."""
    mock_device.turn_on = Mock(return_value=False)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_on.assert_called_once_with()
    mock_device.set_mode.assert_called_once_with(OperationMode.MODE_COOL)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_turn_off_turns_the_device_off(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Turning off goes through set_hvac_mode, which calls turn_off()."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_off.assert_called_once_with()
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_set_hvac_mode_still_selects_the_requested_mode(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Explicitly picking a mode must keep working."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )

    mock_device.set_mode.assert_called_once_with(OperationMode.MODE_COOL)
    mock_device.turn_on.assert_called_once_with()
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_set_fan_mode(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Setting a fan mode sends the new speed to the API."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    mock_device.set_fan_speed.assert_called_once_with(OperationMode.FAN_SPEED_HIGH)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_set_temperature(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Setting a target temperature sends it to the API."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    mock_device.set_temperature.assert_called_once_with(25)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.parametrize(
    ("swing_mode", "horizontal", "vertical"),
    [
        (SWING_BOTH, True, True),
        (SWING_VERTICAL, False, True),
        (SWING_HORIZONTAL, True, False),
        (SWING_OFF, False, False),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_set_swing_mode(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    swing_mode: str,
    horizontal: bool,
    vertical: bool,
) -> None:
    """Each swing mode sets both swing axes on the device."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.SWING_MODE: swing_mode},
        blocking=True,
    )

    mock_device.set_horizontal_swing.assert_called_once_with(horizontal)
    mock_device.set_vertical_swing.assert_called_once_with(vertical)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.parametrize(
    ("preset_mode", "shabat"), [(PRESET_SHABAT, True), (PRESET_NONE, False)]
)
@pytest.mark.usefixtures("setup_integration")
async def test_set_preset_mode(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    preset_mode: str,
    shabat: bool,
) -> None:
    """Selecting a preset switches the Shabat mode on the device."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: preset_mode,
        },
        blocking=True,
    )

    mock_device.set_shabat_mode.assert_called_once_with(shabat)
    mock_api.set_state.assert_awaited_once_with(mock_device)


async def _async_setup_climate(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """Set up the integration with the climate platform only.

    Used where the device the entity is built on has to be arranged before the
    entry is set up: the setup telemetry is what says whether the unit reports
    the Shabat flag, so it cannot be changed after a fixture has loaded it.
    """
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


async def test_a_preset_the_unit_does_not_report_is_refused(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A request for a flag the unit does not report is refused.

    A flag that is not reported has nothing to switch: the preset is not offered
    (see the preset-list test) and the core refuses a request that names it.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    mock_device.set_shabat_mode = Mock()
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(
        ServiceValidationError,
        match="Preset mode Shabat is not valid",
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    mock_device.set_shabat_mode.assert_not_called()
    mock_api.set_state.assert_not_awaited()


async def test_a_preset_off_is_not_refused_for_a_unit_without_the_flag(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """Turning the preset off on a unit without the flag is a no-op.

    Such a unit never had Shabat on, and the library leaves a flag the unit does
    not report where it found it, so this request changes nothing instead of
    failing: only asking for Shabat on a unit that has no Shabat is refused.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    mock_device.set_shabat_mode = Mock()
    await _async_setup_climate(hass, config_entry, mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    mock_device.set_shabat_mode.assert_called_once_with(False)
    mock_api.set_state.assert_awaited_once_with(mock_device)
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == PRESET_NONE
    )


async def test_the_shabat_preset_is_offered_once_the_unit_reports_it(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_registry: EntityRegistry,
) -> None:
    """A unit is offered the preset once it reports the flag.

    A unit that does not report the Shabat flag has nothing to switch, so the
    preset is not offered - and a later poll that reports it adds it.
    """
    shabat: dict[str, Any] = {"value": None}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE]

    shabat["value"] = False
    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]
    # The registry holds the preset too, so registering the entity with it does
    # not need a second update to add it.
    assert entity_registry.async_get(ENTITY_ID).capabilities[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]


async def test_a_poll_that_stops_reporting_the_flag_keeps_the_preset_offered(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The offered preset is not retracted by telemetry that omits the flag.

    A capability that appears and disappears with the telemetry would churn the
    entity registry, and a unit does not lose the flag it reported, so it stays
    offered - a request made while the telemetry carries no flag is refused by
    the check the command runs.
    """
    shabat: dict[str, Any] = {"value": False}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]

    shabat["value"] = None
    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]


async def test_a_preset_the_flag_stopped_being_reported_is_refused(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A unit that no longer carries the flag it reported refuses the preset.

    The preset stays offered once the unit has reported the flag, but telemetry
    can stop carrying it, and a unit with no flag has no Shabat to switch: the
    request is refused rather than written into a state that does not carry it.
    """
    shabat: dict[str, Any] = {"value": False}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])
    mock_device.set_shabat_mode = Mock()
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]

    shabat["value"] = None
    await async_advance_to_next_poll(hass, freezer)

    with pytest.raises(
        ServiceValidationError,
        match="The air conditioner Living Room does not report the Shabat mode",
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    mock_device.set_shabat_mode.assert_not_called()
    mock_api.set_state.assert_not_awaited()


async def test_a_reported_flag_keeps_the_preset_across_a_reload(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """The Shabat flag the unit reported is stored and restored.

    A unit does not lose the flag it reported, and a reload whose telemetry
    omits it must not take the preset away: the flag comes back from what the
    entity stored rather than being learned again from one poll.
    """
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]

    # The telemetry stops carrying the flag the unit had reported.
    mock_device.get_shabat_mode = Mock(return_value=None)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]


async def test_an_upgrade_does_not_inherit_the_preset_from_the_old_capability(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    entity_registry: EntityRegistry,
) -> None:
    """An upgraded installation keeps the preset only where it was reported.

    The version before this one offered the Shabat preset to every unit, so the
    registry of an installation coming from it advertises a capability its unit
    may never have reported. What counts is the flag this entity stored, never
    what the entry it is rebuilt from says.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    entity_registry.async_get_or_create(
        CLIMATE_DOMAIN,
        DOMAIN,
        mock_device.mac,
        suggested_object_id="living_room",
        capabilities={
            ClimateEntityCapabilityAttribute.PRESET_MODES: [PRESET_NONE, PRESET_SHABAT]
        },
    )

    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE]
    assert entity_registry.async_get(ENTITY_ID).capabilities[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE]


async def test_a_flag_first_reported_while_the_entity_is_disabled_is_kept(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    entity_registry: EntityRegistry,
) -> None:
    """A flag first reported while the entity is disabled is still recorded.

    A disabled entity is never added, so an observation taken once the entity is
    added would never be taken at all. It is taken before registration instead,
    and the preset is offered again when the entity comes back: the unit
    reported it, whatever its entity happens to be doing.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    await _async_setup_climate(hass, config_entry, mock_api)

    # The unit starts reporting the flag, but the entity is disabled, so the
    # setup that would store the observation never adds it.
    mock_device.get_shabat_mode = Mock(return_value=True)
    entity_registry.async_update_entity(
        ENTITY_ID, disabled_by=RegistryEntryDisabler.USER
    )

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None
    assert entity_registry.async_get(ENTITY_ID).capabilities[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]


async def test_the_reported_flag_is_kept_where_it_does_not_expire(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The flag the unit reported is kept outside the expiring restore state.

    Stored restore state stops being saved for an entity that has not been added
    for a week, so a unit left disabled for longer than that would lose the flag
    on the next restart. The record is the integration's own storage instead.
    """
    await _async_setup_climate(hass, config_entry, mock_api)

    freezer.tick(timedelta(seconds=SAVE_DELAY + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass_storage[f"electrasmart.shabat.{config_entry.entry_id}"]["data"] == {
        ATTR_MACS: [mock_device.mac]
    }


async def test_a_unit_with_nothing_stored_keeps_its_mode_unset(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A unit with no mode to report and nothing stored keeps none.

    A legacy unit reports the mode it was running in only while it runs, so a
    unit that is off and idle has no mode in its telemetry, and an entity with
    nothing stored has none to fall back on - across a reload as well.
    """
    mock_device.current_mode = None
    mock_device.get_last_mode = Mock(return_value=None)

    await _async_setup_climate(hass, config_entry, mock_api)

    assert mock_device.current_mode is None
    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_device.current_mode is None
    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes


async def test_a_disabled_entity_keeps_the_preset_in_its_registry_entry(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    entity_registry: EntityRegistry,
) -> None:
    """A disabled entity keeps the preset the unit reported in the registry.

    A disabled entity is never added, so a flag read once it has been added
    cannot put the preset back: its registry entry is written before that, and
    it is the only write a disabled entity ever gets.
    """
    await _async_setup_climate(hass, config_entry, mock_api)

    assert entity_registry.async_get(ENTITY_ID).capabilities[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]

    # The unit comes back reporting nothing, and the entity is not added again.
    mock_device.get_shabat_mode = Mock(return_value=None)
    entity_registry.async_update_entity(
        ENTITY_ID, disabled_by=RegistryEntryDisabler.USER
    )

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert entity_registry.async_get(ENTITY_ID).capabilities[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE, PRESET_SHABAT]


@pytest.mark.usefixtures("setup_integration")
async def test_command_failure_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A failing command surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("setup_integration")
async def test_rejected_command_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A command the API refuses surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response({"status": 1, "data": {"res": 0}})
    )

    with pytest.raises(
        HomeAssistantError, match="Failed to update climate.living_room"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("setup_integration")
async def test_state_comes_from_the_telemetry_fetched_during_setup(
    hass: HomeAssistant,
) -> None:
    """The entity reports a state right after setup, without waiting for a poll."""
    state = hass.states.get(ENTITY_ID)

    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 24


@pytest.mark.usefixtures("setup_integration")
async def test_update_polls_the_cloud(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The coordinator asks the API for the latest telemetry on its schedule."""
    await async_advance_to_next_poll(hass, freezer)

    mock_api.get_last_telemtry.assert_awaited_once()


@pytest.mark.usefixtures("setup_integration")
async def test_update_is_skipped_right_after_a_command(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command is not followed by a poll, as the API lags behind it."""
    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    # The scheduled poll now lands inside the window where the API still
    # serves the state from before the command.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()


async def _async_setup_two_devices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    second_device: Mock,
) -> None:
    """Set up the integration with a second AC on the account."""
    mock_api.devices.append(second_device)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


async def test_every_ac_is_polled_once_per_cycle(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
) -> None:
    """Each AC of the account is fetched once per poll, not once per entity."""
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    await async_advance_to_next_poll(hass, freezer)

    assert mock_api.get_last_telemtry.await_count == 2
    assert {
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    } == {mock_device.mac, second_device.mac}


async def test_a_command_only_pauses_the_polls_of_that_ac(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
) -> None:
    """Commanding one AC does not stop the other one from being polled."""
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    # The poll lands inside the window where the API still serves the state
    # from before the command, so only the other AC is fetched.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    ] == [second_device.mac]

    # Once the window has passed, both ACs are polled again.
    await async_advance_to_next_poll(hass, freezer)

    assert mock_api.get_last_telemtry.await_count == 3
    assert {
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    } == {mock_device.mac, second_device.mac}


async def test_failures_are_counted_per_ac(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An AC that fails to answer is counted on its own."""
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    async def _get_telemetry(device: Mock) -> None:
        """Fail for one AC only."""
        if device is mock_device:
            raise ElectraApiError("Failed to retrieve telemetry")

    mock_api.get_last_telemtry = AsyncMock(side_effect=_get_telemetry)

    await async_advance_to_next_poll(hass, freezer)
    await async_advance_to_next_poll(hass, freezer)

    assert "Failed to get Living Room (a8032ab12345) state" in caplog.text
    assert "try #2 since last success" in caplog.text

    # The other AC answering in between does not reset the count.
    await async_advance_to_next_poll(hass, freezer)

    assert "try #3 since last success" in caplog.text
    assert "Failed to get Bedroom" not in caplog.text


@pytest.mark.parametrize(
    ("horizontal", "vertical", "expected"),
    [
        (True, True, SWING_BOTH),
        (True, False, SWING_HORIZONTAL),
        (False, True, SWING_VERTICAL),
        (False, False, SWING_OFF),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_swing_mode_reflects_the_device(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
    horizontal: bool,
    vertical: bool,
    expected: str,
) -> None:
    """The reported swing mode follows the swing state of the device."""
    mock_device.is_horizontal_swing = Mock(return_value=horizontal)
    mock_device.is_vertical_swing = Mock(return_value=vertical)

    await async_advance_to_next_poll(hass, freezer)

    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.SWING_MODE]
        == expected
    )


@pytest.mark.usefixtures("setup_integration")
async def test_unavailable_device_warns_once_and_recovers(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An offline AC is unavailable, and the warning is logged once per outage."""
    warning = (
        "Electra AC climate.living_room (a8032ab12345) is not available,"
        " check its status in the Electra Smart mobile app"
    )
    mock_device.is_disconnected = Mock(return_value=True)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert caplog.text.count(warning) == 1

    await async_advance_to_next_poll(hass, freezer)

    assert caplog.text.count(warning) == 1

    mock_device.is_disconnected = Mock(return_value=False)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE
    assert "is now available" in caplog.text


@pytest.mark.usefixtures("setup_integration")
async def test_update_failure_keeps_the_old_state(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed poll keeps the last known state and logs the failure."""
    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to retrieve telemetry")
    )

    await async_advance_to_next_poll(hass, freezer)

    assert "Failed to get Living Room (a8032ab12345) state" in caplog.text
    assert "Failed to retrieve telemetry" in caplog.text
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 22
    )


@pytest.mark.usefixtures("setup_integration")
async def test_a_failed_command_is_not_published_by_a_failed_poll(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command that was not confirmed must not reach the state.

    The library writes the requested value onto the device before the command
    is sent, so after a refused command the device reports a temperature the
    cloud never accepted. Only the poll that follows can confirm it, and when
    that poll fails as well the entity has to keep the last known state.
    """
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )

    # The device kept the value of the refused command.
    mock_device.get_temperature = Mock(return_value=25)
    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to retrieve telemetry")
    )

    await async_advance_to_next_poll(hass, freezer)

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
async def test_a_skipped_poll_publishes_nothing(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll that skips an AC confirms nothing, so it publishes nothing.

    A command pauses the polls of the AC it was sent to, and a second command
    can be refused inside that window: the device then carries the value of
    the refused command while the poll landing in the window skips the AC.
    """
    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # A command that the cloud accepts pauses the polls of this AC.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    # A second command is refused, and the device keeps the value it asked for.
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )

    mock_device.get_temperature = Mock(return_value=25)

    # The scheduled poll lands inside the paused window, so the AC is skipped.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 22
    )


@pytest.mark.usefixtures("setup_integration")
async def test_a_failed_poll_still_reports_an_offline_ac_as_unavailable(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed poll only skips the state, it still updates availability."""
    mock_device.is_disconnected = Mock(return_value=True)
    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to retrieve telemetry")
    )

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
async def test_failed_updates_are_counted_until_the_next_success(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Consecutive failures are counted, and a successful poll resets the count."""
    failure = AsyncMock(side_effect=ElectraApiError("Failed to retrieve telemetry"))
    mock_api.get_last_telemtry = failure

    await async_advance_to_next_poll(hass, freezer)
    await async_advance_to_next_poll(hass, freezer)

    assert "try #2 since last success" in caplog.text

    caplog.clear()
    mock_api.get_last_telemtry = AsyncMock()

    await async_advance_to_next_poll(hass, freezer)

    assert "Failed to get" not in caplog.text

    mock_api.get_last_telemtry = failure

    await async_advance_to_next_poll(hass, freezer)

    assert "try #1 since last success" in caplog.text


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_is_exposed_while_the_unit_is_off(hass: HomeAssistant) -> None:
    """The mode the unit will turn back on to is visible next to hvac_mode."""
    state = hass.states.get(ENTITY_ID)

    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_LAST_MODE] == HVACMode.COOL


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_is_omitted_when_no_mode_was_seen(
    hass: HomeAssistant, mock_device: Mock, freezer: FrozenDateTimeFactory
) -> None:
    """A unit that has never reported a mode shows no last_mode attribute."""
    mock_device.get_last_mode = Mock(return_value=None)

    await async_advance_to_next_poll(hass, freezer)

    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes


def _follow_current_mode(device: Mock) -> None:
    """Make the mocked getter follow the mode the library keeps on the device."""
    device.get_last_mode = Mock(side_effect=lambda: device.current_mode)


def _fresh_device(factory: Callable[[str, str], Mock], mode: str | None = None) -> Mock:
    """Return a device object that has not been restored into yet."""
    device = factory("a8032ab12345", "Living Room")
    device.current_mode = mode
    _follow_current_mode(device)
    return device


async def _async_reload(
    hass: HomeAssistant, entry: MockConfigEntry, mock_api: Mock
) -> None:
    """Reload the entry with the API patched, the way setup does it."""
    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_is_restored_across_a_reload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The mode the entity last saw is restored when it comes back up."""
    mock_device.current_mode = OperationMode.MODE_HEAT
    _follow_current_mode(mock_device)

    await async_advance_to_next_poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).attributes[ATTR_LAST_MODE] == HVACMode.HEAT

    # The unit is re-added with a device object that knows nothing yet.
    fresh_device = _fresh_device(device_factory)
    mock_api.devices = [fresh_device]

    await _async_reload(hass, config_entry, mock_api)

    assert fresh_device.current_mode == OperationMode.MODE_HEAT
    assert hass.states.get(ENTITY_ID).attributes[ATTR_LAST_MODE] == HVACMode.HEAT


@pytest.mark.usefixtures("setup_integration")
async def test_a_reported_mode_is_not_overwritten_by_the_stored_one(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A mode the unit reports is fresher than the one that was stored."""
    mock_device.current_mode = OperationMode.MODE_HEAT
    _follow_current_mode(mock_device)

    await async_advance_to_next_poll(hass, freezer)

    # The unit comes back reporting COOL, which is fresher than the stored HEAT.
    fresh_device = _fresh_device(device_factory, OperationMode.MODE_COOL)
    mock_api.devices = [fresh_device]

    await _async_reload(hass, config_entry, mock_api)

    assert fresh_device.current_mode == OperationMode.MODE_COOL
    assert hass.states.get(ENTITY_ID).attributes[ATTR_LAST_MODE] == HVACMode.COOL


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_survives_a_restart_while_the_entity_is_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unavailable entity publishes no attributes, so the mode is stored aside."""
    mock_device.current_mode = OperationMode.MODE_HEAT
    _follow_current_mode(mock_device)

    await async_advance_to_next_poll(hass, freezer)

    # The unit stops reporting: HA drops its state attributes while unavailable.
    mock_device.is_disconnected = Mock(return_value=True)
    await async_advance_to_next_poll(hass, freezer)
    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes

    fresh_device = _fresh_device(device_factory)
    mock_api.devices = [fresh_device]

    await _async_reload(hass, config_entry, mock_api)

    assert fresh_device.current_mode == OperationMode.MODE_HEAT
