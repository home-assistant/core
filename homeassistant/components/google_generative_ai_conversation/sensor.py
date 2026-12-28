"""Sensor platform for Google Generative AI Conversation."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoogleGenerativeAIConfigEntry
from .const import SIGNAL_USAGE
from .entity import TokenUsage, get_device_info

PARALLEL_UPDATES = 0

USAGE_SUBENTRY_TYPES = ("ai_task_data", "conversation", "live", "stt", "tts")


@dataclass(frozen=True, kw_only=True)
class GoogleGenerativeAIUsageSensorEntityDescription(SensorEntityDescription):
    """Describes a Google Generative AI token usage sensor."""

    value_fn: Callable[[TokenUsage], int]


SENSORS: tuple[GoogleGenerativeAIUsageSensorEntityDescription, ...] = (
    GoogleGenerativeAIUsageSensorEntityDescription(
        key="input_tokens",
        translation_key="input_tokens",
        value_fn=lambda usage: usage.input_tokens,
    ),
    GoogleGenerativeAIUsageSensorEntityDescription(
        key="cached_input_tokens",
        translation_key="cached_input_tokens",
        value_fn=lambda usage: usage.cached_input_tokens,
    ),
    GoogleGenerativeAIUsageSensorEntityDescription(
        key="output_tokens",
        translation_key="output_tokens",
        value_fn=lambda usage: usage.output_tokens,
    ),
    GoogleGenerativeAIUsageSensorEntityDescription(
        key="thought_tokens",
        translation_key="thought_tokens",
        value_fn=lambda usage: usage.thought_tokens,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GoogleGenerativeAIConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up token usage sensors for Google Generative AI subentries."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type not in USAGE_SUBENTRY_TYPES:
            continue
        async_add_entities(
            (
                GoogleGenerativeAIUsageSensor(subentry, description)
                for description in SENSORS
            ),
            config_subentry_id=subentry.subentry_id,
        )


class GoogleGenerativeAIUsageSensor(RestoreSensor):
    """Cumulative token counter for a Google Generative AI subentry."""

    entity_description: GoogleGenerativeAIUsageSensorEntityDescription

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_value: int = 0

    def __init__(
        self,
        subentry: ConfigSubentry,
        description: GoogleGenerativeAIUsageSensorEntityDescription,
    ) -> None:
        """Initialize the usage sensor."""
        self.entity_description = description
        self._subentry_id = subentry.subentry_id
        self._attr_unique_id = f"{subentry.subentry_id}_{description.key}"
        self._attr_device_info = get_device_info(subentry)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the previous token count and subscribe to usage updates."""
        await super().async_added_to_hass()
        if (
            last_data := await self.async_get_last_sensor_data()
        ) is not None and isinstance(last_data.native_value, int | float):
            self._attr_native_value = int(last_data.native_value)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_USAGE.format(self._subentry_id),
                self._async_handle_usage,
            )
        )

    @callback
    def _async_handle_usage(self, usage: TokenUsage) -> None:
        """Add the tokens from a response to the running total."""
        if (delta := self.entity_description.value_fn(usage)) > 0:
            self._attr_native_value += delta
            self.async_write_ha_state()
