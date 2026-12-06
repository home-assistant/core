"""The tests for the Sure Petcare switch platform."""

from copy import deepcopy
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from surepy.exceptions import SurePetcareError

from homeassistant.components.surepetcare.coordinator import SCAN_INTERVAL
from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import HOUSEHOLD_ID, MOCK_API_DATA, MOCK_CAT_FLAP, MOCK_PET, PET_TAG_ID

ENTITY_ID = "switch.pet_indoor_mode_cat_flap"


@pytest.fixture
def api_data():
    """Serve a per-test copy of the API data, so tests can change it."""
    data = deepcopy(MOCK_API_DATA)
    with patch.dict(
        "tests.components.surepetcare.conftest.MOCK_API_DATA", data, clear=True
    ):
        yield data


def _pet(api_data: dict) -> dict:
    return next(p for p in api_data["pets"] if p["id"] == MOCK_PET["id"])


def _cat_flap_tags(api_data: dict) -> list[dict]:
    return next(d for d in api_data["devices"] if d["id"] == MOCK_CAT_FLAP["id"])[
        "tags"
    ]


async def test_switch_created_per_pet_and_flap(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    api_data: dict,
    surepetcare,
    mock_config_entry_setup: MockConfigEntry,
) -> None:
    """Only the flap that knows the pet's tag gets a switch."""
    switches = hass.states.async_entity_ids(SWITCH_DOMAIN)
    assert switches == [ENTITY_ID]

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    entity = entity_registry.async_get(ENTITY_ID)
    assert (
        entity.unique_id
        == f"{HOUSEHOLD_ID}-{MOCK_PET['id']}-{MOCK_CAT_FLAP['id']}-indoor_mode"
    )


async def test_turn_on_and_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    api_data: dict,
    surepetcare,
    mock_config_entry_setup: MockConfigEntry,
) -> None:
    """Turning the switch on sets the indoor profile, off the outdoor one.

    The API reports a new profile only after the flap applied it, so the
    switch keeps the new state until the next scheduled update.
    """
    tag = next(t for t in _cat_flap_tags(api_data) if t["id"] == PET_TAG_ID)

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 3
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # The flap applied it; the next update confirms the state.
    tag["profile"] = 3
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    surepetcare.set_device_tag_profile.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 2
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_turn_on_error(
    hass: HomeAssistant,
    api_data: dict,
    surepetcare,
    mock_config_entry_setup: MockConfigEntry,
) -> None:
    """An API error is raised to the caller and the state is kept."""
    surepetcare.set_device_tag_profile.side_effect = SurePetcareError("boom")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_unavailable_when_tag_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    api_data: dict,
    surepetcare,
    mock_config_entry_setup: MockConfigEntry,
) -> None:
    """The switch goes unavailable when the flap no longer knows the pet."""
    _cat_flap_tags(api_data).clear()

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_follows_new_pet_tag(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    api_data: dict,
    surepetcare,
    mock_config_entry_setup: MockConfigEntry,
) -> None:
    """The switch follows the pet to a new tag, and goes unavailable without one."""
    new_tag_id = PET_TAG_ID + 1
    _pet(api_data)["tag_id"] = new_tag_id
    _cat_flap_tags(api_data).append({"id": new_tag_id, "index": 2, "profile": 3})

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], new_tag_id, 2
    )

    del _pet(api_data)["tag_id"]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
