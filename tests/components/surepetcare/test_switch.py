"""The tests for the Sure Petcare switch platform."""

from collections.abc import Generator
from copy import deepcopy
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from surepy.exceptions import SurePetcareError

from homeassistant.components.surepetcare.coordinator import SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import HOUSEHOLD_ID, MOCK_API_DATA, MOCK_CAT_FLAP, MOCK_PET, PET_TAG_ID

ENTITY_ID = "switch.pet_indoor_mode_cat_flap"

# freezer must start before setup, or the ticks miss the first scheduled update.
pytestmark = pytest.mark.usefixtures(
    "freezer", "surepetcare", "mock_config_entry_setup"
)


@pytest.fixture(autouse=True)
def api_data() -> Generator[dict]:
    """Serve a per-test copy of the API data, so tests can change it."""
    data = deepcopy(MOCK_API_DATA)
    with patch.dict(
        "tests.components.surepetcare.conftest.MOCK_API_DATA", data, clear=True
    ):
        yield data


def _pet(api_data: dict) -> dict:
    return next(p for p in api_data["pets"] if p["id"] == MOCK_PET["id"])


def _cat_flap(api_data: dict) -> dict:
    return next(d for d in api_data["devices"] if d["id"] == MOCK_CAT_FLAP["id"])


def _cat_flap_tags(api_data: dict) -> list[dict]:
    return _cat_flap(api_data)["tags"]


async def test_switch_created_per_pet_and_flap(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Switches are created only for pet tags registered on a flap."""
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
    surepetcare: MagicMock,
) -> None:
    """Turning the switch on sets the indoor profile, off the outdoor one."""
    tag = next(t for t in _cat_flap_tags(api_data) if t["id"] == PET_TAG_ID)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 3
    )
    # The API still reports profile 2; the switch keeps the new state.
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # Once the flap has applied it, the next update reports profile 3 too.
    tag["profile"] = 3
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    surepetcare.set_device_tag_profile.reset_mock()
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 2
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_turn_on_error(hass: HomeAssistant, surepetcare: MagicMock) -> None:
    """An API error is raised to the caller and the state is kept."""
    surepetcare.set_device_tag_profile.side_effect = SurePetcareError("boom")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"tags": []}, id="tag_removed"),
        pytest.param(
            {"status": MOCK_CAT_FLAP["status"] | {"online": False}}, id="flap_offline"
        ),
    ],
)
async def test_unavailable_until_restored(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, api_data: dict, change: dict
) -> None:
    """The switch is unavailable while the flap is offline or does not know the pet."""
    flap = _cat_flap(api_data)
    original = deepcopy(flap)

    flap.update(change)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    flap.update(original)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_follows_new_pet_tag(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    api_data: dict,
    surepetcare: MagicMock,
) -> None:
    """The switch follows the pet to a new tag, and goes unavailable without one."""
    new_tag_id = PET_TAG_ID + 1
    _pet(api_data)["tag_id"] = new_tag_id
    _cat_flap_tags(api_data).append({"id": new_tag_id, "index": 3, "profile": 3})

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], new_tag_id, 2
    )

    del _pet(api_data)["tag_id"]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
