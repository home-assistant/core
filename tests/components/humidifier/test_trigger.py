"""Test humidifier trigger."""

from contextlib import AbstractContextManager, nullcontext as does_not_raise
from typing import Any

import probatio
import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.humidifier import HumidifierEntityStateAttribute
from homeassistant.components.humidifier.const import (
    HumidifierAction,
    HumidifierEntityFeature,
)
from homeassistant.components.humidifier.trigger import TRIGGERS
from homeassistant.const import (
    CONF_MODE,
    CONF_OPTIONS,
    CONF_TARGET,
    STATE_OFF,
    STATE_ON,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.trigger import async_validate_trigger_config


class TestHumidifierTriggers(EntityTriggerTests):
    """Test the humidifier triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "mode_changed": TargetSupport.STANDARD,
        "started_drying": TargetSupport.STANDARD,
        "started_humidifying": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
        "turned_on": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("humidifier.started_drying", {}, True, True),
        ("humidifier.started_humidifying", {}, True, True),
        ("humidifier.turned_on", {}, True, True),
        ("humidifier.turned_off", {}, True, True),
        ("humidifier.mode_changed", {"mode": ["normal"]}, True, True),
    ]
    TRIGGER_STATES = {
        "humidifier": [
            *parametrize_trigger_states(
                trigger="humidifier.turned_on",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
            ),
            *parametrize_trigger_states(
                trigger="humidifier.turned_off",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
            ),
            *parametrize_trigger_states(
                trigger="humidifier.started_drying",
                target_states=[
                    (
                        STATE_ON,
                        {
                            HumidifierEntityStateAttribute.ACTION: HumidifierAction.DRYING
                        },
                    )
                ],
                other_states=[
                    (
                        STATE_ON,
                        {HumidifierEntityStateAttribute.ACTION: HumidifierAction.IDLE},
                    )
                ],
            ),
            *parametrize_trigger_states(
                trigger="humidifier.started_humidifying",
                target_states=[
                    (
                        STATE_ON,
                        {
                            HumidifierEntityStateAttribute.ACTION: HumidifierAction.HUMIDIFYING
                        },
                    )
                ],
                other_states=[
                    (
                        STATE_ON,
                        {HumidifierEntityStateAttribute.ACTION: HumidifierAction.IDLE},
                    )
                ],
            ),
            *parametrize_trigger_states(
                trigger="humidifier.mode_changed",
                trigger_options={CONF_MODE: ["eco", "sleep"]},
                target_states=[
                    (STATE_ON, {HumidifierEntityStateAttribute.MODE: "eco"}),
                    (STATE_ON, {HumidifierEntityStateAttribute.MODE: "sleep"}),
                ],
                other_states=[
                    (STATE_ON, {HumidifierEntityStateAttribute.MODE: "normal"}),
                ],
                required_filter_attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: HumidifierEntityFeature.MODES
                },
                trigger_from_none=False,
            ),
        ],
    }


@pytest.mark.parametrize(
    ("trigger", "trigger_options", "expected_result"),
    [
        # Valid configurations
        (
            "humidifier.mode_changed",
            {CONF_MODE: ["eco", "sleep"]},
            does_not_raise(),
        ),
        (
            "humidifier.mode_changed",
            {CONF_MODE: "eco"},
            does_not_raise(),
        ),
        # Invalid configurations
        (
            "humidifier.mode_changed",
            # Empty mode list
            {CONF_MODE: []},
            pytest.raises(probatio.Invalid),
        ),
        (
            "humidifier.mode_changed",
            # Missing CONF_MODE
            {},
            pytest.raises(probatio.Invalid),
        ),
    ],
)
async def test_humidifier_mode_changed_trigger_validation(
    hass: HomeAssistant,
    trigger: str,
    trigger_options: dict[str, Any],
    expected_result: AbstractContextManager,
) -> None:
    """Test humidifier mode_changed trigger config validation."""
    with expected_result:
        await async_validate_trigger_config(
            hass,
            [
                {
                    "platform": trigger,
                    CONF_TARGET: {TargetKey.ENTITY_ID: "humidifier.test"},
                    CONF_OPTIONS: trigger_options,
                }
            ],
        )
