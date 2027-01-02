"""Support for Hue groups (room/zone)."""

import asyncio
from typing import Any, override

from aiohue.v2 import HueBridgeV2
from aiohue.v2.controllers.events import EventType
from aiohue.v2.controllers.groups import GroupedLight, Room, Zone
from aiohue.v2.models.feature import DynamicStatus, SignalingFeaturePut
from aiohue.v2.models.grouped_light import GroupedLightPut
from aiohue.v2.models.resource import ResourceTypes

from homeassistant.components.light import (
    FLASH_SHORT,
    ColorMode,
    LightEntity,
    LightEntityDescription,
    LightEntityFeature,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from ..bridge import HueBridge, HueConfigEntry
from ..const import DOMAIN
from .entity import HueBaseEntity
from .helpers import (
    normalize_hue_brightness,
    normalize_hue_colortemp,
    normalize_hue_transition,
)
from .light import FALLBACK_MAX_MIREDS, FALLBACK_MIN_MIREDS


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HueConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Hue groups on light platform."""
    bridge = config_entry.runtime_data
    api: HueBridgeV2 = bridge.api

    async def async_add_light(event_type: EventType, resource: GroupedLight) -> None:
        """Add Grouped Light for Hue Room/Zone."""
        # delay group creation a bit due to a race condition where the
        # grouped_light resource is created before the zone/room
        retries = 5
        while (
            retries
            and (group := api.groups.grouped_light.get_zone(resource.id)) is None
        ):
            retries -= 1
            await asyncio.sleep(0.5)
        if group is None:
            # guard, just in case
            return
        light = GroupedHueLight(bridge, resource, group)
        async_add_entities([light])

    # add current items
    for item in api.groups.grouped_light.items:
        if item.owner.rtype not in [
            ResourceTypes.BRIDGE_HOME,
            ResourceTypes.PRIVATE_GROUP,
        ]:
            await async_add_light(EventType.RESOURCE_ADDED, item)

    # register listener for new grouped_light
    config_entry.async_on_unload(
        api.groups.grouped_light.subscribe(
            async_add_light, event_filter=EventType.RESOURCE_ADDED
        )
    )


# pylint: disable-next=home-assistant-enforce-class-module
class GroupedHueLight(HueBaseEntity, LightEntity):
    """Representation of a Grouped Hue light."""

    entity_description = LightEntityDescription(
        key="hue_grouped_light",
        translation_key="hue_grouped_light",
        has_entity_name=True,
        name=None,
    )

    def __init__(
        self, bridge: HueBridge, resource: GroupedLight, group: Room | Zone
    ) -> None:
        """Initialize the light."""
        controller = bridge.api.groups.grouped_light
        super().__init__(bridge, controller, resource)
        self.resource = resource
        self.hue_group = group
        self.controller = controller
        self.api: HueBridgeV2 = bridge.api
        self._attr_supported_features |= LightEntityFeature.FLASH
        self._attr_supported_features |= LightEntityFeature.TRANSITION
        self._restore_brightness: float | None = None
        self._brightness_pct: float = 0
        # we create a virtual service/device for Hue zones/rooms
        # so we have a parent for grouped lights and scenes
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self.hue_group.id)},
        )
        self._dynamic_mode_active = False
        self._update_values()

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()

        # subscribe to group updates
        self.async_on_remove(
            self.api.groups.subscribe(self._handle_event, self.hue_group.id)
        )
        # We need to watch the underlying lights too
        # if we want feedback about color/brightness changes
        if self._attr_supported_color_modes:
            light_ids = tuple(
                x.id for x in self.controller.get_lights(self.resource.id)
            )
            self.async_on_remove(
                self.api.lights.subscribe(self._handle_event, light_ids)
            )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if light is on."""
        return self.resource.on.on

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the optional state attributes."""
        scenes = list(
            dict.fromkeys(
                x.metadata.name
                for x in self.api.scenes
                if x.group.rid == self.hue_group.id
            )
        )
        light_resource_ids = tuple(
            x.id for x in self.controller.get_lights(self.resource.id)
        )
        light_names, light_entities = self._get_names_and_entity_ids_for_resource_ids(
            light_resource_ids
        )
        return {
            "is_hue_group": True,
            "hue_scenes": scenes,
            "hue_type": self.hue_group.type.value,
            "lights": light_names,
            "entity_id": light_entities,
            "dynamics": self._dynamic_mode_active,
        }

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the grouped_light on."""
        transition = normalize_hue_transition(
            kwargs.get(LightServiceArgument.TRANSITION)
        )
        xy_color = kwargs.get(LightServiceArgument.XY_COLOR)
        color_temp = normalize_hue_colortemp(
            kwargs.get(LightServiceArgument.COLOR_TEMP_KELVIN),
            color_util.color_temperature_kelvin_to_mired(self.max_color_temp_kelvin),
            color_util.color_temperature_kelvin_to_mired(self.min_color_temp_kelvin),
        )
        brightness = normalize_hue_brightness(
            kwargs.get(LightServiceArgument.BRIGHTNESS)
        )
        flash = kwargs.get(LightServiceArgument.FLASH)

        if flash is not None:
            await self.async_set_flash(flash)
            return

        restore_brightness = self._restore_brightness
        self._restore_brightness = None
        if restore_brightness and brightness is None:
            # The Hue bridge sets the brightness to 1% when turning on a bulb
            # when a transition was used to turn off the bulb.
            # This issue has been reported on the Hue forum several times:
            # https://developers.meethue.com/forum/t/brightness-turns-down-to-1-automatically-shortly-after-sending-off-signal-hue-bug/5692
            # https://developers.meethue.com/forum/t/lights-turn-on-with-lowest-brightness-via-siri-if-turned-off-via-api/6700
            # https://developers.meethue.com/forum/t/using-transitiontime-with-on-false-resets-bri-to-1/4585
            # https://developers.meethue.com/forum/t/bri-value-changing-in-switching-lights-on-off/6323
            # https://developers.meethue.com/forum/t/fade-in-fade-out/6673
            brightness = restore_brightness

        await self.bridge.async_request_call(
            self.controller.set_state,
            id=self.resource.id,
            on=True,
            brightness=brightness,
            color_xy=xy_color,
            color_temp=color_temp,
            transition_time=transition,
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        transition = normalize_hue_transition(
            kwargs.get(LightServiceArgument.TRANSITION)
        )
        if transition is not None:
            self._restore_brightness = self._brightness_pct
        flash = kwargs.get(LightServiceArgument.FLASH)

        if flash is not None:
            await self.async_set_flash(flash)
            # flash cannot be sent with other commands at the same time
            return

        await self.bridge.async_request_call(
            self.controller.set_state,
            id=self.resource.id,
            on=False,
            transition_time=transition,
        )

    async def async_set_flash(self, flash: str) -> None:
        """Send flash command to light."""
        await self.bridge.async_request_call(
            self.controller.set_flash,
            id=self.resource.id,
            short=flash == FLASH_SHORT,
        )

    async def async_set_signal(self, signaling: SignalingFeaturePut) -> None:
        """Send signal command to grouped light."""
        await self.bridge.async_request_call(
            self.controller.update,
            self.resource.id,
            GroupedLightPut(signaling=signaling),
        )

    @callback
    @override
    def on_update(self) -> None:
        """Call on update event."""
        self._update_values()

    @callback
    def _update_values(self) -> None:
        """Set base values from underlying lights of a group."""
        supported_color_modes: set[ColorMode] = set()
        lights_with_color_support = 0
        lights_with_color_temp_support = 0
        lights_with_dimming_support = 0
        lights_on_with_dimming_support = 0
        total_brightness = 0
        all_lights = self.controller.get_lights(self.resource.id)
        lights_in_colortemp_mode = 0
        lights_in_xy_mode = 0
        lights_in_dynamic_mode = 0
        # accumulate color values
        xy_total_x = 0.0
        xy_total_y = 0.0
        xy_count = 0
        temp_total = 0.0

        # loop through all lights to find capabilities
        for light in all_lights:
            # reset per-light colortemp on flag
            light_in_colortemp_mode = False
            # check if light has color temperature
            if color_temp := light.color_temperature:
                lights_with_color_temp_support += 1
                # default to mired values from the last capable light
                self._attr_color_temp_kelvin = (
                    color_util.color_temperature_mired_to_kelvin(color_temp.mirek)
                    if color_temp.mirek
                    else None
                )
                # lights may report a zeroed schema, fall back to the Hue defaults
                self._attr_min_color_temp_kelvin = (
                    color_util.color_temperature_mired_to_kelvin(
                        color_temp.mirek_schema.mirek_maximum or FALLBACK_MAX_MIREDS
                    )
                )
                self._attr_max_color_temp_kelvin = (
                    color_util.color_temperature_mired_to_kelvin(
                        color_temp.mirek_schema.mirek_minimum or FALLBACK_MIN_MIREDS
                    )
                )
                # counters for color mode vote and average temp
                if light.on.on and color_temp.mirek and color_temp.mirek_valid:
                    lights_in_colortemp_mode += 1
                    light_in_colortemp_mode = True
                    temp_total += color_util.color_temperature_mired_to_kelvin(
                        color_temp.mirek
                    )
            # check if light has color xy
            if color := light.color:
                lights_with_color_support += 1
                # default to xy values from the last capable light
                self._attr_xy_color = (color.xy.x, color.xy.y)
                # counters for color mode vote and average xy color
                if light.on.on:
                    xy_total_x += color.xy.x
                    xy_total_y += color.xy.y
                    xy_count += 1
                    # only count for colour mode vote if
                    # this light is not in colortemp mode
                    if not light_in_colortemp_mode:
                        lights_in_xy_mode += 1
            # check if light has dimming
            if dimming := light.dimming:
                lights_with_dimming_support += 1
                # accumulate brightness values
                if light.on.on:
                    total_brightness += dimming.brightness
                    lights_on_with_dimming_support += 1
            # check if light is in dynamic mode
            if (
                light.dynamics
                and light.dynamics.status == DynamicStatus.DYNAMIC_PALETTE
            ):
                lights_in_dynamic_mode += 1

        # this is a bit hacky because light groups may contain lights
        # of different capabilities
        # this means that the state is derived from only some of the lights
        # and will never be 100% accurate but it will be close

        # assign group color support modes based on light capabilities
        if lights_with_color_support > 0:
            supported_color_modes.add(ColorMode.XY)
        if lights_with_color_temp_support > 0:
            supported_color_modes.add(ColorMode.COLOR_TEMP)
        if lights_with_dimming_support > 0:
            if len(supported_color_modes) == 0:
                # only add color mode brightness if no color variants
                supported_color_modes.add(ColorMode.BRIGHTNESS)
            # as we have brightness support, set group brightness values
            if lights_on_with_dimming_support > 0:
                self._brightness_pct = total_brightness / lights_on_with_dimming_support
                self._attr_brightness = round(
                    ((total_brightness / lights_on_with_dimming_support) / 100) * 255
                )
        else:
            supported_color_modes.add(ColorMode.ONOFF)
        self._dynamic_mode_active = lights_in_dynamic_mode > 0
        self._attr_supported_color_modes = supported_color_modes
        # set the group color values if there are any color lights on
        if xy_count > 0:
            self._attr_xy_color = (
                round(xy_total_x / xy_count, 5),
                round(xy_total_y / xy_count, 5),
            )
        if lights_in_colortemp_mode > 0:
            avg_temp = temp_total / lights_in_colortemp_mode
            self._attr_color_temp_kelvin = round(avg_temp)
        # pick a winner for the current color mode based on the majority of on lights
        # if there is no winner pick the highest mode from group capabilities
        if lights_in_xy_mode > 0 and lights_in_xy_mode >= lights_in_colortemp_mode:
            self._attr_color_mode = ColorMode.XY
        elif (
            lights_in_colortemp_mode > 0
            and lights_in_colortemp_mode > lights_in_xy_mode
        ):
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif lights_with_color_support > 0:
            self._attr_color_mode = ColorMode.XY
        elif lights_with_color_temp_support > 0:
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif lights_with_dimming_support > 0:
            self._attr_color_mode = ColorMode.BRIGHTNESS
        else:
            self._attr_color_mode = ColorMode.ONOFF

    @callback
    def _get_names_and_entity_ids_for_resource_ids(
        self, resource_ids: tuple[str]
    ) -> tuple[list[str], list[str]]:
        """Return the names and entity ids for the given Hue (light) resource IDs."""
        ent_reg = er.async_get(self.hass)
        light_names: dict[str, None] = {}
        light_entities: list[str] = []
        for resource_id in resource_ids:
            light_names[self.controller.get_device(resource_id).metadata.name] = None
            if entity_id := ent_reg.async_get_entity_id(
                self.platform.domain, DOMAIN, resource_id
            ):
                light_entities.append(entity_id)
        return list(light_names), light_entities
