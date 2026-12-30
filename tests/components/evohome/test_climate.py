"""The tests for the climate platform of evohome.

All evohome systems have controllers and at least one zone.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.evohome.const import DOMAIN, SCAN_INTERVAL_DEFAULT
from homeassistant.const import EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import location_status_fixture, setup_evohome
from .const import TEST_INSTALLS


@pytest.mark.parametrize("install", [*TEST_INSTALLS, "botched"])
async def test_setup_platform(
    hass: HomeAssistant,
    config: dict[str, str],
    install: str,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entities and their states after setup of evohome."""

    # Cannot use the evohome fixture here, as need to set dtm first
    #  - some extended state attrs are relative the current time
    freezer.move_to("2024-07-10T12:00:00Z")

    async for _ in setup_evohome(hass, config, install=install):
        pass

    climate_states = hass.states.async_all(CLIMATE_DOMAIN)
    assert climate_states

    for x in climate_states:
        assert x == snapshot(name=f"{x.entity_id}-state")


@pytest.mark.parametrize("install", ["default"])
async def test_entities_update_over_time(
    hass: HomeAssistant,
    config: dict[str, str],
    install: str,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test extended attributes update as time passes.

    Verifies that time-dependent state attrs (e.g. schedules) vary as time advances.
    """

    # Cannot use the evohome fixture here, as need to set dtm first
    #  - some extended state attrs are relative the current time
    freezer.move_to("2024-07-10T05:30:00Z")

    # stay inside this context to have the mocked RESTful API
    async for _ in setup_evohome(hass, config, install=install):
        for x in hass.states.async_all(CLIMATE_DOMAIN):
            assert x == snapshot(name=f"{x.entity_id}-state-initial")

        freezer.tick(timedelta(hours=12))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        for x in hass.states.async_all(CLIMATE_DOMAIN):
            assert x == snapshot(name=f"{x.entity_id}-state-updated")


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_ctl_set_hvac_mode(
    hass: HomeAssistant,
    ctl_id: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.SET_HVAC_MODE of an evohome controller."""

    results = []

    # ClimateService.SET_HVAC_MODE: HVACMode.OFF
    with patch("evohomeasync2.control_system.ControlSystem.set_mode") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ctl_id,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            blocking=True,
        )

        try:
            mock_fcn.assert_awaited_once_with("heating_off")
        except AssertionError:
            mock_fcn.assert_awaited_once_with("off")

        results.append(mock_fcn.await_args.args)  # type: ignore[union-attr]

    # ClimateService.SET_HVAC_MODE: HVACMode.HEAT
    with patch("evohomeasync2.control_system.ControlSystem.set_mode") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ctl_id,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )

        try:
            mock_fcn.assert_awaited_once_with("auto")
        except AssertionError:
            mock_fcn.assert_awaited_once_with("heat")

        results.append(mock_fcn.await_args.args)  # type: ignore[union-attr]

    assert results == snapshot


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_ctl_set_temperature(
    hass: HomeAssistant,
    ctl_id: str,
) -> None:
    """Test ClimateService.SET_TEMPERATURE of an evohome controller."""

    # Entity climate.xxx does not support this service
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ctl_id,
                ClimateServiceArgument.TEMPERATURE: 19.1,
            },
            blocking=True,
        )


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_ctl_turn_off(
    hass: HomeAssistant,
    ctl_id: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.TURN_OFF of an evohome controller."""

    results = []

    # ClimateService.TURN_OFF
    with patch("evohomeasync2.control_system.ControlSystem.set_mode") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {
                TargetKey.ENTITY_ID: ctl_id,
            },
            blocking=True,
        )

        try:
            mock_fcn.assert_awaited_once_with("heating_off")
        except AssertionError:
            mock_fcn.assert_awaited_once_with("off")

        results.append(mock_fcn.await_args.args)  # type: ignore[union-attr]

    assert results == snapshot


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("preset_mode", "expected_mode"),
    [
        pytest.param("away", "away", id="away"),
        pytest.param("eco", "auto_with_eco", id="eco"),
    ],
)
async def test_ctl_set_preset_mode(
    hass: HomeAssistant,
    ctl_id: str,
    preset_mode: str,
    expected_mode: str,
) -> None:
    """Test setting the preset mode of an evohome controller."""

    with patch("evohomeasync2.control_system.ControlSystem.set_mode") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ctl_id,
                ClimateServiceArgument.PRESET_MODE: preset_mode,
            },
            blocking=True,
        )

    mock_fcn.assert_awaited_once_with(expected_mode)


@pytest.mark.parametrize("install", ["sys_006"])
async def test_ctl_turn_off_unsupported(
    hass: HomeAssistant,
    ctl_id: str,
) -> None:
    """Test turning off a controller that has neither the HeatingOff nor Off mode."""

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {
                TargetKey.ENTITY_ID: ctl_id,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "mode_not_supported"
    assert exc_info.value.translation_placeholders == {"mode": "HeatingOff"}


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_ctl_turn_on(
    hass: HomeAssistant,
    ctl_id: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.TURN_ON of an evohome controller."""

    results = []

    # ClimateService.TURN_ON
    with patch("evohomeasync2.control_system.ControlSystem.set_mode") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ctl_id,
            },
            blocking=True,
        )

        try:
            mock_fcn.assert_awaited_once_with("auto")
        except AssertionError:
            mock_fcn.assert_awaited_once_with("heat")

        results.append(mock_fcn.await_args.args)  # type: ignore[union-attr]

    assert results == snapshot


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_zone_set_hvac_mode(
    hass: HomeAssistant,
    zone_id: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.SET_HVAC_MODE of an evohome heating zone."""

    results = []

    # ClimateService.SET_HVAC_MODE: HVACMode.HEAT
    with patch("evohomeasync2.zone.Zone.reset") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: zone_id,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once_with()

    # ClimateService.SET_HVAC_MODE: HVACMode.OFF
    with patch("evohomeasync2.zone.Zone.set_temperature") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: zone_id,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once()

        assert mock_fcn.await_args is not None  # mypy hint
        assert mock_fcn.await_args.args != ()  # minimum target temp
        assert mock_fcn.await_args.kwargs == {"until": None}

        results.append(mock_fcn.await_args.args)

    assert results == snapshot


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_zone_set_preset_mode(
    hass: HomeAssistant,
    zone_id: str,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.SET_PRESET_MODE of an evohome heating zone."""

    freezer.move_to("2024-07-10T12:00:00Z")
    results = []

    # ClimateService.SET_PRESET_MODE: none
    with patch("evohomeasync2.zone.Zone.reset") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: zone_id,
                ClimateServiceArgument.PRESET_MODE: "none",
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once_with()

    # ClimateService.SET_PRESET_MODE: permanent
    with patch("evohomeasync2.zone.Zone.set_temperature") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: zone_id,
                ClimateServiceArgument.PRESET_MODE: "permanent",
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once()

        assert mock_fcn.await_args is not None  # mypy hint
        assert mock_fcn.await_args.args != ()  # current target temp
        assert mock_fcn.await_args.kwargs == {"until": None}

        results.append(mock_fcn.await_args.args)

    # ClimateService.SET_PRESET_MODE: temporary
    with patch("evohomeasync2.zone.Zone.set_temperature") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: zone_id,
                ClimateServiceArgument.PRESET_MODE: "temporary",
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once()

        assert mock_fcn.await_args is not None  # mypy hint
        assert mock_fcn.await_args.args != ()  # current target temp
        assert mock_fcn.await_args.kwargs != {}  # next setpoint dtm

        results.append(mock_fcn.await_args.args)
        results.append(mock_fcn.await_args.kwargs)

    assert results == snapshot


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_zone_set_temperature(
    hass: HomeAssistant,
    zone_id: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.SET_TEMPERATURE of an evohome heating zone."""

    results = []

    # ClimateService.SET_TEMPERATURE: temperature
    with patch("evohomeasync2.zone.Zone.set_temperature") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: zone_id,
                ClimateServiceArgument.TEMPERATURE: 19.1,
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once()

        assert mock_fcn.await_args is not None  # mypy hint
        assert mock_fcn.await_args.args == (19.1,)
        assert mock_fcn.await_args.kwargs != {}  # next setpoint dtm

        results.append(mock_fcn.await_args.kwargs)

    assert results == snapshot


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("now", "expected_until"),
    [
        pytest.param(
            "2022-03-07T18:59:00Z",
            datetime(2022, 3, 7, 19, 0, tzinfo=UTC),  # the end of the override
            id="active",
        ),
        pytest.param(
            "2022-03-07T19:00:00Z",
            datetime(2022, 3, 7, 22, 10, tzinfo=UTC),  # the next switchpoint
            id="expired",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_zone_set_temperature_during_override(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    now: str,
    expected_until: datetime,
) -> None:
    """Test a temporary override keeps its end time, unless it has already passed."""

    freezer.move_to(now)

    with patch("evohomeasync2.zone.Zone.set_temperature") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: "climate.front_room",
                ClimateServiceArgument.TEMPERATURE: 19.1,
            },
            blocking=True,
        )

    mock_fcn.assert_awaited_once_with(19.1, until=expected_until)


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_zone_turn_off(
    hass: HomeAssistant,
    zone_id: str,
    snapshot: SnapshotAssertion,
) -> None:
    """Test ClimateService.TURN_OFF of an evohome heating zone."""

    results = []

    # ClimateService.TURN_OFF
    with patch("evohomeasync2.zone.Zone.set_temperature") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {
                TargetKey.ENTITY_ID: zone_id,
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once()

        assert mock_fcn.await_args is not None  # mypy hint
        assert mock_fcn.await_args.args != ()  # minimum target temp
        assert mock_fcn.await_args.kwargs == {"until": None}

        results.append(mock_fcn.await_args.args)

    assert results == snapshot


@pytest.mark.parametrize("install", TEST_INSTALLS)
async def test_zone_turn_on(
    hass: HomeAssistant,
    zone_id: str,
) -> None:
    """Test ClimateService.TURN_ON of an evohome heating zone."""

    # ClimateService.TURN_ON
    with patch("evohomeasync2.zone.Zone.reset") as mock_fcn:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {
                TargetKey.ENTITY_ID: zone_id,
            },
            blocking=True,
        )

        mock_fcn.assert_awaited_once_with()


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_ctl_translation_key(
    entity_registry: er.EntityRegistry,
    ctl_id: str,
) -> None:
    """Test the controller has the translation_key that its icon is keyed by."""

    entry = entity_registry.async_get(ctl_id)
    assert entry is not None
    assert entry.translation_key == "controller"


@pytest.mark.parametrize("install", ["botched"])
@pytest.mark.usefixtures("evohome")
async def test_invalid_zone_ignored(
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a zone of an unsupported type is logged, and has no entities."""

    assert (
        "homeassistant.components.evohome.climate",
        logging.WARNING,
        "Ignoring: zone_valves (sydney), id=3450734, name=Garage, location_id=2738909: "
        "unknown/invalid zone type, report as an issue if you feel this zone type "
        "should be supported",
    ) in [(r.name, r.levelno, r.getMessage()) for r in caplog.get_records("setup")]

    assert not entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "3450734")
    assert not entity_registry.async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, "3450734_reset"
    )


@pytest.mark.parametrize("install", ["minimal"])
@pytest.mark.parametrize(
    ("name_by_user", "friendly_name"),
    [
        pytest.param(None, "Lounge", id="device_name"),
        pytest.param("My zone", "My zone", id="name_by_user"),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_zone_rename(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    name_by_user: str | None,
    friendly_name: str,
) -> None:
    """Test a zone renamed in TCC renames its device, unless renamed by the user."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "3432576"), entry.entry_id
    )
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user=name_by_user)

    status = deepcopy(location_status_fixture(install))
    status["gateways"][0]["temperatureControlSystems"][0]["zones"][0]["name"] = "Lounge"  # type: ignore[index]

    with patch(
        "tests.components.evohome.conftest.location_status_fixture",
        return_value=status,
    ):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    device = device_registry.async_get(device.id)
    assert device is not None
    assert device.name == "Lounge"
    assert device.name_by_user == name_by_user

    # the entity_id is kept, but the friendly names follow the device's name
    state = hass.states.get("climate.main_room")
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == friendly_name

    state = hass.states.get("button.main_room_clear_override")
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == (
        f"{friendly_name} Clear override"
    )


@pytest.mark.parametrize("install", ["minimal"])
@pytest.mark.usefixtures("evohome")
async def test_zone_rename_climate_disabled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
) -> None:
    """Test a zone renamed in TCC renames its device, even if its climate is disabled."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    entity_registry.async_update_entity(
        "climate.main_room", disabled_by=er.RegistryEntryDisabler.USER
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.main_room") is None

    status = deepcopy(location_status_fixture(install))
    status["gateways"][0]["temperatureControlSystems"][0]["zones"][0]["name"] = "Lounge"  # type: ignore[index]

    with patch(
        "tests.components.evohome.conftest.location_status_fixture",
        return_value=status,
    ):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "3432576"), entry.entry_id
    )
    assert device is not None
    assert device.name == "Lounge"

    state = hass.states.get("button.main_room_clear_override")
    assert state is not None
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Lounge Clear override"
    )
