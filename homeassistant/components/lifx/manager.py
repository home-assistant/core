"""Support for LIFX lights."""

import asyncio
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any

from lifx import (
    HSBK,
    Conductor,
    Device,
    DeviceGroup,
    Direction,
    EffectColorloop,
    EffectPulse,
    FirmwareEffect,
    LifxError,
    Light,
    MatrixLight,
    MatrixLightState,
    MirrorLight,
    MultiZoneEffect,
    MultiZoneLight,
    MultiZoneLightState,
    Theme,
    TileEffectSkyType,
)
from lifx.products import supports_sky_effect

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, LIFXService, LIFXServiceArgument
from .coordinator import LIFXState, LIFXUpdateCoordinator
from .util import (
    device_error,
    overwrites_existing_color,
    palette_fraction,
    parse_hsbk_changes,
    replace_hsbk,
    resolve_renamed_theme,
)

EFFECT_COLORSWEEP_DEFAULT_SPEED = 0
EFFECT_COLORSWEEP_DEFAULT_DURATION = 30
# Sweeps through the color temperature range, as the Mirror's own button does
EFFECT_COLORSWEEP_DEFAULT_PALETTE = [(0, 0, 100, 1500), (0, 0, 100, 6500)]

EFFECT_FLAME_DEFAULT_SPEED = 3

EFFECT_MORPH_DEFAULT_SPEED = 3
EFFECT_MORPH_DEFAULT_THEME = "exciting"

EFFECT_MOVE_DEFAULT_SPEED = 3
EFFECT_MOVE_DEFAULT_DIRECTION = "right"
EFFECT_MOVE_DIRECTION = {
    "left": Direction.FORWARD,
    "right": Direction.REVERSED,
}

EFFECT_PULSE_DEFAULT_MODE = "blink"

EFFECT_CLOUDS_DEFAULT_SPEED = 50
EFFECT_CLOUDS_DEFAULT_DURATION = 0
EFFECT_CLOUDS_DEFAULT_SATURATION_MIN = 50
EFFECT_CLOUDS_DEFAULT_SATURATION_MAX = 180

# A sunrise or sunset at speed 0 plays once across its duration, as in the LIFX app
EFFECT_SUN_SPEED = 0
EFFECT_SUN_DEFAULT_DURATION = 1800

EFFECT_SKY_DEFAULT_SKY_TYPE = "Clouds"
EFFECT_SKY_TYPE = {
    "Sunrise": TileEffectSkyType.SUNRISE,
    "Sunset": TileEffectSkyType.SUNSET,
    "Clouds": TileEffectSkyType.CLOUDS,
}
EFFECT_SKY_REPLACEMENT = {
    "Sunrise": LIFXService.EFFECT_SUNRISE,
    "Sunset": LIFXService.EFFECT_SUNSET,
    "Clouds": LIFXService.EFFECT_CLOUDS,
}
DEPRECATED_EFFECT_SKY = "deprecated_effect_sky"

PAINT_THEME_DEFAULT_TRANSITION = 1


def _is_matrix(device: Light) -> bool:
    """Return whether a device is a matrix light."""
    return isinstance(device, MatrixLight)


def _is_mirror(device: Light) -> bool:
    """Return whether a device is a Mirror."""
    return isinstance(device, MirrorLight)


def _is_multizone(device: Light) -> bool:
    """Return whether a device is a multizone light."""
    return isinstance(device, MultiZoneLight)


def _runs_sky(device: Light) -> bool:
    """Return whether a device is a matrix light whose firmware runs Sky."""
    state = device.state
    return isinstance(device, MatrixLight) and supports_sky_effect(
        state.capabilities.has_matrix, state.host_firmware.version_major
    )


async def _async_stop_firmware_effect(device: Light) -> None:
    """Stop the firmware effect of a device that can run one."""
    if isinstance(device, MatrixLight):
        await device.set_effect(FirmwareEffect.OFF)
    elif isinstance(device, MultiZoneLight):
        await device.stop_effect()


class LIFXManager:
    """Representation of all known LIFX entities."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.effects_conductor = Conductor()
        self.entity_id_to_coordinator: dict[str, LIFXUpdateCoordinator] = {}

    async def async_stop_effects(self, device: Device) -> None:
        """Stop any software effect still running on a device."""
        if isinstance(device, Light):
            await self.effects_conductor.stop([device])

    @staticmethod
    async def async_stop_firmware_effect(device: Light, state: LIFXState) -> None:
        """Stop the firmware effect a device's state reports as running."""
        if (
            isinstance(state, (MultiZoneLightState, MatrixLightState))
            and state.effect is not FirmwareEffect.OFF
        ):
            try:
                await _async_stop_firmware_effect(device)
            except LifxError as err:
                raise device_error(err) from err

    @callback
    def async_register_entity(
        self, entity_id: str, coordinator: LIFXUpdateCoordinator
    ) -> Callable[[], None]:
        """Register an entity to the config entry id."""
        self.entity_id_to_coordinator[entity_id] = coordinator

        @callback
        def unregister_entity() -> None:
            """Unregister entity when it is being destroyed."""
            self.entity_id_to_coordinator.pop(entity_id)

        return unregister_entity

    @staticmethod
    def _build_palette(
        palette: list[tuple[float, float, float, int]] | None,
    ) -> list[HSBK]:
        """Build a public-unit palette from Home Assistant values."""
        if palette is None:
            return []
        return [
            HSBK(
                hue, palette_fraction(saturation), palette_fraction(brightness), kelvin
            )
            for hue, saturation, brightness, kelvin in palette
        ]

    @classmethod
    def build_theme(
        cls,
        theme_name: str = "exciting",
        palette: list[tuple[float, float, float, int]] | None = None,
    ) -> Theme:
        """Return a predefined theme or build one from a palette."""
        if palette is None:
            return resolve_renamed_theme(theme_name)
        return Theme(cls._build_palette(palette))

    @staticmethod
    async def hsbk_from_service_data(
        device: Light, service_data: Mapping[str, Any]
    ) -> HSBK | None:
        """Merge the requested color components onto a device's current color."""
        changes = parse_hsbk_changes(**service_data)
        if all(value is None for value in changes.values()):
            return None
        base = device.state.color
        if not overwrites_existing_color(changes):
            # The omitted components are kept, so a color changed outside Home
            # Assistant has to be read before it is merged over
            base, _, _ = await device.get_color()
        return replace_hsbk(base, changes)

    @staticmethod
    async def _async_power_on(devices: Sequence[Light], power_on: bool) -> None:
        """Power on effect participants when requested."""
        if not power_on:
            return
        await asyncio.gather(
            *(
                device.set_power(True, duration=0.0)
                for device in devices
                if device.state.power == 0
            )
        )

    async def _start_matrix_effect(
        self,
        devices: list[Light],
        service: ServiceCall,
        effect: FirmwareEffect,
        device_type: type[MatrixLight] = MatrixLight,
        **kwargs: Any,
    ) -> None:
        """Start a firmware effect on every device of a type in the target set."""
        compatible_devices = [
            device for device in devices if isinstance(device, device_type)
        ]
        await self._async_power_on(
            compatible_devices, service.data.get(LIFXServiceArgument.POWER_ON, True)
        )
        await asyncio.gather(
            *(device.set_effect(effect, **kwargs) for device in compatible_devices)
        )

    async def _start_set_mood(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Apply a Mood across the targets, as the LIFX app does."""
        # One group shares the Mood's colours out across its bulbs
        await DeviceGroup(devices).apply_mood(
            resolve_renamed_theme(service.data[LIFXServiceArgument.MOOD])
        )

    async def _start_effect_colorsweep(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware-based Color Sweep effect."""
        speed = service.data.get(
            LIFXServiceArgument.SPEED, EFFECT_COLORSWEEP_DEFAULT_SPEED
        )
        duration = service.data.get(
            LIFXServiceArgument.DURATION, EFFECT_COLORSWEEP_DEFAULT_DURATION
        )
        # Speed 0 sweeps once across the duration, so it needs one: the
        # library would otherwise quietly run at its default speed instead
        if speed == 0 and duration == 0:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="colorsweep_speed_needs_duration",
            )
        await self._start_matrix_effect(
            devices,
            service,
            FirmwareEffect.COLOR_SWEEP,
            MirrorLight,
            speed=speed,
            # The library takes the duration in nanoseconds
            duration=duration * 1_000_000_000,
            palette=self._build_palette(
                service.data.get(
                    LIFXServiceArgument.PALETTE, EFFECT_COLORSWEEP_DEFAULT_PALETTE
                )
            ),
        )

    async def _start_effect_flame(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware-based Flame effect."""
        await self._start_matrix_effect(
            devices,
            service,
            FirmwareEffect.FLAME,
            speed=service.data.get(
                LIFXServiceArgument.SPEED, EFFECT_FLAME_DEFAULT_SPEED
            ),
        )

    async def _start_paint_theme(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Paint a theme across one or more LIFX bulbs."""
        theme_name = service.data.get(LIFXServiceArgument.THEME, "exciting")
        palette = service.data.get(LIFXServiceArgument.PALETTE)
        theme = self.build_theme(theme_name, palette)
        power_on = service.data.get(LIFXServiceArgument.POWER_ON, True)
        duration = service.data.get(
            LIFXServiceArgument.TRANSITION, PAINT_THEME_DEFAULT_TRANSITION
        )
        await asyncio.gather(
            *(
                device.apply_theme(theme, power_on=power_on, duration=duration)
                for device in devices
            )
        )

    async def _start_effect_morph(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware-based Morph effect."""
        speed = service.data.get(LIFXServiceArgument.SPEED, EFFECT_MORPH_DEFAULT_SPEED)
        if (palette := service.data.get(LIFXServiceArgument.PALETTE)) is not None:
            await self._start_matrix_effect(
                devices,
                service,
                FirmwareEffect.MORPH,
                speed=speed,
                palette=self._build_palette(palette),
            )
            return
        theme = resolve_renamed_theme(
            service.data.get(LIFXServiceArgument.THEME, EFFECT_MORPH_DEFAULT_THEME)
        )
        matrix_devices = [
            device for device in devices if isinstance(device, MatrixLight)
        ]
        await self._async_power_on(
            matrix_devices, service.data.get(LIFXServiceArgument.POWER_ON, True)
        )
        # The library reports a theme it started Morph with while Morph runs
        await asyncio.gather(
            *(device.set_morph_effect(theme, speed=speed) for device in matrix_devices)
        )

    async def _start_effect_move(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware-based Move effect."""
        compatible_devices = [
            device for device in devices if isinstance(device, MultiZoneLight)
        ]
        power_on = service.data.get(LIFXServiceArgument.POWER_ON, True)
        await self._async_power_on(compatible_devices, power_on)
        speed = service.data.get(LIFXServiceArgument.SPEED, EFFECT_MOVE_DEFAULT_SPEED)
        if theme_name := service.data.get(LIFXServiceArgument.THEME):
            theme = resolve_renamed_theme(theme_name)
            await asyncio.gather(
                *(
                    device.apply_theme(theme, power_on=False, duration=round(speed))
                    for device in compatible_devices
                )
            )
        direction = EFFECT_MOVE_DIRECTION[
            service.data.get(
                LIFXServiceArgument.DIRECTION, EFFECT_MOVE_DEFAULT_DIRECTION
            )
        ]
        effect = MultiZoneEffect(
            FirmwareEffect.MOVE,
            round(speed * 1000),
            parameters=[0, int(direction), 0, 0, 0, 0, 0, 0],
        )
        await asyncio.gather(
            *(device.set_effect(effect) for device in compatible_devices)
        )

    async def _start_effect_pulse(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the software-based Pulse effect."""
        # Unspecified color components come from each device, so every device
        # gets its own effect
        colors = await asyncio.gather(
            *(self.hsbk_from_service_data(device, service.data) for device in devices)
        )
        await asyncio.gather(
            *(
                self.effects_conductor.start(
                    EffectPulse(
                        power_on=service.data.get(LIFXServiceArgument.POWER_ON, True),
                        mode=service.data.get(
                            LIFXServiceArgument.MODE, EFFECT_PULSE_DEFAULT_MODE
                        ),
                        period=service.data.get(LIFXServiceArgument.PERIOD),
                        cycles=service.data.get(LIFXServiceArgument.CYCLES),
                        color=color,
                    ),
                    [device],
                )
                for device, color in zip(devices, colors, strict=True)
            )
        )

    async def _start_effect_colorloop(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the software based Color Loop effect."""
        brightness = None
        if LIFXServiceArgument.BRIGHTNESS in service.data:
            brightness = service.data[LIFXServiceArgument.BRIGHTNESS] / 255
        elif LIFXServiceArgument.BRIGHTNESS_PCT in service.data:
            brightness = service.data[LIFXServiceArgument.BRIGHTNESS_PCT] / 100

        saturation_min = service.data.get(LIFXServiceArgument.SATURATION_MIN, 80) / 100
        saturation_max = service.data.get(LIFXServiceArgument.SATURATION_MAX, 100) / 100
        # Only one bound has to be given, so they can arrive the wrong way around
        if saturation_min > saturation_max:
            saturation_min, saturation_max = saturation_max, saturation_min

        effect = EffectColorloop(
            power_on=service.data.get(LIFXServiceArgument.POWER_ON, True),
            period=service.data.get(LIFXServiceArgument.PERIOD, 60.0),
            change=service.data.get(LIFXServiceArgument.CHANGE, 20.0),
            spread=service.data.get(LIFXServiceArgument.SPREAD, 30.0),
            brightness=brightness,
            saturation_min=saturation_min,
            saturation_max=saturation_max,
            transition=service.data.get(LIFXServiceArgument.TRANSITION),
        )
        await self.effects_conductor.start(effect, devices)

    async def _start_sky(
        self,
        devices: list[Light],
        service: ServiceCall,
        sky_type: TileEffectSkyType,
        speed: int,
        duration: int,
        **kwargs: Any,
    ) -> None:
        """Start the firmware Sky effect with one of its sky types."""
        # Speed 0 plays the sky once across the duration, so it needs one: the
        # library would otherwise quietly run at its default speed instead
        if speed == 0 and duration == 0:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="sky_speed_needs_duration",
            )
        await self._start_matrix_effect(
            devices,
            service,
            FirmwareEffect.SKY,
            speed=speed,
            # The library takes the duration in nanoseconds
            duration=duration * 1_000_000_000,
            sky_type=sky_type,
            # The library rejects an empty palette but accepts no palette at all
            palette=self._build_palette(service.data.get(LIFXServiceArgument.PALETTE))
            or None,
            **kwargs,
        )

    async def _start_effect_clouds(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware Sky effect with drifting clouds."""
        await self._start_sky(
            devices,
            service,
            TileEffectSkyType.CLOUDS,
            speed=service.data.get(
                LIFXServiceArgument.SPEED, EFFECT_CLOUDS_DEFAULT_SPEED
            ),
            duration=service.data.get(
                LIFXServiceArgument.DURATION, EFFECT_CLOUDS_DEFAULT_DURATION
            ),
            cloud_saturation_min=service.data.get(
                LIFXServiceArgument.CLOUD_SATURATION_MIN,
                EFFECT_CLOUDS_DEFAULT_SATURATION_MIN,
            ),
            cloud_saturation_max=service.data.get(
                LIFXServiceArgument.CLOUD_SATURATION_MAX,
                EFFECT_CLOUDS_DEFAULT_SATURATION_MAX,
            ),
        )

    async def _start_effect_sunrise(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware Sky effect with a sunrise."""
        await self._start_sky(
            devices,
            service,
            TileEffectSkyType.SUNRISE,
            speed=EFFECT_SUN_SPEED,
            duration=service.data.get(
                LIFXServiceArgument.DURATION, EFFECT_SUN_DEFAULT_DURATION
            ),
        )

    async def _start_effect_sunset(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the firmware Sky effect with a sunset."""
        await self._start_sky(
            devices,
            service,
            TileEffectSkyType.SUNSET,
            speed=EFFECT_SUN_SPEED,
            duration=service.data.get(
                LIFXServiceArgument.DURATION, EFFECT_SUN_DEFAULT_DURATION
            ),
            soft_off=service.data[LIFXServiceArgument.POWER_OFF],
        )

    async def _start_effect_sky(
        self,
        devices: list[Light],
        service: ServiceCall,
    ) -> None:
        """Start the deprecated Sky effect, which takes its sky type as a field."""
        sky_type = service.data.get(
            LIFXServiceArgument.SKY_TYPE, EFFECT_SKY_DEFAULT_SKY_TYPE
        )
        replacement = f"{DOMAIN}.{EFFECT_SKY_REPLACEMENT[sky_type]}"
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            DEPRECATED_EFFECT_SKY,
            breaks_in_ha_version="2027.7.0",
            is_fixable=False,
            learn_more_url=f"https://www.home-assistant.io/actions/{replacement}/",
            severity=ir.IssueSeverity.WARNING,
            translation_key=DEPRECATED_EFFECT_SKY,
            translation_placeholders={"sky_type": sky_type, "replacement": replacement},
        )
        await self._start_sky(
            devices,
            service,
            EFFECT_SKY_TYPE[sky_type],
            speed=service.data.get(
                LIFXServiceArgument.SPEED, EFFECT_CLOUDS_DEFAULT_SPEED
            ),
            duration=service.data.get(
                LIFXServiceArgument.DURATION, EFFECT_CLOUDS_DEFAULT_DURATION
            ),
            cloud_saturation_min=service.data.get(
                LIFXServiceArgument.CLOUD_SATURATION_MIN,
                EFFECT_CLOUDS_DEFAULT_SATURATION_MIN,
            ),
            cloud_saturation_max=service.data.get(
                LIFXServiceArgument.CLOUD_SATURATION_MAX,
                EFFECT_CLOUDS_DEFAULT_SATURATION_MAX,
            ),
        )

    async def _start_effect_stop(
        self,
        devices: list[Light],
        _service: ServiceCall,
    ) -> None:
        """Stop any running software or firmware effect."""
        await self.effects_conductor.stop(devices)
        await asyncio.gather(*map(_async_stop_firmware_effect, devices))

    _effect_dispatch: dict[
        str,
        Callable[[LIFXManager, list[Light], ServiceCall], Coroutine[Any, Any, None]],
    ] = {
        LIFXService.EFFECT_CLOUDS: _start_effect_clouds,
        LIFXService.EFFECT_COLORSWEEP: _start_effect_colorsweep,
        LIFXService.EFFECT_COLORLOOP: _start_effect_colorloop,
        LIFXService.EFFECT_FLAME: _start_effect_flame,
        LIFXService.EFFECT_MORPH: _start_effect_morph,
        LIFXService.EFFECT_MOVE: _start_effect_move,
        LIFXService.EFFECT_PULSE: _start_effect_pulse,
        LIFXService.EFFECT_SKY: _start_effect_sky,
        LIFXService.EFFECT_STOP: _start_effect_stop,
        LIFXService.EFFECT_SUNRISE: _start_effect_sunrise,
        LIFXService.EFFECT_SUNSET: _start_effect_sunset,
        LIFXService.PAINT_THEME: _start_paint_theme,
        LIFXService.SET_MOOD: _start_set_mood,
    }

    # A firmware effect only runs on the devices that implement it, so the
    # others are dropped from the targets, and a target set holding none of
    # them can do nothing at all
    _effect_requires: dict[str, tuple[Callable[[Light], bool], str]] = {
        LIFXService.EFFECT_CLOUDS: (_runs_sky, "no_sky_target"),
        LIFXService.EFFECT_COLORSWEEP: (_is_mirror, "no_mirror_target"),
        LIFXService.EFFECT_FLAME: (_is_matrix, "no_matrix_target"),
        LIFXService.EFFECT_MORPH: (_is_matrix, "no_matrix_target"),
        LIFXService.EFFECT_MOVE: (_is_multizone, "no_multizone_target"),
        LIFXService.EFFECT_SKY: (_runs_sky, "no_sky_target"),
        LIFXService.EFFECT_SUNRISE: (_runs_sky, "no_sky_target"),
        LIFXService.EFFECT_SUNSET: (_runs_sky, "no_sky_target"),
    }

    async def start_effect(
        self, entity_ids: set[str], service: ServiceCall, strict: bool = True
    ) -> None:
        """Start a light effect on entities."""
        coordinators = [
            coordinator
            for entity_id, coordinator in self.entity_id_to_coordinator.items()
            if entity_id in entity_ids
        ]
        devices = [
            coordinator.device
            for coordinator in coordinators
            if isinstance(coordinator.device, Light)
        ]
        if not devices:
            if not strict:
                return
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_lifx_target",
                translation_placeholders={"service": service.service},
            )
        if requirement := self._effect_requires.get(service.service):
            is_capable, translation_key = requirement
            devices = [device for device in devices if is_capable(device)]
            if not devices:
                if not strict:
                    return
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key=translation_key,
                    translation_placeholders={"service": service.service},
                )
        if start_effect_func := self._effect_dispatch.get(service.service):
            try:
                await start_effect_func(self, devices, service)
            except LifxError as err:
                raise device_error(err) from err
            # The library records a paint without a read, and its refresh waits
            # for a transition to finish, so show the record before refreshing
            for coordinator in coordinators:
                coordinator.async_update_listeners()
            # A firmware effect is written straight to the device, so the state
            # the coordinator holds is stale until it is polled again
            await asyncio.gather(
                *(coordinator.async_request_refresh() for coordinator in coordinators)
            )
