"""The tests for the Sure Petcare switch platform."""

import asyncio
from collections.abc import Callable, Generator, Iterable
from copy import deepcopy
from itertools import repeat
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_capture_events, async_fire_time_changed
from surepy.exceptions import SurePetcareConnectionError, SurePetcareError

from homeassistant.components.surepetcare.coordinator import SCAN_INTERVAL
from homeassistant.components.surepetcare.switch import (
    CONFIRM_INTERVAL,
    CONFIRM_TIMEOUT,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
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


@pytest.fixture(autouse=True)
def mock_sleep() -> Generator[AsyncMock]:
    """Skip the wait between two updates while a change is pending."""
    with patch("homeassistant.components.surepetcare.switch.sleep") as mock:
        yield mock


def _pet(api_data: dict) -> dict:
    return next(p for p in api_data["pets"] if p["id"] == MOCK_PET["id"])


def _cat_flap(api_data: dict) -> dict:
    return next(d for d in api_data["devices"] if d["id"] == MOCK_CAT_FLAP["id"])


def _cat_flap_tags(api_data: dict) -> list[dict]:
    return _cat_flap(api_data)["tags"]


@pytest.fixture
def flap_reports(
    api_data: dict, freezer: FrozenDateTimeFactory, mock_sleep: AsyncMock
) -> Callable[[Iterable[int]], None]:
    """Set the profiles the API reports, one per update while a change is pending."""
    tag = next(t for t in _cat_flap_tags(api_data) if t["id"] == PET_TAG_ID)

    def _flap_reports(profiles: Iterable[int]) -> None:
        reports = iter(profiles)

        async def _report_next(delay: float) -> None:
            # Yield, so that another change could be sent while this one waits.
            await asyncio.sleep(0)
            freezer.tick(delay)
            tag["profile"] = next(reports)

        mock_sleep.side_effect = _report_next

    return _flap_reports


async def _call_switch(hass: HomeAssistant, service: SwitchService) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )


async def _scheduled_update(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_switch_created_per_pet_and_cat_flap(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Switches are created only for pet tags registered on a cat flap."""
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
    surepetcare: MagicMock,
    mock_sleep: AsyncMock,
    flap_reports: Callable[[Iterable[int]], None],
) -> None:
    """The new state is assumed until the API reports the new profile."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    flap_reports([2, 2, 3])
    await _call_switch(hass, SwitchService.TURN_ON)
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 3
    )
    assert mock_sleep.await_count == 3

    surepetcare.set_device_tag_profile.reset_mock()
    flap_reports([3, 2])
    await _call_switch(hass, SwitchService.TURN_OFF)
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 2
    )

    states = [event.data["new_state"] for event in events]
    assert [
        (state.state, ATTR_ASSUMED_STATE in state.attributes)
        for state in states
        if state.entity_id == ENTITY_ID
    ] == [(STATE_ON, True), (STATE_ON, False), (STATE_OFF, True), (STATE_OFF, False)]


async def test_changes_are_sent_one_at_a_time(
    hass: HomeAssistant,
    surepetcare: MagicMock,
    mock_sleep: AsyncMock,
    flap_reports: Callable[[Iterable[int]], None],
) -> None:
    """A second change is sent only after the flap has confirmed the first."""
    flap_reports([2, 3, 3, 2])
    calls = MagicMock()
    calls.attach_mock(surepetcare.set_device_tag_profile, "send")
    calls.attach_mock(mock_sleep, "wait")

    await asyncio.gather(
        _call_switch(hass, SwitchService.TURN_ON),
        _call_switch(hass, SwitchService.TURN_OFF),
    )

    assert calls.mock_calls == [
        call.send(MOCK_CAT_FLAP["id"], PET_TAG_ID, 3),
        call.wait(CONFIRM_INTERVAL),
        call.wait(CONFIRM_INTERVAL),
        call.send(MOCK_CAT_FLAP["id"], PET_TAG_ID, 2),
        call.wait(CONFIRM_INTERVAL),
        call.wait(CONFIRM_INTERVAL),
    ]
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_turn_on_without_answer(
    hass: HomeAssistant,
    surepetcare: MagicMock,
    flap_reports: Callable[[Iterable[int]], None],
) -> None:
    """A change whose request got no answer succeeds if the flap confirms it."""
    surepetcare.set_device_tag_profile.side_effect = SurePetcareConnectionError
    flap_reports([2, 3])

    await _call_switch(hass, SwitchService.TURN_ON)
    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(None, "indoor_mode_not_confirmed", id="answered"),
        pytest.param(
            SurePetcareConnectionError, "indoor_mode_no_answer", id="no_answer"
        ),
    ],
)
async def test_turn_on_not_confirmed(
    hass: HomeAssistant,
    surepetcare: MagicMock,
    mock_sleep: AsyncMock,
    flap_reports: Callable[[Iterable[int]], None],
    error: type[Exception] | None,
    translation_key: str,
) -> None:
    """Without a confirmation the switch returns to the state the API reports."""
    surepetcare.set_device_tag_profile.side_effect = error
    flap_reports(repeat(2))

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call_switch(hass, SwitchService.TURN_ON)
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"pet_name": "Pet"}
    assert mock_sleep.await_count == CONFIRM_TIMEOUT / CONFIRM_INTERVAL
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_failed_update_does_not_confirm(
    hass: HomeAssistant,
    surepetcare: MagicMock,
    flap_reports: Callable[[Iterable[int]], None],
) -> None:
    """A change to the last known state is not confirmed while the API is down."""
    flap_reports(repeat(2))
    surepetcare.call = AsyncMock(side_effect=SurePetcareConnectionError)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call_switch(hass, SwitchService.TURN_OFF)
    assert exc_info.value.translation_key == "indoor_mode_not_confirmed"
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_tag_removed_while_changes_are_pending(
    hass: HomeAssistant,
    surepetcare: MagicMock,
    api_data: dict,
    flap_reports: Callable[[Iterable[int]], None],
) -> None:
    """Without a tag a sent change is not confirmed and a queued one is not sent."""

    def _remove_tag() -> Generator[int]:
        del _pet(api_data)["tag_id"]
        yield from repeat(2)

    flap_reports(_remove_tag())

    results = await asyncio.gather(
        _call_switch(hass, SwitchService.TURN_OFF),
        _call_switch(hass, SwitchService.TURN_ON),
        return_exceptions=True,
    )

    assert [error.translation_key for error in results] == [
        "indoor_mode_not_confirmed",
        "indoor_mode_unavailable",
    ]
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], PET_TAG_ID, 2
    )


async def test_new_tag_does_not_confirm(
    hass: HomeAssistant,
    api_data: dict,
    flap_reports: Callable[[Iterable[int]], None],
) -> None:
    """A change is not confirmed by the profile of a tag the pet got afterwards."""

    def _replace_tag() -> Generator[int]:
        new_tag_id = PET_TAG_ID + 1
        _cat_flap_tags(api_data).append({"id": new_tag_id, "index": 3, "profile": 3})
        _pet(api_data)["tag_id"] = new_tag_id
        yield from repeat(2)

    flap_reports(_replace_tag())

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call_switch(hass, SwitchService.TURN_ON)
    assert exc_info.value.translation_key == "indoor_mode_not_confirmed"


@pytest.mark.parametrize("service", [SwitchService.TURN_ON, SwitchService.TURN_OFF])
async def test_slow_update_does_not_extend_the_wait(
    hass: HomeAssistant,
    surepetcare: MagicMock,
    freezer: FrozenDateTimeFactory,
    api_data: dict,
    flap_reports: Callable[[Iterable[int]], None],
    service: SwitchService,
) -> None:
    """The action fails on time during a slow update, which still finishes."""
    flap_reports(repeat(2))
    answer = asyncio.Event()
    fetch = surepetcare.call

    async def _slow_fetch(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        freezer.tick(CONFIRM_TIMEOUT)
        await answer.wait()
        return await fetch(*args, **kwargs)

    surepetcare.call = _slow_fetch

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call_switch(hass, service)
    assert exc_info.value.translation_key == "indoor_mode_not_confirmed"
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    _cat_flap_tags(api_data)[0]["profile"] = 3
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_turn_on_error(hass: HomeAssistant, surepetcare: MagicMock) -> None:
    """An API error is raised to the caller and the state is kept."""
    surepetcare.set_device_tag_profile.side_effect = SurePetcareError("boom")

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call_switch(hass, SwitchService.TURN_ON)
    assert exc_info.value.translation_key == "set_indoor_mode_failed"
    assert exc_info.value.translation_placeholders == {"pet_name": "Pet"}
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"tags": []}, id="tag_removed"),
        pytest.param({"tags": None}, id="no_tags"),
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
    await _scheduled_update(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    flap.update(original)
    await _scheduled_update(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_follows_new_pet_tag(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    api_data: dict,
    surepetcare: MagicMock,
    mock_sleep: AsyncMock,
) -> None:
    """The switch follows the pet to a new tag, and goes unavailable without one."""
    new_tag_id = PET_TAG_ID + 1
    new_tag = {"id": new_tag_id, "index": 3, "profile": 3}
    _pet(api_data)["tag_id"] = new_tag_id
    _cat_flap_tags(api_data).append(new_tag)

    await _scheduled_update(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    mock_sleep.side_effect = lambda _: new_tag.update(profile=2)
    await _call_switch(hass, SwitchService.TURN_OFF)
    surepetcare.set_device_tag_profile.assert_awaited_once_with(
        MOCK_CAT_FLAP["id"], new_tag_id, 2
    )

    del _pet(api_data)["tag_id"]
    await _scheduled_update(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
