"""Platform for Control4 Advanced Lighting Scenes."""

from datetime import datetime, timedelta
from typing import Any, override

from pyControl4.scene import C4AdvancedLighting

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import Control4ConfigEntry, Control4RuntimeData
from .const import DOMAIN
from .coordinator import Control4SceneDataUpdateCoordinator

# A scene only reports itself active once its loads finish ramping, so a poll
# straight after a command can still show the old state. Until a poll agrees,
# or this much time has passed, show the state that was commanded.
COMMANDED_STATE_TIMEOUT = timedelta(seconds=10)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Control4ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Control4 lighting scenes from a config entry."""
    runtime_data = entry.runtime_data
    coordinator = runtime_data.scene_coordinator

    # Systems without an Advanced Lighting agent have no scenes.
    if coordinator is None:
        return

    known_scene_ids: set[int] = set()

    @callback
    def _async_add_new_scenes() -> None:
        """Add switches for scenes not seen before.

        This covers a first poll that failed, and scenes added later.
        """
        if not coordinator.last_update_success or coordinator.data is None:
            return
        new_scene_ids = coordinator.data.keys() - known_scene_ids
        if not new_scene_ids:
            return
        known_scene_ids.update(new_scene_ids)
        async_add_entities(
            Control4Scene(runtime_data, coordinator, scene_id)
            for scene_id in sorted(new_scene_ids)
        )

    _async_add_new_scenes()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_scenes))


class Control4Scene(
    CoordinatorEntity[Control4SceneDataUpdateCoordinator], SwitchEntity
):
    """A Control4 Advanced Lighting Scene.

    Modelled as a switch rather than a scene entity because Control4 scenes
    can be deactivated as well as activated, and report whether they are
    currently active.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        runtime_data: Control4RuntimeData,
        coordinator: Control4SceneDataUpdateCoordinator,
        scene_id: int,
    ) -> None:
        """Initialize a Control4 scene entity."""
        super().__init__(coordinator)
        self.runtime_data = runtime_data
        self._scene_id = scene_id
        self._agent_id = runtime_data.advanced_lighting_agent_id
        self._controller_unique_id = runtime_data.controller_unique_id
        self._attr_unique_id = f"{self._controller_unique_id}_scene_{scene_id}"
        # The agent can report a scene without a name.
        self._attr_name = coordinator.data[scene_id].get("name") or f"Scene {scene_id}"
        self._commanded_state: bool | None = None
        self._commanded_until: datetime = dt_util.utcnow()

    def _create_api_object(self) -> C4AdvancedLighting:
        """Create a pyControl4 agent object.

        This exists so the director token used is always the
        latest one, without needing to re-init the entire entity.
        """
        return C4AdvancedLighting(self.runtime_data.director, self._agent_id)

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return info of the Advanced Lighting agent that owns the scene."""
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._controller_unique_id}_{self._agent_id}")},
            manufacturer="Control4",
            name="Advanced Lighting",
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, self._controller_unique_id),
                config_entry_id=self.coordinator.config_entry.entry_id,
            ),
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the scene is still reported by the agent."""
        return super().available and self._scene_id in self.coordinator.data

    def _reported_is_on(self) -> bool | None:
        """Return whether the agent last reported this scene as active.

        None if the agent did not report whether it is active.
        """
        scene = self.coordinator.data.get(self._scene_id)
        if scene is None or scene.get("is_active") is None:
            return None
        return bool(scene["is_active"])

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether this scene is currently active."""
        if self._commanded_state is not None:
            return self._commanded_state
        return self._reported_is_on()

    @callback
    def _set_commanded_state(self, state: bool) -> None:
        """Show a commanded state until a poll confirms it or it times out."""
        self._commanded_state = state
        self._commanded_until = dt_util.utcnow() + COMMANDED_STATE_TIMEOUT
        self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Drop the commanded state once a poll confirms it or it expires."""
        if self._commanded_state is not None and (
            self._reported_is_on() == self._commanded_state
            or dt_util.utcnow() >= self._commanded_until
        ):
            self._commanded_state = None
        super()._handle_coordinator_update()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Activate the scene."""
        await self._create_api_object().activate_scene(self._scene_id)
        self._set_commanded_state(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Deactivate the scene."""
        await self._create_api_object().deactivate_scene(self._scene_id)
        self._set_commanded_state(False)
