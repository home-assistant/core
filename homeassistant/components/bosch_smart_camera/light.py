"""Light platform for the Bosch Smart Camera integration."""

from typing import Any, override

from bosch_shc_camera_client.cameras import CameraModel

from homeassistant.components.light import (
    ColorMode,
    LightEntity,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BoschCameraConfigEntry, BoschCameraCoordinator
from .entity import BoschCameraEntity

PARALLEL_UPDATES = 1

# Light groups of a Gen2 outdoor camera, named like the library fields.
GEN2_GROUPS = ("front", "top_led", "bottom_led")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BoschCameraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the camera lights of the account."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _add_new_lights() -> None:
        # Forget removed cameras so one that comes back gets a new entity.
        known.intersection_update(coordinator.data)
        new = {
            camera_id: camera.model
            for camera_id, camera in coordinator.data.items()
            if camera.model in (CameraModel.EYES_OUTDOOR, CameraModel.EYES_OUTDOOR_II)
            and camera_id not in known
        }
        known.update(new)
        entities: list[LightEntity] = []
        for camera_id, model in new.items():
            if model is CameraModel.EYES_OUTDOOR:
                entities.append(BoschCameraLight(coordinator, camera_id))
            else:
                entities.extend(
                    BoschCameraGroupLight(coordinator, camera_id, group)
                    for group in GEN2_GROUPS
                )
        async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_new_lights))
    _add_new_lights()


class BoschCameraLight(BoschCameraEntity, LightEntity):
    """The light of a camera, switchable on and off."""

    _attr_translation_key = "camera_light"
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    def __init__(self, coordinator: BoschCameraCoordinator, camera_id: str) -> None:
        """Initialize the light."""
        super().__init__(coordinator, camera_id)
        self._attr_unique_id = camera_id

    @property
    @override
    def available(self) -> bool:
        """Return whether the camera light state is known."""
        return super().available and self._camera_id in self.coordinator.light_states

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the light is on."""
        return self.coordinator.light_states[self._camera_id].any_on

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        await self.coordinator.async_set_light(self._camera_id, True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self.coordinator.async_set_light(self._camera_id, False)


class BoschCameraGroupLight(BoschCameraEntity, LightEntity):
    """One light group of a Gen2 outdoor camera, with brightness."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _last_brightness = 100

    def __init__(
        self, coordinator: BoschCameraCoordinator, camera_id: str, group: str
    ) -> None:
        """Initialize the light."""
        super().__init__(coordinator, camera_id)
        self._group = group
        self._attr_translation_key = group
        self._attr_unique_id = f"{camera_id}_{group}"

    @property
    def _level(self) -> int:
        """Return the camera brightness of the group, 0 to 100."""
        switch = self.coordinator.lighting_switches[self._camera_id]
        return int(getattr(switch, self._group).brightness)

    @property
    @override
    def available(self) -> bool:
        """Return whether the light state is known."""
        return (
            super().available and self._camera_id in self.coordinator.lighting_switches
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the light is on."""
        return self._level > 0

    @property
    @override
    def brightness(self) -> int:
        """Return the brightness, 0 to 255."""
        return round(self._level * 255 / 100)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, at the requested or the last brightness."""
        if LightServiceArgument.BRIGHTNESS in kwargs:
            level = max(1, round(kwargs[LightServiceArgument.BRIGHTNESS] * 100 / 255))
        else:
            level = self._level or self._last_brightness
        await self.coordinator.async_set_light_brightness(
            self._camera_id, self._group, level
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        if level := self._level:
            self._last_brightness = level
        await self.coordinator.async_set_light_brightness(
            self._camera_id, self._group, 0
        )
