"""Test update triggers."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.update import DOMAIN
from homeassistant.components.update.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory


class TestUpdateTriggers(EntityTriggerTests):
    """Test the update triggers."""

    TRIGGERS = TRIGGERS
    ENTITY_CATEGORY = EntityCategory.CONFIG
    TARGET_SUPPORT = {
        "became_available": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("update.became_available", {}, True, True),
    ]
    TRIGGER_STATES = {
        DOMAIN: [
            *parametrize_trigger_states(
                trigger="update.became_available",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
            ),
        ],
    }
