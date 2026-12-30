"""Support for Velbus switches."""

from typing import Any, override

from velbusaio.channels import (
    Blind as VelbusBlind,
    Dimmer as VelbusDimmer,
    Relay as VelbusRelay,
)
from velbusaio.config import ConfigParameter

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VelbusConfigEntry
from .entity import VelbusEntity, api_call
from .entity_discovery import async_setup_platform_discovery, discover_switch_entities

PARALLEL_UPDATES = 0

_VelbusInhibitChannel = VelbusRelay | VelbusDimmer | VelbusBlind

_CHANNEL_ACTION_SWITCH_KEYS = frozenset(
    {
        "inhibit",
        "forced_on",
        "forced_off",
        "forced_up",
        "forced_down",
    }
)


def _channel_action_switch_entities(
    channel: _VelbusInhibitChannel,
) -> list[VelbusChannelActionSwitch]:
    """Return inhibit / forced switches for a Velbus output channel."""
    if not hasattr(channel, "get_config_parameters"):
        return []
    entities: list[VelbusChannelActionSwitch] = []
    for param in channel.get_config_parameters():
        if not param.entity or param.kind != "bool":
            continue
        if param.key not in _CHANNEL_ACTION_SWITCH_KEYS:
            continue
        entities.append(VelbusChannelActionSwitch(channel, param))
    return entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VelbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Velbus switch based on config_entry."""
    await async_setup_platform_discovery(
        hass, entry, async_add_entities, discover_switch_entities, Platform.SWITCH
    )


class VelbusSwitch(VelbusEntity, SwitchEntity):
    """Representation of a switch."""

    _channel: VelbusRelay
    _attr_device_class = SwitchDeviceClass.SWITCH

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the switch is on."""
        return self._channel.is_on()

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the switch to turn on."""
        await self._channel.turn_on()

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the switch to turn off."""
        await self._channel.turn_off()


class VelbusChannelActionSwitch(VelbusEntity, SwitchEntity):
    """Inhibit or forced control for a relay, dimmer, or blind channel."""

    _channel: _VelbusInhibitChannel
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(self, channel: _VelbusInhibitChannel, param: ConfigParameter) -> None:
        """Initialize a channel action switch."""
        super().__init__(channel)
        self._param = param
        if channel.is_sub_device():
            del self._attr_name
            self._attr_translation_key = param.key
        else:
            del self._attr_name
            self._attr_translation_key = f"{param.key}_channel"
            self._attr_translation_placeholders = {"channel_name": channel.get_name()}
        serial = channel.get_module_serial()
        if serial in (None, "", "0"):
            serial = str(channel.get_module_address())
        self._attr_unique_id = f"{serial}-{channel.get_channel_number()}-{param.key}"

    @property
    @override
    def is_on(self) -> bool:
        """Return true when the action is active."""
        key = self._param.key
        if key == "inhibit":
            return self._channel.is_inhibit()
        if key in ("forced_on", "forced_up"):
            return self._channel.is_forced_on()
        return self._channel.is_forced_off()

    @api_call
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Activate inhibit or forced state."""
        await self._param.set_value(True)

    @api_call
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Cancel inhibit or forced state."""
        await self._param.set_value(False)
