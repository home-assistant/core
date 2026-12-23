"""The tests for SleepIQ light platform."""

from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.sleepiq.coordinator import LONGER_UPDATE_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow

from .conftest import BED_ID, BED_NAME_LOWER, setup_platform


async def test_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_asyncsleepiq,
    snapshot: SnapshotAssertion,
) -> None:
    """Test for successfully setting up the SleepIQ platform."""
    entry = await setup_platform(hass, LIGHT_DOMAIN)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


async def test_light_set_states(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test light change."""
    await setup_platform(hass, LIGHT_DOMAIN)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {
            TargetKey.ENTITY_ID: (
                f"light.{BED_NAME_LOWER}_sleepnumber_{BED_NAME_LOWER}_light_1"
            )
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_asyncsleepiq.beds[BED_ID].foundation.lights[0].turn_on.assert_called_once()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_off",
        {
            TargetKey.ENTITY_ID: (
                f"light.{BED_NAME_LOWER}_sleepnumber_{BED_NAME_LOWER}_light_1"
            )
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_asyncsleepiq.beds[BED_ID].foundation.lights[0].turn_off.assert_called_once()


async def test_switch_get_states(hass: HomeAssistant, mock_asyncsleepiq) -> None:
    """Test light update."""
    await setup_platform(hass, LIGHT_DOMAIN)

    assert (
        hass.states.get(
            f"light.{BED_NAME_LOWER}_sleepnumber_{BED_NAME_LOWER}_light_1"
        ).state
        == STATE_OFF
    )
    mock_asyncsleepiq.beds[BED_ID].foundation.lights[0].is_on = True

    async_fire_time_changed(hass, utcnow() + LONGER_UPDATE_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        hass.states.get(
            f"light.{BED_NAME_LOWER}_sleepnumber_{BED_NAME_LOWER}_light_1"
        ).state
        == STATE_ON
    )
