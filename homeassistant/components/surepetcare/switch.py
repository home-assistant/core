"""Support for Sure Petcare per-pet indoor mode switches."""

from typing import Any, override

from surepy.const import PROFILE_INDOOR, PROFILE_OUTDOOR
from surepy.entities import SurepyEntity
from surepy.enums import EntityType
from surepy.exceptions import SurePetcareError

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import SurePetcareConfigEntry, SurePetcareDataCoordinator
from .entity import SurePetcareEntity

FLAP_TYPES = (EntityType.CAT_FLAP, EntityType.PET_FLAP)


def _flap_tag_profiles(flap: SurepyEntity) -> dict[int, int]:
    return {
        int(tag["id"]): int(tag["profile"])
        for tag in flap.raw_data().get("tags") or []
        if "profile" in tag
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SurePetcareConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Sure Petcare indoor mode switches on a config entry."""
    coordinator = entry.runtime_data
    entities = coordinator.data.values()
    pets_by_tag = {
        int(entity.raw_data()["tag_id"]): entity
        for entity in entities
        if entity.type == EntityType.PET and entity.raw_data().get("tag_id")
    }

    async_add_entities(
        SurePetcareIndoorModeSwitch(pets_by_tag[tag_id].id, flap.id, coordinator)
        for flap in entities
        if flap.type in FLAP_TYPES
        for tag_id in _flap_tag_profiles(flap)
        if tag_id in pets_by_tag
    )


class SurePetcareIndoorModeSwitch(SurePetcareEntity, SwitchEntity):
    """Indoor mode of one pet on one flap: the pet can come in but not go out."""

    _attr_has_entity_name = True
    _attr_translation_key = "indoor_mode"

    def __init__(
        self,
        pet_id: int,
        flap_id: int,
        coordinator: SurePetcareDataCoordinator,
    ) -> None:
        """Initialize the switch for one pet on one flap."""
        pet = coordinator.data[pet_id]
        flap = coordinator.data[flap_id]
        self._flap_id = flap_id
        self._tag_id = int(pet.raw_data()["tag_id"])
        self._available = False

        super().__init__(pet_id, coordinator)

        self._attr_unique_id = f"{self._device_id}-{flap_id}-indoor_mode"
        self._attr_translation_placeholders = {
            "flap_name": flap.name or flap.type.name.capitalize().replace("_", " ")
        }

    @property
    @override
    def available(self) -> bool:
        return self._available and super().available

    @callback
    @override
    def _update_attr(self, surepy_entity: SurepyEntity) -> None:
        tag_id = surepy_entity.raw_data().get("tag_id")
        flap = self.coordinator.data.get(self._flap_id)
        if not tag_id or flap is None:
            self._available = False
            return
        self._tag_id = int(tag_id)
        profile = _flap_tag_profiles(flap).get(self._tag_id)
        self._available = profile is not None and bool(
            flap.raw_data()["status"].get("online")
        )
        self._attr_is_on = profile == PROFILE_INDOOR

    async def _async_set_profile(self, profile: int) -> None:
        try:
            await self.coordinator.surepy.sac.set_device_tag_profile(
                self._flap_id, self._tag_id, profile
            )
        except SurePetcareError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_indoor_mode_failed",
            ) from err
        # No refresh: the API reports the new profile only once the flap has applied it.
        self._attr_is_on = profile == PROFILE_INDOOR
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_profile(PROFILE_INDOOR)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_profile(PROFILE_OUTDOOR)
