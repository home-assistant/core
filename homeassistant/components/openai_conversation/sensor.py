"""Sensor platform for OpenAI."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from openai.types.responses import ResponseUsage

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

from . import OpenAIConfigEntry
from .const import SIGNAL_USAGE
from .entity import get_device_info

PARALLEL_UPDATES = 0

# The subentry types whose requests go through the Responses API
USAGE_SUBENTRY_TYPES = ("ai_task_data", "conversation")


@dataclass(frozen=True, kw_only=True)
class OpenAIUsageSensorEntityDescription(SensorEntityDescription):
    """Describes an OpenAI token usage sensor."""

    value_fn: Callable[[ResponseUsage], int]


SENSORS: tuple[OpenAIUsageSensorEntityDescription, ...] = (
    OpenAIUsageSensorEntityDescription(
        key="input_tokens",
        translation_key="input_tokens",
        value_fn=lambda usage: usage.input_tokens,
    ),
    OpenAIUsageSensorEntityDescription(
        key="cached_input_tokens",
        translation_key="cached_input_tokens",
        value_fn=lambda usage: usage.input_tokens_details.cached_tokens,
    ),
    OpenAIUsageSensorEntityDescription(
        key="cache_write_input_tokens",
        translation_key="cache_write_input_tokens",
        value_fn=lambda usage: usage.input_tokens_details.cache_write_tokens,
    ),
    OpenAIUsageSensorEntityDescription(
        key="output_tokens",
        translation_key="output_tokens",
        value_fn=lambda usage: usage.output_tokens,
    ),
    OpenAIUsageSensorEntityDescription(
        key="reasoning_tokens",
        translation_key="reasoning_tokens",
        value_fn=lambda usage: usage.output_tokens_details.reasoning_tokens,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OpenAIConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the token usage sensors."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type not in USAGE_SUBENTRY_TYPES:
            continue

        async_add_entities(
            (OpenAIUsageSensor(subentry, description) for description in SENSORS),
            config_subentry_id=subentry.subentry_id,
        )


class OpenAIUsageSensor(RestoreSensor):
    """The tokens an OpenAI conversation agent or AI task has used."""

    entity_description: OpenAIUsageSensorEntityDescription

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_value: int = 0

    def __init__(
        self,
        subentry: ConfigSubentry,
        description: OpenAIUsageSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self._subentry_id = subentry.subentry_id
        self._attr_unique_id = f"{subentry.subentry_id}_{description.key}"
        self._attr_device_info = get_device_info(subentry)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the count and listen for the usage of new responses."""
        await super().async_added_to_hass()
        if (
            last_sensor_data := await self.async_get_last_sensor_data()
        ) is not None and isinstance(last_sensor_data.native_value, int):
            self._attr_native_value = last_sensor_data.native_value
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_USAGE.format(self._subentry_id),
                self._async_handle_usage,
            )
        )

    @callback
    def _async_handle_usage(self, usage: ResponseUsage) -> None:
        """Add the usage of a response to the count."""
        self._attr_native_value += self.entity_description.value_fn(usage)
        self.async_write_ha_state()
