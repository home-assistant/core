"""Component providing support for Reolink light entities."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from reolink_aio.api import Host
from reolink_aio.const import MAX_COLOR_TEMP, MIN_COLOR_TEMP

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightEntityDescription,
    LightServiceArgument,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from .entity import (
    ReolinkChannelCoordinatorEntity,
    ReolinkChannelEntityDescription,
    ReolinkHostCoordinatorEntity,
    ReolinkHostEntityDescription,
)
from .util import ReolinkConfigEntry, ReolinkData, raise_translated_error

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ReolinkLightEntityDescription(
    LightEntityDescription,
    ReolinkChannelEntityDescription,
):
    """A class that describes light entities."""

    get_brightness_fn: Callable[[Host, int, int | None], int | None] | None = None
    get_color_temp_fn: Callable[[Host, int, int | None], int | None] | None = None
    is_on_fn: Callable[[Host, int, int | None], bool]
    set_color_temp_fn: Callable[[Host, int, int | None, int], Any] | None = None
    turn_on_off_fn: Callable[[Host, int, int | None, bool, int | None], Any]


@dataclass(frozen=True, kw_only=True)
class ReolinkHostLightEntityDescription(
    LightEntityDescription,
    ReolinkHostEntityDescription,
):
    """A class that describes host light entities."""

    is_on_fn: Callable[[Host], bool]
    turn_on_off_fn: Callable[[Host, bool], Any]


LIGHT_ENTITIES = (
    ReolinkLightEntityDescription(
        key="floodlight",
        cmd_key="GetWhiteLed",
        cmd_id=[291, 289, 438],
        translation_key="floodlight",
        supported=lambda api, ch, sub: api.supported(ch, "floodLight", sub),
        is_on_fn=lambda api, ch, sub: api.whiteled_state(ch),
        turn_on_off_fn=lambda api, ch, sub, state, bright: api.set_whiteled(
            ch, state=state, brightness=bright
        ),
        get_brightness_fn=lambda api, ch, sub: api.whiteled_brightness(ch),
        get_color_temp_fn=lambda api, ch, sub: api.whiteled_color_temperature(ch),
        set_color_temp_fn=lambda api, ch, sub, value: api.baichuan.set_floodlight(
            ch, color_temp=value
        ),
    ),
    ReolinkLightEntityDescription(
        key="status_led",
        cmd_key="GetPowerLed",
        cmd_id=208,
        translation_key="status_led",
        entity_category=EntityCategory.CONFIG,
        supported=lambda api, ch, sub: api.supported(ch, "power_led", sub),
        is_on_fn=lambda api, ch, sub: api.status_led_enabled(ch),
        turn_on_off_fn=lambda api, ch, sub, state, bright: api.set_status_led(
            ch, state
        ),
    ),
)

HOST_LIGHT_ENTITIES = (
    ReolinkHostLightEntityDescription(
        key="hub_status_led",
        cmd_key="GetStateLight",
        translation_key="status_led",
        entity_category=EntityCategory.CONFIG,
        supported=lambda api: api.supported(None, "state_light"),
        is_on_fn=lambda api: api.state_light,
        turn_on_off_fn=lambda api, value: api.set_state_light(value),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ReolinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Reolink light entities."""
    reolink_data: ReolinkData = config_entry.runtime_data

    entities: list[ReolinkLightEntity | ReolinkHostLightEntity] = [
        ReolinkLightEntity(reolink_data, channel, sub_channel, entity_description)
        for entity_description in LIGHT_ENTITIES
        for channel in reolink_data.host.api.channels
        for sub_channel in reolink_data.host.api.sub_channels(channel)
        if entity_description.supported(reolink_data.host.api, channel, sub_channel)
    ]
    entities.extend(
        ReolinkHostLightEntity(reolink_data, entity_description)
        for entity_description in HOST_LIGHT_ENTITIES
        if entity_description.supported(reolink_data.host.api)
    )

    async_add_entities(entities)


class ReolinkLightEntity(ReolinkChannelCoordinatorEntity, LightEntity):
    """Base light entity class for Reolink IP cameras."""

    entity_description: ReolinkLightEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        entity_description: ReolinkLightEntityDescription,
    ) -> None:
        """Initialize Reolink light entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel, sub_channel)

        if (
            entity_description.set_color_temp_fn is not None
            and self._host.api.supported(self._channel, "color_temp")
        ):
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_min_color_temp_kelvin = MIN_COLOR_TEMP
            self._attr_max_color_temp_kelvin = MAX_COLOR_TEMP
        elif entity_description.get_brightness_fn is not None:
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_color_mode = ColorMode.BRIGHTNESS
        else:
            self._attr_supported_color_modes = {ColorMode.ONOFF}
            self._attr_color_mode = ColorMode.ONOFF

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self.entity_description.is_on_fn(
            self._host.api, self._channel, self._sub_channel
        )

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness of this light between 1.255."""
        assert self.entity_description.get_brightness_fn is not None

        bright_pct = self.entity_description.get_brightness_fn(
            self._host.api, self._channel, self._sub_channel
        )
        if not bright_pct:
            return None

        return color_util.value_to_brightness((1, 100), bright_pct)

    @property
    @override
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature of this light in kelvin."""
        assert self.entity_description.get_color_temp_fn is not None

        return self.entity_description.get_color_temp_fn(
            self._host.api, self._channel, self._sub_channel
        )

    @raise_translated_error
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn light off."""
        await self.entity_description.turn_on_off_fn(
            self._host.api, self._channel, self._sub_channel, False, None
        )
        self.async_write_ha_state()

    @raise_translated_error
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn light on."""
        if (
            color_temp := kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN)
        ) is not None and self.entity_description.set_color_temp_fn is not None:
            await self.entity_description.set_color_temp_fn(
                self._host.api, self._channel, self._sub_channel, color_temp
            )

        brightness_pct: int | None = None
        if (
            brightness := kwargs.get(LightServiceArgument.BRIGHTNESS)
        ) is not None and self.entity_description.get_brightness_fn is not None:
            brightness_pct = round(color_util.brightness_to_value((1, 100), brightness))

        await self.entity_description.turn_on_off_fn(
            self._host.api, self._channel, self._sub_channel, True, brightness_pct
        )
        self.async_write_ha_state()


class ReolinkHostLightEntity(ReolinkHostCoordinatorEntity, LightEntity):
    """Base host light entity class for Reolink IP cameras."""

    entity_description: ReolinkHostLightEntityDescription
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def __init__(
        self,
        reolink_data: ReolinkData,
        entity_description: ReolinkHostLightEntityDescription,
    ) -> None:
        """Initialize Reolink host light entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data)

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self.entity_description.is_on_fn(self._host.api)

    @raise_translated_error
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn light off."""
        await self.entity_description.turn_on_off_fn(self._host.api, False)
        self.async_write_ha_state()

    @raise_translated_error
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn light on."""
        await self.entity_description.turn_on_off_fn(self._host.api, True)
        self.async_write_ha_state()
