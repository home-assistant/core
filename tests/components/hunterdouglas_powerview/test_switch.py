"""Test the Hunter Douglas PowerView switch platform."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.hunterdouglas_powerview.const import DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType

from .const import MOCK_MAC, MOCK_SERIAL


@pytest.mark.usefixtures("mock_hunterdouglas_hub")
@pytest.mark.parametrize(
    ("api_version", "expected_quantity"),
    [
        pytest.param(1, 12, id="generation-1"),
        pytest.param(2, 12, id="generation-2"),
        pytest.param(3, 0, id="generation-3-unsupported"),
    ],
)
async def test_switch_quantity(
    hass: HomeAssistant,
    api_version: int,
    expected_quantity: int,
) -> None:
    """Test that schedule switches are created."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "1.2.3.4"}, unique_id=MOCK_MAC)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids_count(SWITCH_DOMAIN) == expected_quantity


@pytest.mark.usefixtures("mock_hunterdouglas_hub")
@pytest.mark.parametrize("api_version", [1, 2])
async def test_switch_state(
    hass: HomeAssistant,
    api_version: int,
) -> None:
    """Test all schedule switch states reflect their enabled fields."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "1.2.3.4"}, unique_id=MOCK_MAC)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    switches = [
        state
        for entity_id in hass.states.async_entity_ids(SWITCH_DOMAIN)
        if (state := hass.states.get(entity_id)) is not None
    ]

    assert sum(state.state == STATE_OFF for state in switches) == 11
    assert sum(state.state == STATE_ON for state in switches) == 1


@pytest.mark.usefixtures("mock_hunterdouglas_hub")
@pytest.mark.parametrize("api_version", [1, 2])
@pytest.mark.parametrize(
    ("schedule_id", "service", "before", "after"),
    [
        pytest.param(38971, SwitchService.TURN_ON, STATE_OFF, STATE_ON, id="enable"),
        pytest.param(37484, SwitchService.TURN_OFF, STATE_ON, STATE_OFF, id="disable"),
    ],
)
async def test_switch_action(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    api_version: int,
    schedule_id: int,
    service: SwitchService,
    automation_json: JsonObjectType,
    before: str,
    after: str,
) -> None:
    """Test that services write the enabled state to the hub and Home Assistant."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{schedule_id}"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == before

    schedule = next(
        item
        for item in automation_json["scheduledEventData"]
        if item["id"] == schedule_id
    )
    schedule_index = automation_json["scheduledEventData"].index(schedule)
    schedule = {**schedule, "hour": 9}
    automation_json["scheduledEventData"][schedule_index] = schedule

    with patch("aiopvapi.helpers.aiorequest.AioRequest.put") as mock_put:
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
        )

    mock_put.assert_awaited_once()
    path, data = mock_put.call_args.args
    assert path.endswith(f"/scheduledevents/{schedule_id}")
    assert data["scheduledEvent"] == {**schedule, "enabled": after == STATE_ON}
    assert hass.states.get(entity_id).state == after


@pytest.mark.usefixtures("mock_hunterdouglas_hub")
@pytest.mark.parametrize("api_version", [1, 2])
async def test_switch_action_missing_scene(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    api_version: int,
    automation_json: JsonObjectType,
) -> None:
    """Test that a schedule reassigned to a missing scene is not written."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{38971}"
    )
    assert entity_id is not None
    schedules = automation_json["scheduledEventData"]
    index = next(index for index, item in enumerate(schedules) if item["id"] == 38971)
    schedules[index] = {**schedules[index], "sceneId": 65000}

    with (
        patch("aiopvapi.helpers.aiorequest.AioRequest.put") as mock_put,
        pytest.raises(
            HomeAssistantError,
            match="The scene for the PowerView schedule is no longer available",
        ),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    mock_put.assert_not_called()
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.usefixtures("mock_hunterdouglas_hub")
@pytest.mark.parametrize("api_version", [1, 2])
async def test_switch_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    api_version: int,
    automation_json: JsonObjectType,
    scene_json: JsonObjectType,
) -> None:
    """Test that scheduled polling picks up changes made on the hub."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{MOCK_SERIAL}_{38971}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.name.endswith("Open Bed 3 on Weekdays at 7:00 AM")

    schedule = next(
        item for item in automation_json["scheduledEventData"] if item["id"] == 38971
    )
    scene = next(
        item for item in scene_json["sceneData"] if item["id"] == schedule["sceneId"]
    )
    scene["name_unicode"] = "Open Guest Room"
    schedule.update(enabled=True, hour=8, daySaturday=True, daySunday=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1, seconds=1))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.name.endswith("Open Guest Room Every Day at 8:00 AM")

    new_scene_id = 65000
    scene_json["sceneIds"].append(new_scene_id)
    scene_json["sceneData"].append(
        {**scene, "id": new_scene_id, "name_unicode": "Open Study"}
    )
    schedule["sceneId"] = new_scene_id
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2, seconds=2))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name.endswith("Open Study Every Day at 8:00 AM")
