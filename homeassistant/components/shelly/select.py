"""Select for Shelly."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast, override

from aioshelly.const import RPC_GENERATIONS
from aioshelly.rpc_device import RpcDevice

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntity,
    SelectEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ROLE_GENERIC
from .coordinator import ShellyConfigEntry, ShellyRpcCoordinator
from .entity import (
    RpcEntityDescription,
    ShellyRpcAttributeEntity,
    async_setup_entry_rpc,
    rpc_call,
)
from .utils import (
    async_remove_orphaned_entities,
    get_device_entry_gen,
    get_virtual_component_ids,
    is_rpc_ledstrip_control_available,
    is_view_for_platform,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class RpcSelectDescription(RpcEntityDescription, SelectEntityDescription):
    """Class to describe a RPC select entity."""

    method: Callable[[RpcDevice, int, str], Awaitable[Any]]


class RpcSelect(ShellyRpcAttributeEntity, SelectEntity):
    """Represent a RPC select entity."""

    entity_description: RpcSelectDescription
    _id: int

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcSelectDescription,
    ) -> None:
        """Initialize select."""
        super().__init__(coordinator, key, attribute, description)

        if self.option_map:
            self._attr_options = list(self.option_map.values())

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        if isinstance(self.attribute_value, str) and self.option_map:
            return self.option_map[self.attribute_value]

        return None

    @rpc_call
    @override
    async def async_select_option(self, option: str) -> None:
        """Change the value."""
        if self.reversed_option_map:
            option = self.reversed_option_map[option]

        await self.entity_description.method(self.coordinator.device, self._id, option)


class RpcCuryModeSelect(RpcSelect):
    """Represent a RPC select entity for Cury modes."""

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        if self.attribute_value is None:
            return "none"

        if TYPE_CHECKING:
            assert isinstance(self.attribute_value, str)

        return self.attribute_value


class RpcLedStripPaletteSelect(RpcSelect):
    """Represent a RPC LED strip palette select entity."""

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcSelectDescription,
    ) -> None:
        """Initialize select."""
        super().__init__(coordinator, key, attribute, description)

        palettes = coordinator.config_entry.runtime_data.rpc_ledstrip_palettes

        if TYPE_CHECKING:
            assert palettes is not None

        self._attr_options = list(palettes)

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        if TYPE_CHECKING:
            assert self.entity_description.sub_key is not None

        return super().available and is_rpc_ledstrip_control_available(
            self.coordinator.config_entry.runtime_data.rpc_ledstrip_effects,
            self.status,
            self.entity_description.sub_key,
        )

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        if TYPE_CHECKING:
            assert isinstance(self.attribute_value, str)

        return self.attribute_value


class RpcUiLedModeSelect(RpcSelect):
    """Represent a RPC select entity for the plug/power strip LED mode."""

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        return cast(str, self.coordinator.device.config[self.key]["leds"]["mode"])


RPC_SELECT_ENTITIES: Final = (
    RpcSelectDescription(
        key="cury_mode",
        components=("cury",),
        sub_key="mode",
        translation_key="cury_mode",
        options=[
            "hall",
            "bedroom",
            "living_room",
            "lavatory_room",
            "none",
            "reception",
            "workplace",
        ],
        method=lambda device, id_, option: device.cury_set_mode(id_, option),
        entity_class=RpcCuryModeSelect,
    ),
    RpcSelectDescription(
        key="enum_generic",
        components=("enum",),
        sub_key="value",
        removal_condition=lambda config, _status, key: (
            not is_view_for_platform(config, key, SELECT_DOMAIN)
        ),
        method=lambda device, id_, option: device.enum_set(id_, option),
        role=ROLE_GENERIC,
    ),
    RpcSelectDescription(
        key="ledstrip_palette",
        components=("ledstrip",),
        sub_key="palette",
        translation_key="effect_palette",
        method=lambda device, id_, option: device.ledstrip_set(
            id_, {"palette": option}
        ),
        supported=lambda _: True,
        entity_class=RpcLedStripPaletteSelect,
    ),
    RpcSelectDescription(
        key="plugpm_ui_led_mode",
        components=("plugpm_ui",),
        translation_key="led_mode",
        entity_category=EntityCategory.CONFIG,
        options=["power", "switch", "off"],
        method=lambda device, _id, option: device.plugpm_ui_setconfig(
            {"leds": {"mode": option}}
        ),
        supported=lambda _: True,
        entity_class=RpcUiLedModeSelect,
    ),
    RpcSelectDescription(
        key="plugs_ui_led_mode",
        components=("plugs_ui",),
        translation_key="led_mode",
        entity_category=EntityCategory.CONFIG,
        options=["power", "switch", "off"],
        method=lambda device, _id, option: device.plugs_ui_setconfig(
            {"leds": {"mode": option}}
        ),
        supported=lambda _: True,
        entity_class=RpcUiLedModeSelect,
    ),
    RpcSelectDescription(
        key="powerstrip_ui_led_mode",
        components=("powerstrip_ui",),
        translation_key="led_mode",
        entity_category=EntityCategory.CONFIG,
        options=["power", "switch", "off"],
        method=lambda device, _id, option: device.powerstrip_ui_setconfig(
            {"leds": {"mode": option}}
        ),
        supported=lambda _: True,
        entity_class=RpcUiLedModeSelect,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up select entities."""
    if get_device_entry_gen(config_entry) in RPC_GENERATIONS:
        return _async_setup_rpc_entry(hass, config_entry, async_add_entities)

    return None


@callback
def _async_setup_rpc_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for RPC device."""
    coordinator = config_entry.runtime_data.rpc
    assert coordinator

    async_setup_entry_rpc(
        hass, config_entry, async_add_entities, RPC_SELECT_ENTITIES, RpcSelect
    )

    # the user can remove virtual components from the device configuration, so
    # we need to remove orphaned entities
    virtual_text_ids = get_virtual_component_ids(
        coordinator.device.config, SELECT_DOMAIN
    )
    async_remove_orphaned_entities(
        hass,
        config_entry.entry_id,
        coordinator.mac,
        SELECT_DOMAIN,
        virtual_text_ids,
        "enum",
    )
