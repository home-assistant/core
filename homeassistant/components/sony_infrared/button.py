"""Button platform for Sony IR integration."""

from dataclasses import dataclass
from typing import override

from infrared_protocols.codes.sony.bluray import SonyBlurayCode

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.components.infrared import InfraredEmitterConsumerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    DEFAULT_SIRC_REPEAT_COUNT,
    SonyDeviceType,
)
from .entity import SonyIrEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class SonyIrButtonEntityDescription(ButtonEntityDescription):
    """Describes Sony IR button entity."""

    command_code: SonyBlurayCode


BLURAY_BUTTON_DESCRIPTIONS: tuple[SonyIrButtonEntityDescription, ...] = (
    SonyIrButtonEntityDescription(
        key="power", translation_key="power", command_code=SonyBlurayCode.POWER
    ),
    SonyIrButtonEntityDescription(
        key="eject", translation_key="eject", command_code=SonyBlurayCode.EJECT
    ),
    SonyIrButtonEntityDescription(
        key="red", translation_key="red", command_code=SonyBlurayCode.RED
    ),
    SonyIrButtonEntityDescription(
        key="green", translation_key="green", command_code=SonyBlurayCode.GREEN
    ),
    SonyIrButtonEntityDescription(
        key="yellow", translation_key="yellow", command_code=SonyBlurayCode.YELLOW
    ),
    SonyIrButtonEntityDescription(
        key="blue", translation_key="blue", command_code=SonyBlurayCode.BLUE
    ),
    SonyIrButtonEntityDescription(
        key="top_menu", translation_key="top_menu", command_code=SonyBlurayCode.TOP_MENU
    ),
    SonyIrButtonEntityDescription(
        key="pop_up_menu",
        translation_key="pop_up_menu",
        command_code=SonyBlurayCode.POP_UP_MENU,
    ),
    SonyIrButtonEntityDescription(
        key="return", translation_key="return", command_code=SonyBlurayCode.RETURN
    ),
    SonyIrButtonEntityDescription(
        key="options", translation_key="options", command_code=SonyBlurayCode.OPTIONS
    ),
    SonyIrButtonEntityDescription(
        key="up", translation_key="up", command_code=SonyBlurayCode.UP
    ),
    SonyIrButtonEntityDescription(
        key="down", translation_key="down", command_code=SonyBlurayCode.DOWN
    ),
    SonyIrButtonEntityDescription(
        key="left", translation_key="left", command_code=SonyBlurayCode.LEFT
    ),
    SonyIrButtonEntityDescription(
        key="right", translation_key="right", command_code=SonyBlurayCode.RIGHT
    ),
    SonyIrButtonEntityDescription(
        key="ok", translation_key="ok", command_code=SonyBlurayCode.OK
    ),
    SonyIrButtonEntityDescription(
        key="home", translation_key="home", command_code=SonyBlurayCode.HOME
    ),
    SonyIrButtonEntityDescription(
        key="rewind", translation_key="rewind", command_code=SonyBlurayCode.REWIND
    ),
    SonyIrButtonEntityDescription(
        key="fast_forward",
        translation_key="fast_forward",
        command_code=SonyBlurayCode.FAST_FORWARD,
    ),
    SonyIrButtonEntityDescription(
        key="subtitle", translation_key="subtitle", command_code=SonyBlurayCode.SUBTITLE
    ),
    SonyIrButtonEntityDescription(
        key="audio", translation_key="audio", command_code=SonyBlurayCode.AUDIO
    ),
    SonyIrButtonEntityDescription(
        key="display", translation_key="display", command_code=SonyBlurayCode.DISPLAY
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Sony IR buttons from config entry."""
    infrared_emitter_entity_id = entry.data[CONF_INFRARED_ENTITY_ID]
    device_type = entry.data[CONF_DEVICE_TYPE]

    if device_type == SonyDeviceType.BLURAY:
        async_add_entities(
            [
                SonyIrButton(entry, infrared_emitter_entity_id, description)
                for description in BLURAY_BUTTON_DESCRIPTIONS
            ]
        )


class SonyIrButton(SonyIrEntity, InfraredEmitterConsumerEntity, ButtonEntity):
    """Sony IR button entity."""

    entity_description: SonyIrButtonEntityDescription

    def __init__(
        self,
        entry: ConfigEntry,
        infrared_emitter_entity_id: str,
        description: SonyIrButtonEntityDescription,
    ) -> None:
        """Initialize Sony IR button."""
        super().__init__(
            entry, unique_id_suffix=description.key, device_name="Sony Blu-ray"
        )
        self._infrared_emitter_entity_id = infrared_emitter_entity_id
        self.entity_description = description

    @override
    async def async_press(self) -> None:
        """Press the button."""
        command = self.entity_description.command_code.to_command()
        command.repeat_count = DEFAULT_SIRC_REPEAT_COUNT
        await self._send_command(command)
