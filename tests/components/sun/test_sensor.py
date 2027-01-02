"""The tests for the Sun sensor platform."""

from datetime import datetime, timedelta

from astral import LocationInfo, Observer
import astral.sun
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components import sun
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    SUN_EVENT_SUNRISE,
    EntityCategory,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.sun import get_observer_astral_event_next
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_setting_rising(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test retrieving sun setting and rising."""
    utc_now = datetime(2016, 11, 1, 8, 0, 0, tzinfo=dt_util.UTC)
    freezer.move_to(utc_now)
    await async_setup_component(hass, sun.DOMAIN, {sun.DOMAIN: {}})
    await hass.async_block_till_done()

    utc_today = utc_now.date()

    location = LocationInfo(
        latitude=hass.config.latitude, longitude=hass.config.longitude
    )

    mod = -1
    while True:
        next_dawn = astral.sun.dawn(
            location.observer, date=utc_today + timedelta(days=mod)
        )
        if next_dawn > utc_now:
            break
        mod += 1

    mod = -1
    while True:
        next_dusk = astral.sun.dusk(
            location.observer, date=utc_today + timedelta(days=mod)
        )
        if next_dusk > utc_now:
            break
        mod += 1

    mod = -1
    while True:
        next_midnight = astral.sun.midnight(
            location.observer, date=utc_today + timedelta(days=mod)
        )
        if next_midnight > utc_now:
            break
        mod += 1

    mod = -1
    while True:
        next_noon = astral.sun.noon(
            location.observer, date=utc_today + timedelta(days=mod)
        )
        if next_noon > utc_now:
            break
        mod += 1

    mod = -1
    while True:
        next_rising = astral.sun.sunrise(
            location.observer, date=utc_today + timedelta(days=mod)
        )
        if next_rising > utc_now:
            break
        mod += 1

    mod = -1
    while True:
        next_setting = astral.sun.sunset(
            location.observer, date=utc_today + timedelta(days=mod)
        )
        if next_setting > utc_now:
            break
        mod += 1

    expected_solar_elevation = astral.sun.elevation(location.observer, utc_now)
    expected_solar_azimuth = astral.sun.azimuth(location.observer, utc_now)

    state1 = hass.states.get("sensor.sun_next_dawn")
    state2 = hass.states.get("sensor.sun_next_dusk")
    state3 = hass.states.get("sensor.sun_next_midnight")
    state4 = hass.states.get("sensor.sun_next_noon")
    state5 = hass.states.get("sensor.sun_next_rising")
    state6 = hass.states.get("sensor.sun_next_setting")
    assert next_dawn.replace(microsecond=0) == dt_util.parse_datetime(state1.state)
    assert next_dusk.replace(microsecond=0) == dt_util.parse_datetime(state2.state)
    assert next_midnight.replace(microsecond=0) == dt_util.parse_datetime(state3.state)
    assert next_noon.replace(microsecond=0) == dt_util.parse_datetime(state4.state)
    assert next_rising.replace(microsecond=0) == dt_util.parse_datetime(state5.state)
    assert next_setting.replace(microsecond=0) == dt_util.parse_datetime(state6.state)
    solar_elevation_state = hass.states.get("sensor.sun_solar_elevation")
    assert float(solar_elevation_state.state) == pytest.approx(
        expected_solar_elevation, 0.1
    )
    solar_azimuth_state = hass.states.get("sensor.sun_solar_azimuth")
    assert float(solar_azimuth_state.state) == pytest.approx(
        expected_solar_azimuth, 0.1
    )

    entry_ids = hass.config_entries.async_entries("sun")

    entity = entity_registry.async_get("sensor.sun_next_dawn")

    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-next_dawn"

    freezer.tick(timedelta(hours=24))
    # Block once for Sun to update
    await hass.async_block_till_done()
    # Block another time for the sensors to update
    await hass.async_block_till_done()

    # Make sure all the signals work
    assert state1.state != hass.states.get("sensor.sun_next_dawn").state
    assert state2.state != hass.states.get("sensor.sun_next_dusk").state
    assert state3.state != hass.states.get("sensor.sun_next_midnight").state
    assert state4.state != hass.states.get("sensor.sun_next_noon").state
    assert state5.state != hass.states.get("sensor.sun_next_rising").state
    assert state6.state != hass.states.get("sensor.sun_next_setting").state
    assert (
        solar_elevation_state.state
        != hass.states.get("sensor.sun_solar_elevation").state
    )
    assert (
        solar_azimuth_state.state != hass.states.get("sensor.sun_solar_azimuth").state
    )

    entity = entity_registry.async_get("sensor.sun_next_dusk")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-next_dusk"

    entity = entity_registry.async_get("sensor.sun_next_midnight")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-next_midnight"

    entity = entity_registry.async_get("sensor.sun_next_noon")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-next_noon"

    entity = entity_registry.async_get("sensor.sun_next_rising")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-next_rising"

    entity = entity_registry.async_get("sensor.sun_next_setting")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-next_setting"

    entity = entity_registry.async_get("sensor.sun_solar_elevation")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-solar_elevation"

    entity = entity_registry.async_get("sensor.sun_solar_azimuth")
    assert entity
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry_ids[0].entry_id}-solar_azimuth"


@pytest.mark.parametrize(
    ("key", "expected_state", "expected_unit"),
    [
        ("observer_latitude", "59.9139", None),
        ("observer_longitude", "10.7522", None),
        ("observer_elevation", "23.0", UnitOfLength.METERS),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_observer_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    key: str,
    expected_state: str,
    expected_unit: str | None,
) -> None:
    """Test the initial state of the observer sensors."""
    await hass.config.async_update(latitude=59.9139, longitude=10.7522, elevation=23)
    assert await async_setup_component(hass, sun.DOMAIN, {})
    await hass.async_block_till_done()

    state = hass.states.get(f"sensor.sun_{key}")
    assert state.state == expected_state
    assert state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == expected_unit

    entry = hass.config_entries.async_entries(sun.DOMAIN)[0]
    entity = entity_registry.async_get(state.entity_id)
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id == f"{entry.entry_id}-{key}"


@pytest.mark.parametrize(
    "config_update",
    [
        pytest.param({"latitude": -33.8688, "longitude": 151.2093}, id="location"),
        pytest.param({"elevation": 2500}, id="elevation"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_observer_sensors_follow_recalculation(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_update: dict[str, float],
) -> None:
    """Test published sun values can be reproduced from the published observer."""
    now = datetime(2016, 11, 1, 8, 0, 0, tzinfo=dt_util.UTC)
    freezer.move_to(now)
    await hass.config.async_update(latitude=59.9139, longitude=10.7522, elevation=23)
    assert await async_setup_component(hass, sun.DOMAIN, {})
    await hass.async_block_till_done()
    rising_before = hass.states.get("sensor.sun_next_rising").state

    await hass.config.async_update(**config_update)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.sun_next_rising").state != rising_before
    observer = Observer(
        *(
            float(hass.states.get(f"sensor.sun_observer_{key}").state)
            for key in ("latitude", "longitude", "elevation")
        )
    )
    assert observer == Observer(
        hass.config.latitude, hass.config.longitude, hass.config.elevation
    )
    assert dt_util.parse_datetime(
        hass.states.get("sensor.sun_next_rising").state
    ) == get_observer_astral_event_next(observer, SUN_EVENT_SUNRISE, now).replace(
        microsecond=0
    )
    assert float(hass.states.get("sensor.sun_solar_azimuth").state) == round(
        astral.sun.azimuth(observer, now), 2
    )
    assert float(hass.states.get("sensor.sun_solar_elevation").state) == round(
        astral.sun.elevation(observer, now), 2
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_observer_sensors_expose_observer_in_use(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the observer sensors do not mirror the core configuration."""
    freezer.move_to(datetime(2016, 11, 1, 8, 0, 0, tzinfo=dt_util.UTC))
    assert await async_setup_component(hass, sun.DOMAIN, {})
    await hass.async_block_till_done()
    latitude = hass.states.get("sensor.sun_observer_latitude").state
    next_rising = dt_util.parse_datetime(
        hass.states.get("sensor.sun_next_rising").state
    )

    # Changed without a core config update event, so the observer is not updated
    hass.config.latitude = 10
    freezer.move_to(next_rising + timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        dt_util.parse_datetime(hass.states.get("sensor.sun_next_rising").state)
        > next_rising
    )
    assert hass.states.get("sensor.sun_observer_latitude").state == latitude


async def test_observer_sensors_disabled_by_default(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the observer sensors are disabled by default."""
    assert await async_setup_component(hass, sun.DOMAIN, {})
    await hass.async_block_till_done()

    for key in ("latitude", "longitude", "elevation"):
        entity = entity_registry.async_get(f"sensor.sun_observer_{key}")
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity.entity_id) is None
