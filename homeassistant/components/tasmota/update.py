"""Update entity for Tasmota."""

from functools import partial
import re
from typing import override

from hatasmota.update import TasmotaFirmware, TasmotaUpdate, TasmotaUpdateConfig

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import Event, HassJobType, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceEntry
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_device_registry_updated_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DATA_REMOVE_DISCOVER_COMPONENT, DOMAIN
from .coordinator import TasmotaConfigEntry, TasmotaLatestReleaseUpdateCoordinator
from .discovery import TASMOTA_DISCOVERY_DEVICE_DISCOVERED


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: TasmotaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Tasmota update entities.

    The update entity is only offered while a device runs an official release
    build, as reported in STATUS2. For self-built or development firmware the
    latest Tasmota release is not relevant.
    """
    runtime_data = config_entry.runtime_data

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    added_macs: set[str] = set()
    tasmota_updates: dict[str, TasmotaUpdate] = {}
    device_macs: dict[str, str] = {}

    @callback
    def async_firmware_updated(mac: str, firmware: TasmotaFirmware | None) -> None:
        """Add or remove the update entity when the device reports its firmware."""
        if config_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
            # The platforms are unloaded before the subscriptions are dropped
            return
        if firmware is None or not firmware.is_release:
            added_macs.discard(mac)
            if entity_id := entity_registry.async_get_entity_id(
                Platform.UPDATE, DOMAIN, dr.format_mac(mac)
            ):
                entity_registry.async_remove(entity_id)
            return
        if mac not in added_macs and (
            device := device_registry.async_get_device_by_connection(
                (CONNECTION_NETWORK_MAC, mac), config_entry.entry_id
            )
        ):
            added_macs.add(mac)
            entity = TasmotaUpdateEntity(runtime_data.coordinator, device, mac)
            entity.async_on_remove(lambda: added_macs.discard(mac))
            async_add_entities([entity])

    async def async_device_discovered(
        mac: str, update_config: TasmotaUpdateConfig
    ) -> None:
        """Follow the firmware of a discovered Tasmota device."""
        if (tasmota_update := tasmota_updates.get(mac)) is None:
            device = device_registry.async_get_device_by_connection(
                (CONNECTION_NETWORK_MAC, mac), config_entry.entry_id
            )
            if device is None:
                return
            device_macs[device.id] = mac
            tasmota_update = TasmotaUpdate(
                config=update_config, mqtt_client=runtime_data.mqtt_client
            )
            tasmota_update.set_on_state_callback(partial(async_firmware_updated, mac))
            tasmota_updates[mac] = tasmota_update
            await tasmota_update.subscribe_topics()
        elif not tasmota_update.config_same(update_config):
            tasmota_update.config_update(update_config)
            await tasmota_update.subscribe_topics()
        if tasmota_update.deep_sleep_enabled:
            # Devices with deep sleep enabled are not polled when they come online,
            # but they send their discovery message each time they wake up
            await tasmota_update.poll_status()

    @callback
    def async_device_removed(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        """Stop following the firmware of a removed device."""
        if (mac := device_macs.pop(event.data["device_id"], None)) is not None and (
            tasmota_update := tasmota_updates.pop(mac, None)
        ) is not None:
            config_entry.async_create_task(hass, tasmota_update.unsubscribe_topics())

    @callback
    def async_device_removed_filter(
        event_data: dr.EventDeviceRegistryUpdatedData,
    ) -> bool:
        """Filter device registry events for removed devices."""
        return event_data["action"] == "remove"

    async def async_unsubscribe_all() -> None:
        """Stop following the firmware of all devices."""
        for tasmota_update in tasmota_updates.values():
            await tasmota_update.unsubscribe_topics()
        tasmota_updates.clear()
        device_macs.clear()

    config_entry.async_on_unload(
        hass.bus.async_listen(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            async_device_removed,
            event_filter=async_device_removed_filter,
        )
    )
    config_entry.async_on_unload(async_unsubscribe_all)

    hass.data[DATA_REMOVE_DISCOVER_COMPONENT.format(Platform.UPDATE)] = (
        async_dispatcher_connect(
            hass,
            TASMOTA_DISCOVERY_DEVICE_DISCOVERED,
            async_device_discovered,
        )
    )


class TasmotaUpdateEntity(
    CoordinatorEntity[TasmotaLatestReleaseUpdateCoordinator], UpdateEntity
):
    """Representation of a Tasmota update entity."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_has_entity_name = True
    _attr_title = "Tasmota firmware"
    _attr_supported_features = UpdateEntityFeature.RELEASE_NOTES

    def __init__(
        self,
        coordinator: TasmotaLatestReleaseUpdateCoordinator,
        device_entry: DeviceEntry,
        mac: str,
    ) -> None:
        """Initialize the Tasmota update entity."""
        super().__init__(coordinator=coordinator)
        self._device_id = device_entry.id
        self._attr_installed_version = device_entry.sw_version
        self._attr_device_info = dr.DeviceInfo(connections=device_entry.connections)
        self._attr_unique_id = dr.format_mac(mac)

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to device-registry updates for firmware changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_device_registry_updated_event(
                self.hass,
                self._device_id,
                self._handle_device_registry_update,
                job_type=HassJobType.Callback,
            )
        )

    @callback
    def _handle_device_registry_update(
        self, event: Event[dr.EventDeviceRegistryUpdatedData]
    ) -> None:
        """Refresh state when the device's firmware version changes."""
        if (
            event.data["action"] != "update"
            or "sw_version" not in event.data["changes"]
        ):
            return
        if device := dr.async_get(self.hass).async_get(
            self._device_id, include_child_devices=False
        ):
            self._attr_installed_version = device.sw_version
            self.async_write_ha_state()

    @property
    @override
    def latest_version(self) -> str | None:
        """Return the latest version."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.tag_name.removeprefix("v")

    @property
    @override
    def release_url(self) -> str | None:
        """Return the release URL."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.html_url

    @property
    @override
    def release_summary(self) -> str | None:
        """Return the release summary."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.name

    @override
    async def async_release_notes(self) -> str | None:
        """Return full release notes."""
        if not self.coordinator.data or not self.coordinator.data.body:
            return None
        # Remove the picture tag, it uses relative URLs that won't work in the UI
        return re.sub(
            r"^<picture>.*?</picture>", "", self.coordinator.data.body, flags=re.DOTALL
        )
