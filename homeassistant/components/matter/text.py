"""Matter text entities."""

from dataclasses import dataclass
from typing import override

from chip.clusters import Objects as clusters
from matter_server.client.models import device_types

from homeassistant.components.text import TextEntity, TextEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import USER_LABEL_NAME
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema

# LabelStruct label and value are char_string with a max length of 16.
USER_LABEL_MAX_LENGTH = 16


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter text entities from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.TEXT, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterTextEntityDescription(TextEntityDescription, MatterEntityDescription):
    """Describe Matter text entities."""


class MatterUserLabelText(MatterEntity, TextEntity):
    """Text entity for the Label entry of the UserLabel LabelList."""

    entity_description: MatterTextEntityDescription

    @override
    def _get_name_modifier(self) -> str | None:
        """Name by endpoint only, so editing the label does not rename it."""
        return None

    @override
    async def async_set_value(self, value: str) -> None:
        """Write the Label entry, keeping the other entries of the list."""
        label_list: list[clusters.UserLabel.Structs.LabelStruct] = (
            self.get_matter_attribute_value(clusters.UserLabel.Attributes.LabelList)
            or []
        )
        # Writing a list attribute replaces the whole list.
        new_list = [lbl for lbl in label_list if lbl.label.lower() != USER_LABEL_NAME]
        if value:
            new_list.append(
                clusters.UserLabel.Structs.LabelStruct(label="Label", value=value)
            )
        await self.write_attribute(value=new_list)

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        label_list: list[clusters.UserLabel.Structs.LabelStruct] = (
            self.get_matter_attribute_value(clusters.UserLabel.Attributes.LabelList)
            or []
        )
        self._attr_native_value = next(
            (lbl.value for lbl in label_list if lbl.label.lower() == USER_LABEL_NAME),
            "",
        )


DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.TEXT,
        entity_description=MatterTextEntityDescription(
            key="UserLabelLabel",
            translation_key="user_label",
            entity_category=EntityCategory.CONFIG,
            native_max=USER_LABEL_MAX_LENGTH,
        ),
        entity_class=MatterUserLabelText,
        required_attributes=(clusters.UserLabel.Attributes.LabelList,),
        # A root endpoint label names almost no entity.
        not_device_type=(device_types.RootNode,),
    ),
]
