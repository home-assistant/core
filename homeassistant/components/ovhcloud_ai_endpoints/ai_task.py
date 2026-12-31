"""AI Task support for OVHcloud AI Endpoints."""

from json import JSONDecodeError
from typing import override

from homeassistant.components import ai_task, conversation
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.json import JsonValueType, json_loads

from . import OVHcloudAIEndpointsConfigEntry
from .const import DOMAIN
from .entity import OVHcloudAIEndpointsEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OVHcloudAIEndpointsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AI Task entities."""
    for subentry in config_entry.get_subentries_of_type("ai_task_data"):
        async_add_entities(
            [OVHcloudAIEndpointsAITaskEntity(config_entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class OVHcloudAIEndpointsAITaskEntity(
    ai_task.AITaskEntity,
    OVHcloudAIEndpointsEntity,
):
    """OVHcloud AI Endpoints AI Task entity."""

    _attr_name = None
    _attr_supported_features = ai_task.AITaskEntityFeature.GENERATE_DATA

    @override
    async def _async_generate_data(
        self,
        task: ai_task.GenDataTask,
        chat_log: conversation.ChatLog,
    ) -> ai_task.GenDataTaskResult:
        """Handle a generate data task."""
        await self._async_handle_chat_log(chat_log, task.name, task.structure)

        if not isinstance(chat_log.content[-1], conversation.AssistantContent):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="response_not_found"
            )

        text = chat_log.content[-1].content or ""
        data: JsonValueType = text
        if task.structure:
            try:
                data = json_loads(text)
            except JSONDecodeError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="json_parse_error"
                ) from err

        return ai_task.GenDataTaskResult(
            conversation_id=chat_log.conversation_id,
            data=data,
        )
