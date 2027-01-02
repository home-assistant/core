"""Flows to create and change the helpers of a storage collection."""

from typing import Any, override

import probatio

from homeassistant import data_entry_flow
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    selector,
)
from homeassistant.helpers.collection import DATA_HELPER_COLLECTIONS
from homeassistant.helpers.llm import selector_serializer
from homeassistant.helpers.singleton import singleton


class HelperFlowContext(data_entry_flow.FlowContext, total=False):
    """Context of a helper flow."""

    item_id: str


type HelperFlowResult = data_entry_flow.FlowResult[HelperFlowContext, str]


class HelperFlow(data_entry_flow.FlowHandler[HelperFlowContext, HelperFlowResult, str]):
    """Create a helper, or change the one with the item ID of the context."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> HelperFlowResult:
        """Show the fields of the helper and save them."""
        helper = self.hass.data[DATA_HELPER_COLLECTIONS][self.handler]
        collection = helper.storage_collection
        item_id = self.context.get("item_id")
        if item_id is not None and item_id not in collection.data:
            return self.async_abort(reason="helper_not_found")

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                if item_id is None:
                    item = await collection.async_create_item(user_input)
                else:
                    item = await collection.async_update_item(item_id, user_input)
            except probatio.Invalid as err:
                errors["base"] = str(err)
            else:
                return self.async_create_entry(
                    title=item[CONF_NAME],
                    data={
                        CONF_ENTITY_ID: er.async_get(self.hass).async_get_entity_id(
                            self.handler, self.handler, item[CONF_ID]
                        )
                    },
                )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(helper.fields),
                None if item_id is None else collection.data[item_id],
            ),
            errors=errors,
        )


class HelperFlowManager(
    data_entry_flow.FlowManager[HelperFlowContext, HelperFlowResult, str]
):
    """Manage the helper flows. The handler is the domain of the helper."""

    @override
    async def async_create_flow(
        self,
        handler_key: str,
        *,
        context: HelperFlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> HelperFlow:
        """Create a helper flow."""
        return HelperFlow()

    @override
    async def async_finish_flow(
        self,
        flow: data_entry_flow.FlowHandler[HelperFlowContext, HelperFlowResult, str],
        result: HelperFlowResult,
    ) -> HelperFlowResult:
        """Return the result, as the flow has saved the helper."""
        return result


@singleton("config_helper_flow_manager")
@callback
def async_get_flow_manager(hass: HomeAssistant) -> HelperFlowManager:
    """Return the manager of the helper flows."""
    return HelperFlowManager(hass)


@callback
def async_get_helper_item(hass: HomeAssistant, entity_id: str) -> tuple[str, str]:
    """Return the domain and item ID of a helper made in the UI."""
    entry = er.async_get(hass).async_get(entity_id)
    helpers = hass.data.get(DATA_HELPER_COLLECTIONS, {})
    if (
        entry is None
        or entry.platform != entry.domain
        or (helper := helpers.get(entry.domain)) is None
    ):
        raise HomeAssistantError(
            f"Entity '{entity_id}' cannot be configured by 'entity_id'. If it has a "
            "config entry, use its 'entry_id'."
        )
    if entry.unique_id not in helper.storage_collection.data:
        raise HomeAssistantError(
            f"Helper '{entity_id}' is defined in YAML and cannot be changed here."
        )
    return entry.domain, entry.unique_id


def helper_field_serializer(schema: Any) -> Any:
    """Serialize a helper field, as most have validators a form cannot describe."""
    if schema is cv.icon:
        return selector.IconSelector().serialize()
    if schema is cv.time_period:
        return selector.DurationSelector().serialize()
    return probatio.to_openapi(schema, custom_serializer=selector_serializer)
