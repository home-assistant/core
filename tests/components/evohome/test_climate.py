"""The tests for the climate platform of evohome."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.evohome.const import DOMAIN
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .const import TEST_INSTALLS

pytestmark = pytest.mark.usefixtures("climate_only", "evohome")


@pytest.fixture
def climate_only() -> Generator[None]:
    """Set up only the climate platform."""
    with patch("homeassistant.components.evohome.PLATFORMS", [Platform.CLIMATE]):
        yield


# h032585 has no presets, and a zone with the same id as its controller
# h139906 has a zone that is off
@pytest.mark.parametrize("install", ["h032585", "h139906", "sys_006"])
async def test_setup_platform(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the climate entities created after setup of evohome."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.parametrize(
    ("install", "setup_time"),
    [pytest.param("default", "2024-07-10T05:30:00Z", id="default")],
)
async def test_entities_update_over_time(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test extended attributes update as time passes.

    Verifies that time-dependent state attrs (e.g. schedules) vary as time advances.
    """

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
async def test_ctl_translation_key(
    entity_registry: er.EntityRegistry,
    ctl_id: str,
) -> None:
    """Test the controller has the translation_key that its icon is keyed by."""

    entry = entity_registry.async_get(ctl_id)
    assert entry is not None
    assert entry.translation_key == "controller"
