"""Select entities for a pipeline."""

from collections.abc import Iterable
from dataclasses import replace
from typing import override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import collection, entity_registry as er, restore_state

from .const import OPTION_PREFERRED
from .runtime import KEY_ASSIST_PIPELINE, AssistDevice
from .vad import VadSensitivity


def indexed_select_key(key: str, index: int) -> str:
    """Return the entity description key of the index-th select named key."""
    return key if index == 0 else f"{key}_{index + 1}"


@callback
def _pipeline_id_by_name(hass: HomeAssistant, name: str) -> str | None:
    """Return the ID of the pipeline with this name."""
    pipeline_store = hass.data[KEY_ASSIST_PIPELINE].pipeline_store
    return next(
        (item.id for item in pipeline_store.async_items() if item.name == name),
        None,
    )


@callback
def get_chosen_pipeline(
    hass: HomeAssistant, domain: str, unique_id_prefix: str
) -> str | None:
    """Get the chosen pipeline for a domain."""
    ent_reg = er.async_get(hass)
    pipeline_entity_id = ent_reg.async_get_entity_id(
        Platform.SELECT, domain, f"{unique_id_prefix}-pipeline"
    )
    if pipeline_entity_id is None:
        return None

    state = hass.states.get(pipeline_entity_id)
    if state is None or state.state == OPTION_PREFERRED:
        return None

    return _pipeline_id_by_name(hass, state.state)


@callback
def get_vad_sensitivity(
    hass: HomeAssistant, domain: str, unique_id_prefix: str
) -> VadSensitivity:
    """Get the chosen vad sensitivity for a domain."""
    ent_reg = er.async_get(hass)
    sensitivity_entity_id = ent_reg.async_get_entity_id(
        Platform.SELECT, domain, f"{unique_id_prefix}-vad_sensitivity"
    )
    if sensitivity_entity_id is None:
        return VadSensitivity.DEFAULT

    state = hass.states.get(sensitivity_entity_id)
    if state is None:
        return VadSensitivity.DEFAULT

    return VadSensitivity(state.state)


class AssistPipelineSelect(SelectEntity, restore_state.RestoreEntity):
    """Entity to represent a pipeline selector."""

    entity_description = SelectEntityDescription(
        key="pipeline",
        translation_key="pipeline",
        entity_category=EntityCategory.CONFIG,
    )

    _attr_should_poll = False
    _attr_current_option = OPTION_PREFERRED
    _attr_options = [OPTION_PREFERRED]
    _pipeline_id: str | None = None
    """ID of the chosen pipeline. None selects the preferred pipeline."""

    def __init__(
        self,
        hass: HomeAssistant,
        domain: str,
        unique_id_prefix: str,
        index: int = 0,
    ) -> None:
        """Initialize a pipeline selector."""
        if index >= 1:
            self.entity_description = replace(
                self.entity_description,
                key=indexed_select_key("pipeline", index),
                translation_key="pipeline_n",
                translation_placeholders={"index": str(index + 1)},
            )

        self._domain = domain
        self._unique_id_prefix = unique_id_prefix
        self._attr_unique_id = f"{unique_id_prefix}-{self.entity_description.key}"
        self.hass = hass
        self._update_options()

    @property
    @override
    def extra_restore_state_data(self) -> restore_state.ExtraStoredData:
        """Return the chosen pipeline by ID, which a rename does not change."""
        return restore_state.RestoredExtraData({"pipeline_id": self._pipeline_id})

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to Home Assistant."""
        await super().async_added_to_hass()

        pipeline_data = self.hass.data[KEY_ASSIST_PIPELINE]
        pipeline_store = pipeline_data.pipeline_store
        self.async_on_remove(
            pipeline_store.async_add_change_set_listener(self._pipelines_updated)
        )

        if (extra_data := await self.async_get_last_extra_data()) is not None:
            self._pipeline_id = extra_data.as_dict().get("pipeline_id")
        elif (state := await self.async_get_last_state()) is not None:
            # A state stored without the ID names the pipeline
            self._pipeline_id = _pipeline_id_by_name(self.hass, state.state)
        self._update_options()

        if self.registry_entry and (device_id := self.registry_entry.device_id):
            pipeline_data.pipeline_devices[device_id] = AssistDevice(
                self._domain, self._unique_id_prefix
            )

            def cleanup() -> None:
                """Clean up registered device."""
                pipeline_data.pipeline_devices.pop(device_id, None)

            self.async_on_remove(cleanup)

    @override
    async def async_select_option(self, option: str) -> None:
        """Select an option."""
        self._pipeline_id = _pipeline_id_by_name(self.hass, option)
        self._attr_current_option = option
        self.async_write_ha_state()

    async def _pipelines_updated(
        self, change_set: Iterable[collection.CollectionChange]
    ) -> None:
        """Handle pipeline update."""
        self._update_options()
        self.async_write_ha_state()

    @callback
    def _update_options(self) -> None:
        """Handle pipeline update."""
        pipeline_store = self.hass.data[KEY_ASSIST_PIPELINE].pipeline_store
        options = [OPTION_PREFERRED]
        options.extend(sorted(item.name for item in pipeline_store.async_items()))
        self._attr_options = options

        if self._pipeline_id is not None and (
            pipeline := pipeline_store.data.get(self._pipeline_id)
        ):
            self._attr_current_option = pipeline.name
        else:
            self._pipeline_id = None
            self._attr_current_option = OPTION_PREFERRED


class VadSensitivitySelect(SelectEntity, restore_state.RestoreEntity):
    """Entity to represent VAD sensitivity."""

    entity_description = SelectEntityDescription(
        key="vad_sensitivity",
        translation_key="vad_sensitivity",
        entity_category=EntityCategory.CONFIG,
    )
    _attr_should_poll = False
    _attr_current_option = VadSensitivity.DEFAULT.value
    _attr_options = [vs.value for vs in VadSensitivity]

    def __init__(self, hass: HomeAssistant, unique_id_prefix: str) -> None:
        """Initialize a pipeline selector."""
        self._attr_unique_id = f"{unique_id_prefix}-vad_sensitivity"
        self.hass = hass

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to Home Assistant."""
        await super().async_added_to_hass()

        state = await self.async_get_last_state()
        if state is not None and state.state in self.options:
            self._attr_current_option = state.state

    @override
    async def async_select_option(self, option: str) -> None:
        """Select an option."""
        self._attr_current_option = option
        self.async_write_ha_state()
