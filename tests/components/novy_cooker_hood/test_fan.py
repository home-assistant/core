"""Tests for the Novy Hood fan platform."""

from unittest.mock import AsyncMock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache
from pytest_homeassistant.components.radio_frequency.common import (
    MockRadioFrequencyEntity,
)

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute, TargetKey
from homeassistant.core import Context, HomeAssistant, State

ENTITY_ID = "fan.novy_cooker_hood"


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_turn_on_calibrates_to_level_1(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """Default turn_on sends 4 minus + 1 plus and lands at 25%."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[EntityStateAttribute.ASSUMED_STATE] is True

    context = Context()
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        context=context,
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 25
    assert len(mock_rf_entity.send_command_calls) == 5
    assert all(c.context is context for c in mock_rf_entity.send_command_calls)


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_turn_on_with_percentage_calibrates_to_level(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """turn_on with percentage targets the matching level via calibration."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 50},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50
    assert len(mock_rf_entity.send_command_calls) == 6


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_set_percentage_zero_turns_off(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """set_percentage(0) turns the fan off via the calibration sequence."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 0},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 0
    assert len(mock_rf_entity.send_command_calls) == 4


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_turn_off_sends_four_minuses(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """turn_off sends 4 minus presses."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 0
    assert len(mock_rf_entity.send_command_calls) == 4


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_set_percentage_calibrates(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """set_percentage(75) sends 4 minus + 3 plus and lands at level 3."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 75},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 75
    assert len(mock_rf_entity.send_command_calls) == 7


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_increase_speed_sends_single_plus(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """increase_speed sends one plus and bumps level by one (no recalibration)."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.INCREASE_SPEED,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 25
    assert len(mock_rf_entity.send_command_calls) == 1


async def test_increase_speed_clamps_at_max(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Pressing increase at level 4 still sends the RF press but clamps level."""
    mock_restore_cache(
        hass,
        [
            State(
                ENTITY_ID,
                STATE_ON,
                attributes={FanEntityStateAttribute.PERCENTAGE: 100},
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.INCREASE_SPEED,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 100
    assert len(mock_rf_entity.send_command_calls) == 1


async def test_decrease_speed_sends_single_minus(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
    mock_config_entry: MockConfigEntry,
) -> None:
    """decrease_speed sends one minus and drops level by one."""
    mock_restore_cache(
        hass,
        [
            State(
                ENTITY_ID, STATE_ON, attributes={FanEntityStateAttribute.PERCENTAGE: 50}
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.DECREASE_SPEED,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 25
    assert len(mock_rf_entity.send_command_calls) == 1


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_increase_speed_with_step_sends_n_presses(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """increase_speed with percentage_step sends N plus presses (no recalibration)."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.INCREASE_SPEED,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE_STEP: 50},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50
    assert len(mock_rf_entity.send_command_calls) == 2


async def test_decrease_speed_with_step_sends_n_presses(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
    mock_config_entry: MockConfigEntry,
) -> None:
    """decrease_speed with percentage_step sends N minus presses (no recalibration)."""
    mock_restore_cache(
        hass,
        [
            State(
                ENTITY_ID,
                STATE_ON,
                attributes={FanEntityStateAttribute.PERCENTAGE: 100},
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.DECREASE_SPEED,
        {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE_STEP: 50},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50
    assert len(mock_rf_entity.send_command_calls) == 2


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_decrease_speed_clamps_at_off(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """decrease_speed at level 0 still sends one minus but level stays at 0."""
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.DECREASE_SPEED,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert len(mock_rf_entity.send_command_calls) == 1


@pytest.mark.usefixtures("init_novy_cooker_hood")
async def test_set_percentage_sleeps_between_presses(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> None:
    """A delay is awaited between every RF press, including between sequences."""
    delay = 0.5
    with (
        patch("homeassistant.components.novy_cooker_hood.fan._COMMAND_DELAY", delay),
        patch(
            "homeassistant.components.novy_cooker_hood.fan.asyncio.sleep",
            new_callable=AsyncMock,
        ) as mock_sleep,
    ):
        await hass.services.async_call(
            FAN_DOMAIN,
            FanService.SET_PERCENTAGE,
            {TargetKey.ENTITY_ID: ENTITY_ID, FanServiceArgument.PERCENTAGE: 75},
            blocking=True,
        )

    assert len(mock_rf_entity.send_command_calls) == 7
    assert mock_sleep.await_args_list == [call(delay)] * 6


async def test_restore_state(
    hass: HomeAssistant,
    mock_rf_entity: MockRadioFrequencyEntity,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The fan restores its previous percentage without sending commands."""
    mock_restore_cache(
        hass,
        [
            State(
                ENTITY_ID, STATE_ON, attributes={FanEntityStateAttribute.PERCENTAGE: 50}
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 50
    assert mock_rf_entity.send_command_calls == []
