"""Issue repair flow for Anthropic."""

from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

import anthropic
import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import SelectOptionDict, SelectSelector

from .const import CONF_CHAT_MODEL, DOMAIN
from .coordinator import model_alias
from .model_options import reconcile_model_options

if TYPE_CHECKING:
    from .coordinator import AnthropicConfigEntry, AnthropicCoordinator


class ModelDeprecatedRepairFlow(RepairsFlow):
    """Handler for an issue fixing flow."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow."""
        super().__init__()
        self._entry_id = entry_id
        self._subentry_iter: Iterator[str] | None = None
        self._current_subentry_id: str | None = None
        self._coordinator: AnthropicCoordinator | None = None
        self._replacement_models: list[anthropic.types.ModelInfo] | None = None

    async def async_step_init(
        self, user_input: dict[str, str] | None
    ) -> RepairsFlowResult:
        """Handle the steps of a fix flow."""
        entry: AnthropicConfigEntry | None = self.hass.config_entries.async_get_entry(
            self._entry_id
        )
        if entry is None:
            if self._current_subentry_id is not None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="subentry_not_found"
                )
            return self.async_create_entry(data={})

        if entry.state is ConfigEntryState.LOADED:
            # Saving a replacement can unload the entry between repair steps.
            self._coordinator = entry.runtime_data
        elif self._coordinator is None:
            return self.async_abort(reason="entry_not_loaded")

        coordinator = self._coordinator
        if user_input and user_input.get(CONF_CHAT_MODEL):
            errors = {}
            description_placeholders = (
                self.cur_step["description_placeholders"] if self.cur_step else None
            ) or {}
            try:
                if not await self._async_update_current_subentry(
                    entry, coordinator.client, user_input
                ):
                    errors[CONF_CHAT_MODEL] = "model_not_active"
            except anthropic.AnthropicError as err:
                if self.cur_step is None:
                    raise
                errors[CONF_CHAT_MODEL] = "api_error"
                description_placeholders = {
                    **description_placeholders,
                    "message": err.message
                    if isinstance(err, anthropic.APIError)
                    else str(err),
                }
            if errors:
                assert self.cur_step is not None
                return self.async_show_form(
                    step_id=self.cur_step["step_id"],
                    data_schema=self.add_suggested_values_to_schema(
                        cast(probatio.Schema, self.cur_step["data_schema"]), user_input
                    ),
                    errors=errors,
                    description_placeholders=description_placeholders,
                )

        target = self._next_target(entry, coordinator)
        if target is None:
            return self.async_create_entry(data={})

        subentry, model_info = target
        if self._replacement_models is None:
            try:
                result = await coordinator.client.models.list(timeout=10.0)
                self._replacement_models = [model async for model in result]
            except anthropic.AnthropicError:
                self._replacement_models = []
        active_models = [
            model for model in self._replacement_models if model.lifecycle == "active"
        ]
        model_list: list[SelectOptionDict] = [
            {"label": model.display_name, "value": model.id} for model in active_models
        ]

        suggested_model = next(
            (
                model.id
                for model in active_models
                if model_info.line is not None and model.line == model_info.line
            ),
            probatio.UNDEFINED,
        )

        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_CHAT_MODEL,
                    default=suggested_model,
                ): SelectSelector({"options": model_list, "custom_value": True}),
            }
        )

        return self.async_show_form(
            step_id="retired" if model_info.lifecycle == "retired" else "init",
            data_schema=schema,
            description_placeholders={
                "entry_name": entry.title,
                "model": model_info.id,
                "subentry_name": subentry.title,
                "subentry_type": self._format_subentry_type(subentry.subentry_type),
                "deprecation_date": model_info.deprecated_at.date().isoformat()
                if model_info.deprecated_at
                else "—",
                "retirement_date": model_info.retires_at.date().isoformat()
                if model_info.retires_at
                else "—",
            },
        )

    async def async_step_retired(
        self, user_input: dict[str, str] | None
    ) -> RepairsFlowResult:
        """Replace a retired model."""
        return await self.async_step_init(user_input)

    def _next_target(
        self, entry: AnthropicConfigEntry, coordinator: AnthropicCoordinator
    ) -> tuple[ConfigSubentry, anthropic.types.ModelInfo] | None:
        """Return the next deprecated subentry target."""
        if self._subentry_iter is None:
            self._subentry_iter = iter(entry.subentries)

        for subentry_id in self._subentry_iter:
            subentry = entry.subentries.get(subentry_id)
            if subentry is None:
                continue

            model = subentry.data.get(CONF_CHAT_MODEL)
            if not model:
                continue
            model_info, found = coordinator.get_model_info(model)
            if not found or model_info.lifecycle not in ("deprecated", "retired"):
                continue

            self._current_subentry_id = subentry_id
            return subentry, model_info
        return None

    async def _async_update_current_subentry(
        self,
        entry: AnthropicConfigEntry,
        client: anthropic.AsyncAnthropic,
        user_input: dict[str, str],
    ) -> bool:
        """Update the subentry if the replacement model is active."""
        if (
            self._current_subentry_id is None
            or (subentry := entry.subentries.get(self._current_subentry_id)) is None
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="subentry_not_found"
            )

        model_id = user_input[CONF_CHAT_MODEL]
        updated_data = {
            **subentry.data,
            CONF_CHAT_MODEL: model_id,
        }
        models = self._replacement_models or []
        model_info = next((model for model in models if model.id == model_id), None)
        if model_info is None:
            alias = model_alias(model_id)
            model_info = next(
                (model for model in models if model_alias(model.id) == alias), None
            )
        if model_info is None:
            model_info = await client.models.retrieve(model_id, timeout=10.0)
        if model_info.lifecycle != "active":
            return False
        reconcile_model_options(updated_data, model_info)

        self.hass.config_entries.async_update_subentry(
            entry,
            subentry,
            data=updated_data,
        )
        return True

    def _format_subentry_type(self, subentry_type: str) -> str:
        """Return a user-friendly subentry type label."""
        if subentry_type == "conversation":
            return "Conversation agent"
        if subentry_type in ("ai_task", "ai_task_data"):
            return "AI task"
        return subentry_type


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create flow."""
    if issue_id.startswith("model_deprecated_") and data is not None:
        return ModelDeprecatedRepairFlow(cast(str, data["entry_id"]))
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="unknown_issue_id"
    )
