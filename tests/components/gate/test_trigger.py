"""Test gate trigger."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    TriggerStateDescription,
    assert_trigger_behavior_all,
    assert_trigger_behavior_each,
    assert_trigger_behavior_first,
    assert_trigger_options_supported,
    assert_triggers_target_support,
    parametrize_target_entities,
    parametrize_trigger_states,
    target_entities,
)

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntityStateAttribute,
    CoverState,
)
from homeassistant.components.gate.trigger import TRIGGERS
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant


@pytest.fixture
async def target_covers(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple cover entities associated with different targets."""
    return await target_entities(hass, "cover")


_TRIGGER_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "opened": TargetSupport.STANDARD,
    "closed": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("trigger_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("gate.closed", {}, True, True),
        ("gate.opened", {}, True, True),
    ],
)
async def test_gate_trigger_options_validation(
    hass: HomeAssistant,
    trigger_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that gate triggers support the expected options."""
    await assert_trigger_options_supported(
        hass,
        trigger_key,
        base_options,
        supports_behavior=supports_behavior,
        supports_duration=supports_duration,
    )


def test_trigger_target_support() -> None:
    """Certify the trigger registry matches its declared target support."""
    assert_triggers_target_support(TRIGGERS, _TRIGGER_TARGET_SUPPORT)


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("cover"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="gate.opened",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            extra_invalid_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                (CoverState.OPEN, {}),
            ],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="gate.closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            extra_invalid_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                (CoverState.OPEN, {}),
            ],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_gate_trigger_cover_behavior_each(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test gate trigger fires for cover entities with device_class gate."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_covers,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("cover"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="gate.opened",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            extra_invalid_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                (CoverState.OPEN, {}),
            ],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="gate.closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            extra_invalid_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                (CoverState.OPEN, {}),
            ],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_gate_trigger_cover_behavior_first(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test gate trigger fires on the first cover state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_covers,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("cover"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="gate.opened",
            target_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            other_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            extra_invalid_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                (CoverState.OPEN, {}),
            ],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="gate.closed",
            target_states=[
                (CoverState.CLOSED, {CoverEntityStateAttribute.IS_CLOSED: True}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: True}),
            ],
            other_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.OPENING, {CoverEntityStateAttribute.IS_CLOSED: False}),
                (CoverState.CLOSING, {CoverEntityStateAttribute.IS_CLOSED: False}),
            ],
            extra_invalid_states=[
                (CoverState.OPEN, {CoverEntityStateAttribute.IS_CLOSED: None}),
                (CoverState.OPEN, {}),
            ],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.GATE
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_gate_trigger_cover_behavior_all(
    hass: HomeAssistant,
    target_covers: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test gate trigger fires when all covers have changed state."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_covers,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )
