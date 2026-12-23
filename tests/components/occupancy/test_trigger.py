"""Test occupancy trigger."""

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

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.occupancy.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute
from homeassistant.core import HomeAssistant


@pytest.fixture
async def target_binary_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple binary sensor entities associated with different targets."""
    return await target_entities(hass, "binary_sensor")


_TRIGGER_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "detected": TargetSupport.STANDARD,
    "cleared": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("trigger_key", "base_options", "supports_behavior", "supports_duration"),
    [
        ("occupancy.detected", {}, True, True),
        ("occupancy.cleared", {}, True, True),
    ],
)
async def test_occupancy_trigger_options_validation(
    hass: HomeAssistant,
    trigger_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that occupancy triggers support the expected options."""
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
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="occupancy.detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="occupancy.cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_occupancy_trigger_binary_sensor_behavior_each(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test occupancy trigger fires for occupancy binary_sensors."""
    await assert_trigger_behavior_each(
        hass,
        target_entities=target_binary_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="occupancy.detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="occupancy.cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_occupancy_trigger_binary_sensor_behavior_first(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test occupancy trigger fires on the first binary_sensor state change."""
    await assert_trigger_behavior_first(
        hass,
        target_entities=target_binary_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("trigger_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("trigger", "trigger_options", "states"),
    [
        *parametrize_trigger_states(
            trigger="occupancy.detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
            },
            trigger_from_none=False,
        ),
        *parametrize_trigger_states(
            trigger="occupancy.cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY
            },
            trigger_from_none=False,
        ),
    ],
)
async def test_occupancy_trigger_binary_sensor_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    trigger_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    trigger: str,
    trigger_options: dict[str, Any],
    states: list[TriggerStateDescription],
) -> None:
    """Test occupancy trigger fires when all binary_sensors have changed state."""
    await assert_trigger_behavior_all(
        hass,
        target_entities=target_binary_sensors,
        trigger_target_config=trigger_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        trigger=trigger,
        trigger_options=trigger_options,
        states=states,
    )
