"""Common tests for the entity triggers of an integration."""

from typing import Any, ClassVar

import pytest

from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.trigger import Trigger

from .common import (
    TargetSupport,
    TriggerStateDescription,
    assert_trigger_behavior_all,
    assert_trigger_behavior_each,
    assert_trigger_behavior_first,
    assert_trigger_options_supported,
    assert_triggers_target_support,
    parametrize_target_entities,
    target_entities,
)


class EntityTriggerTests:
    """Tests for the entity triggers of an integration.

    Subclass it as `Test<Integration>Triggers` in the integration's trigger tests
    and set the class variables.
    """

    TRIGGERS: ClassVar[dict[str, type[Trigger]]]
    TARGET_SUPPORT: ClassVar[dict[str, TargetSupport]]
    # Entity category of the created target entities
    ENTITY_CATEGORY: ClassVar[EntityCategory | None] = None
    # (trigger, base_options, supports_behavior, supports_duration)
    TRIGGER_OPTIONS: ClassVar[list[tuple[str, dict[str, Any], bool, bool]]]
    # Output of the parametrize_*_trigger_states helpers, by target entity domain
    TRIGGER_STATES: ClassVar[
        dict[str, list[tuple[str, dict[str, Any], list[TriggerStateDescription]]]]
    ]
    # Entity category of the target entities
    ENTITY_CATEGORY: ClassVar[EntityCategory | None] = None

    def pytest_generate_tests(self, metafunc: pytest.Metafunc) -> None:
        """Parametrize the tests from the class variables of the subclass."""
        match metafunc.function.__name__:
            case "test_trigger_options":
                metafunc.parametrize(
                    (
                        "trigger",
                        "base_options",
                        "supports_behavior",
                        "supports_duration",
                    ),
                    self.TRIGGER_OPTIONS,
                )
            case "test_trigger_behavior_each":
                self._parametrize_behavior(metafunc, behavior_only=False)
            case "test_trigger_behavior_first" | "test_trigger_behavior_all":
                self._parametrize_behavior(metafunc, behavior_only=True)

    def _parametrize_behavior(
        self, metafunc: pytest.Metafunc, *, behavior_only: bool
    ) -> None:
        """Parametrize a behavior test with the targets and states of each domain.

        With behavior_only, skip the triggers without the behavior option.
        """
        supports_behavior = {row[0]: row[2] for row in self.TRIGGER_OPTIONS}
        metafunc.parametrize(
            (
                "trigger",
                "trigger_options",
                "states",
                "target_domain",
                "trigger_target_config",
                "entity_id",
                "entities_in_target",
            ),
            [
                (trigger, trigger_options, states, domain, *target)
                for domain, trigger_states in self.TRIGGER_STATES.items()
                for target in parametrize_target_entities(domain)
                for trigger, trigger_options, states in trigger_states
                if supports_behavior[trigger] or not behavior_only
            ],
        )

    def test_trigger_target_support(self) -> None:
        """Certify the trigger registry matches its declared target support."""
        assert_triggers_target_support(self.TRIGGERS, self.TARGET_SUPPORT)

    async def test_trigger_options(
        self,
        hass: HomeAssistant,
        trigger: str,
        base_options: dict[str, Any],
        supports_behavior: bool,
        supports_duration: bool,
    ) -> None:
        """Test the triggers support the expected options."""
        await assert_trigger_options_supported(
            hass,
            trigger,
            base_options,
            supports_behavior=supports_behavior,
            supports_duration=supports_duration,
        )

    async def test_trigger_behavior_each(
        self,
        hass: HomeAssistant,
        trigger: str,
        trigger_options: dict[str, Any],
        states: list[TriggerStateDescription],
        target_domain: str,
        trigger_target_config: dict[str, Any],
        entity_id: str,
        entities_in_target: int,
    ) -> None:
        """Test the trigger fires each time a targeted entity changes state."""
        await assert_trigger_behavior_each(
            hass,
            target_entities=await target_entities(
                hass, target_domain, entity_category=self.ENTITY_CATEGORY
            ),
            trigger_target_config=trigger_target_config,
            entity_id=entity_id,
            entities_in_target=entities_in_target,
            trigger=trigger,
            trigger_options=trigger_options,
            states=states,
        )

    async def test_trigger_behavior_first(
        self,
        hass: HomeAssistant,
        trigger: str,
        trigger_options: dict[str, Any],
        states: list[TriggerStateDescription],
        target_domain: str,
        trigger_target_config: dict[str, Any],
        entity_id: str,
        entities_in_target: int,
    ) -> None:
        """Test the trigger fires when the first targeted entity changes state."""
        await assert_trigger_behavior_first(
            hass,
            target_entities=await target_entities(
                hass, target_domain, entity_category=self.ENTITY_CATEGORY
            ),
            trigger_target_config=trigger_target_config,
            entity_id=entity_id,
            entities_in_target=entities_in_target,
            trigger=trigger,
            trigger_options=trigger_options,
            states=states,
        )

    async def test_trigger_behavior_all(
        self,
        hass: HomeAssistant,
        trigger: str,
        trigger_options: dict[str, Any],
        states: list[TriggerStateDescription],
        target_domain: str,
        trigger_target_config: dict[str, Any],
        entity_id: str,
        entities_in_target: int,
    ) -> None:
        """Test the trigger fires when all targeted entities have changed state."""
        await assert_trigger_behavior_all(
            hass,
            target_entities=await target_entities(
                hass, target_domain, entity_category=self.ENTITY_CATEGORY
            ),
            trigger_target_config=trigger_target_config,
            entity_id=entity_id,
            entities_in_target=entities_in_target,
            trigger=trigger,
            trigger_options=trigger_options,
            states=states,
        )
