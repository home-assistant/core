"""Select platform for FRITZ!Box device access profiles."""

from typing import override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import LOGGER, MeshRoles
from .coordinator import (
    FRITZ_DATA_KEY,
    AvmWrapper,
    FritzConfigEntry,
    FritzData,
    FritzProfileCoordinator,
)
from .models import FritzDevice
from .profile import DEFAULT_PROFILE_NAMES, DEFAULT_PROFILE_UID, GUEST_PROFILE_UID

PARALLEL_UPDATES = 1

PROFILE_SELECT_DESCRIPTION = SelectEntityDescription(
    key="internet_profile",
    translation_key="internet_profile",
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FritzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up FRITZ!Box profile select entities from a config entry."""
    LOGGER.debug("Setting up selects")
    avm_wrapper = entry.runtime_data

    profile_coordinator = avm_wrapper.profile_coordinator
    if (
        profile_coordinator is None
        or not avm_wrapper.device_discovery_enabled
        or avm_wrapper.mesh_role == MeshRoles.SLAVE
        or "X_AVM-DE_HostFilter1" not in avm_wrapper.connection.services
    ):
        return

    await profile_coordinator.async_refresh()
    if not avm_wrapper.profiles_supported:
        return

    data_fritz = hass.data[FRITZ_DATA_KEY]

    @callback
    def update_avm_device() -> None:
        """Update the values of AVM device."""
        async_add_entities(
            _async_profile_select_entities_list(
                avm_wrapper, profile_coordinator, data_fritz
            )
        )

    entry.async_on_unload(
        async_dispatcher_connect(hass, avm_wrapper.signal_device_new, update_avm_device)
    )

    update_avm_device()


@callback
def _async_profile_select_entities_list(
    avm_wrapper: AvmWrapper,
    profile_coordinator: FritzProfileCoordinator,
    data_fritz: FritzData,
) -> list[FritzBoxProfileSelect]:
    """Return new profile select entities for tracked devices."""
    new_entities: list[FritzBoxProfileSelect] = []
    router_selects = data_fritz.profile_selects[avm_wrapper.unique_id]
    for mac, device in avm_wrapper.devices.items():
        if mac in router_selects:
            LOGGER.debug(
                "Skipping profile select creation for device %s", device.hostname
            )
            continue

        new_entities.append(
            FritzBoxProfileSelect(avm_wrapper, profile_coordinator, device)
        )
        router_selects.add(mac)

    LOGGER.debug("Creating %s profile selects", len(new_entities))
    return new_entities


class FritzBoxProfileSelect(CoordinatorEntity[FritzProfileCoordinator], SelectEntity):
    """Defines a FRITZ!Box Tools device access profile select."""

    entity_description = PROFILE_SELECT_DESCRIPTION
    _attr_has_entity_name = True

    def __init__(
        self,
        avm_wrapper: AvmWrapper,
        profile_coordinator: FritzProfileCoordinator,
        device: FritzDevice,
    ) -> None:
        """Init Fritz profile select."""
        super().__init__(profile_coordinator)
        self._avm_wrapper = avm_wrapper
        self._mac = device.mac_address
        self._formatted_mac = dr.format_mac(device.mac_address)
        self._attr_unique_id = f"{self._mac}_{avm_wrapper.unique_id}_internet_profile"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register entity for profile REST and main coordinator polling when added."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.register_select(self._formatted_mac))
        self.async_on_remove(
            self._avm_wrapper.async_add_listener(self._handle_coordinator_update)
        )

    @property
    def _is_guest_wlan(self) -> bool:
        """Return whether the device is on the guest network."""
        return self._formatted_mac in self._avm_wrapper.guest_wlan_macs

    @property
    def _guest_profile_name(self) -> str:
        """Return the localized guest profile name."""
        return self.coordinator.data["profiles"].get(
            GUEST_PROFILE_UID, DEFAULT_PROFILE_NAMES[GUEST_PROFILE_UID]
        )

    @property
    def _profiles_by_name(self) -> dict[str, str]:
        """Return profile name to UID mapping."""
        return {name: uid for uid, name in self.coordinator.data["profiles"].items()}

    @property
    @override
    def available(self) -> bool:
        """Return availability of the select."""
        return (
            super().available
            and self._avm_wrapper.last_update_success
            and bool(self.coordinator.data["profiles"])
            and self._mac in self._avm_wrapper.devices
            and self._formatted_mac in self.coordinator.data["mac_to_landevice"]
        )

    @property
    @override
    def current_option(self) -> str | None:
        """Return the currently active profile name."""
        profile_id = self.coordinator.data["mac_to_profile"].get(self._formatted_mac)
        if profile_id is None or (
            self._is_guest_wlan and profile_id == DEFAULT_PROFILE_UID
        ):
            return self._guest_profile_name if self._is_guest_wlan else None
        return self.coordinator.data["profiles"].get(profile_id)

    @property
    @override
    def options(self) -> list[str]:
        """Return the available profile options in canonical FRITZ!OS order."""
        excluded_uid = DEFAULT_PROFILE_UID if self._is_guest_wlan else GUEST_PROFILE_UID
        return [
            name
            for uid, name in self.coordinator.data["profiles"].items()
            if uid != excluded_uid
        ]

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the access profile on the FRITZ!Box."""
        profile_id = self._profiles_by_name[option]
        landevice_uid = self.coordinator.data["mac_to_landevice"][self._formatted_mac]
        await self.coordinator.async_set_device_profile(
            self._formatted_mac, landevice_uid, profile_id
        )
