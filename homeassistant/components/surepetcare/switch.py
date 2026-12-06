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
    """Return the profile of every tag assigned to a flap, keyed by tag ID."""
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
    pets = [
        entity
        for entity in entities
        if entity.type == EntityType.PET and entity.raw_data().get("tag_id")
    ]

    async_add_entities(
        SurePetcareIndoorModeSwitch(pet.id, flap.id, coordinator)
        for flap in entities
        if flap.type in FLAP_TYPES
        for pet in pets
        if int(pet.raw_data()["tag_id"]) in _flap_tag_profiles(flap)
    )


class SurePetcareIndoorModeSwitch(SurePetcareEntity, SwitchEntity):
    """Keep a pet inside: it can enter through the flap but not leave."""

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
        """Return true if the flap is online and still knows the pet's tag."""
        return self._available and super().available

    @callback
    @override
    def _update_attr(self, surepy_entity: SurepyEntity) -> None:
        """Update the state from the pet's tag and the flap's tag list."""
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
        """Set the pet's profile on the flap.

        The API reports the new profile only once the flap has applied it
        (about 15 seconds), so an immediate refresh would show the old one.
        Like the locks, keep the new state until the next scheduled update.
        """
        try:
            await self.coordinator.surepy.sac.set_device_tag_profile(
                self._flap_id, self._tag_id, profile
            )
        except SurePetcareError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_indoor_mode_failed",
            ) from err
        self._attr_is_on = profile == PROFILE_INDOOR
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Keep the pet inside."""
        await self._async_set_profile(PROFILE_INDOOR)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Let the pet go in and out."""
        await self._async_set_profile(PROFILE_OUTDOOR)
