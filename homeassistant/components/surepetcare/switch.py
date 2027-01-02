"""Support for Sure Petcare per-pet indoor mode switches."""

from asyncio import sleep, wait
from time import monotonic
from typing import Any, override

from surepy.const import PROFILE_INDOOR, PROFILE_OUTDOOR
from surepy.entities import SurepyEntity
from surepy.enums import EntityType
from surepy.exceptions import SurePetcareConnectionError, SurePetcareError

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import SurePetcareConfigEntry, SurePetcareDataCoordinator
from .entity import SurePetcareEntity

# The API can lose a change that is sent before the flap has applied the last one.
PARALLEL_UPDATES = 1

# Flaps usually apply a change within 20 seconds.
CONFIRM_INTERVAL = 5
CONFIRM_TIMEOUT = 60


def _flap_tag_profiles(flap: SurepyEntity) -> dict[int, int]:
    return {
        int(tag["id"]): int(tag["profile"]) for tag in flap.raw_data().get("tags") or []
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
        if flap.type == EntityType.CAT_FLAP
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
        flap = coordinator.data[flap_id]
        self._flap_id = flap_id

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
        if not tag_id:
            self._available = False
            return
        # surepy keeps devices that were removed from the account, so this cannot fail.
        flap = self.coordinator.data[self._flap_id]
        self._tag_id = int(tag_id)
        self._profile = _flap_tag_profiles(flap).get(self._tag_id)
        self._available = self._profile is not None and bool(
            flap.raw_data()["status"].get("online")
        )
        if not self._attr_assumed_state:
            self._attr_is_on = self._profile == PROFILE_INDOOR

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_profile(PROFILE_INDOOR)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_profile(PROFILE_OUTDOOR)

    async def _async_set_profile(self, profile: int) -> None:
        # The switch can become unavailable while a change is queued.
        if not self.available:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="indoor_mode_unavailable",
                translation_placeholders={"pet_name": self._device_name},
            )
        self._attr_assumed_state = True
        self._attr_is_on = profile == PROFILE_INDOOR
        self.async_write_ha_state()
        try:
            await self._async_apply_profile(profile)
        finally:
            self._attr_assumed_state = False
            self._handle_coordinator_update()

    async def _async_apply_profile(self, profile: int) -> None:
        tag_id = self._tag_id
        unconfirmed_error = "indoor_mode_not_confirmed"
        try:
            await self.coordinator.surepy.sac.set_device_tag_profile(
                self._flap_id, tag_id, profile
            )
        except SurePetcareConnectionError:
            # The change may still have reached the flap.
            unconfirmed_error = "indoor_mode_no_answer"
        except SurePetcareError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_indoor_mode_failed",
                translation_placeholders={"pet_name": self._device_name},
            ) from err

        deadline = monotonic() + CONFIRM_TIMEOUT
        while monotonic() < deadline:
            await sleep(CONFIRM_INTERVAL)
            # A cancelled refresh counts as failed, so a slow one is left running.
            refresh = self.coordinator.config_entry.async_create_background_task(
                self.hass, self.coordinator.async_refresh(), "surepetcare refresh"
            )
            await wait([refresh], timeout=deadline - monotonic())
            if (
                refresh.done()
                and self.available
                and self._tag_id == tag_id
                and self._profile == profile
            ):
                return
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=unconfirmed_error,
            translation_placeholders={"pet_name": self._device_name},
        )
