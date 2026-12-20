"""Support updates for SLZB-06 ESP32 and Zigbee firmwares."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, override

from pysmlight.const import Events as SmEvents
from pysmlight.models import Firmware, FirmwareList, Info
from pysmlight.sse import MessageEvent

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
)
from homeassistant.const import CONF_HOST, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, FIRMWARE_UPDATE_TIMEOUT, THREAD_TYPES, ZWAVE_TYPES
from .coordinator import SmConfigEntry, SmFirmwareUpdateCoordinator, SmFwData
from .entity import SmEntity

PARALLEL_UPDATES = 1

RADIO_FIRMWARE_KEYS: dict[int | None, str] = {
    0: "radio_zigbee_coordinator_firmware",
    1: "radio_zigbee_router_firmware",
    2: "radio_thread_rcp_firmware",
    4: "radio_zigbee_hub_firmware",
    5: "radio_zwave_eu_firmware",
    6: "radio_zwave_us_firmware",
    7: "radio_zwave_anz_firmware",
    8: "radio_thread_border_router_firmware",
}


def zigbee_firmware_list(data: SmFwData, idx: int) -> FirmwareList:
    """Get the Zigbee firmware catalog for a radio."""

    if idx < len(data.zb_firmware):
        return data.zb_firmware[idx]
    return []


@dataclass(frozen=True, kw_only=True)
class SmUpdateEntityDescription(UpdateEntityDescription):
    """Describes SMLIGHT SLZB-06 update entity."""

    installed_version: Callable[[Info, int], str | None]
    firmware_list: Callable[[SmFwData, int], FirmwareList]


CORE_UPDATE_ENTITY = SmUpdateEntityDescription(
    key="core_update",
    translation_key="core_update",
    installed_version=lambda x, idx: x.sw_version,
    firmware_list=lambda x, idx: x.esp_firmware,
)

ZB_UPDATE_ENTITY = SmUpdateEntityDescription(
    key="zigbee_update",
    translation_key="zigbee_update",
    installed_version=lambda x, idx: x.radios[idx].zb_version,
    firmware_list=zigbee_firmware_list,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SMLIGHT update entities."""
    coordinator = entry.runtime_data.firmware

    # updates not available for legacy API, user will get repair to update externally
    if coordinator.legacy_api == 2:
        return

    entities = [SmUpdateEntity(coordinator, CORE_UPDATE_ENTITY)]
    radios = coordinator.data.info.radios

    entities.extend(
        SmUpdateEntity(coordinator, ZB_UPDATE_ENTITY, idx)
        for idx, radio in enumerate(radios)
        if radio.zb_type != -1
    )

    async_add_entities(entities)


class SmUpdateEntity(SmEntity, UpdateEntity):
    """Representation for SLZB-06 update entities."""

    coordinator: SmFirmwareUpdateCoordinator
    entity_description: SmUpdateEntityDescription
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
        | UpdateEntityFeature.SPECIFIC_VERSION
    )

    def __init__(
        self,
        coordinator: SmFirmwareUpdateCoordinator,
        description: SmUpdateEntityDescription,
        idx: int = 0,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)

        self.entity_description = description
        device = description.key + (f"_{idx}" if idx else "")
        self._attr_unique_id = f"{coordinator.unique_id}-{device}"

        self._finished_event = asyncio.Event()
        self._update_error = False
        self._firmware: Firmware | None = None
        self._unload: list[Callable[[], None]] = []
        self.idx = idx

        radios = coordinator.data.info.radios
        if len(radios) > 1 and description.key == "zigbee_update":
            self._attr_translation_key = RADIO_FIRMWARE_KEYS.get(
                radios[idx].zb_type, "radio_firmware"
            )
            self._attr_translation_placeholders = {"radio": str(idx + 1)}
        elif idx < len(radios) and radios[idx].zb_type in ZWAVE_TYPES:
            if description.key == "zigbee_update":
                self._attr_translation_key = "z_wave_update"
        elif (
            idx < len(radios)
            and radios[idx].zb_type in THREAD_TYPES
            and description.key == "zigbee_update"
        ):
            self._attr_translation_key = "thread_update"

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        self._handle_coordinator_update()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle coordinator update callbacks."""
        firmware_list = self.entity_description.firmware_list(
            self.coordinator.data, self.idx
        )
        self._firmware = firmware_list[0] if firmware_list else None
        self.async_write_ha_state()

    def _get_firmware(self, version: str) -> Firmware:
        """Find a firmware version in the catalog of the device channel."""
        if version == self.installed_version:
            # The reboot wait in async_install relies on the version changing.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="firmware_version_already_installed",
                translation_placeholders={
                    "version": version,
                    "device_name": str(self.name),
                },
            )
        firmware_list = self.entity_description.firmware_list(
            self.coordinator.data, self.idx
        )
        for firmware in firmware_list:
            if firmware.ver == version:
                return firmware
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="firmware_version_not_found",
            translation_placeholders={
                "version": version,
                "device_name": str(self.name),
            },
        )

    @property
    @override
    def installed_version(self) -> str | None:
        """Version installed.."""
        data = self.coordinator.data

        return self.entity_description.installed_version(data.info, self.idx)

    @property
    @override
    def latest_version(self) -> str | None:
        """Latest version available for install."""

        return self._firmware.ver if self._firmware else None

    def register_callbacks(self) -> None:
        """Register callbacks for SSE update events."""
        self._unload.append(
            self.coordinator.client.sse.register_callback(
                SmEvents.ZB_FW_prgs, self._update_progress
            )
        )
        self._unload.append(
            self.coordinator.client.sse.register_callback(
                SmEvents.FW_UPD_done, self._update_finished
            )
        )
        if self.coordinator.legacy_api == 1:
            self._unload.append(
                self.coordinator.client.sse.register_callback(
                    SmEvents.ESP_UPD_done, self._update_finished
                )
            )
        self._unload.append(
            self.coordinator.client.sse.register_callback(
                SmEvents.ZB_FW_err, self._update_failed
            )
        )

    @override
    def release_notes(self) -> str | None:
        """Return release notes for firmware."""
        if "zigbee" in self.entity_description.key:
            radio_desc = "Zigbee"
            radios = self.coordinator.data.info.radios
            if self.idx < len(radios):
                radio = radios[self.idx]
                if radio.zb_type in ZWAVE_TYPES:
                    radio_desc = "Z-Wave"
                elif radio.zb_type in THREAD_TYPES:
                    radio_desc = "Thread"
                elif radio.zb_hw and "EFR32" in radio.zb_hw:
                    radio_desc = "EZSP"
                elif radio.zb_hw and "CC2" in radio.zb_hw:
                    radio_desc = "ZNP"
            notes = f"### {radio_desc} Firmware\n\n"
        else:
            notes = "### Core Firmware\n\n"

        if self._firmware and self._firmware.notes:
            notes += self._firmware.notes
            return notes

        return None

    @callback
    def _update_progress(self, event: MessageEvent) -> None:
        """Update install progress on event."""

        progress = int(event.data)
        self._attr_update_percentage = progress
        self.async_write_ha_state()

    def _update_done(self) -> None:
        """Handle cleanup for update done."""
        self._finished_event.set()

        for remove_cb in self._unload:
            remove_cb()
        self._unload.clear()

        self._attr_in_progress = False
        self._attr_update_percentage = None
        self.async_write_ha_state()

    @callback
    def _update_finished(self, event: MessageEvent) -> None:
        """Handle event for update finished."""

        self._update_done()

    @callback
    def _update_failed(self, event: MessageEvent) -> None:
        """Notify the install task of a failure without interrupting the listener."""
        self._update_error = True
        self._update_done()

    def _firmware_update_error(self, translation_key: str) -> HomeAssistantError:
        """Create an install error for this firmware."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders={"device_name": str(self.name)},
        )

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install firmware update."""

        firmware = (
            self._get_firmware(version) if version is not None else self._firmware
        )

        if not self.coordinator.in_progress and firmware:
            self.coordinator.in_progress = True
            self._attr_in_progress = True
            self._attr_update_percentage = None
            self._update_error = False
            self.register_callbacks()

            try:
                accepted = await self.coordinator.async_execute_command(
                    self.coordinator.client.fw_update, firmware, self.idx
                )
                if not accepted:
                    raise self._firmware_update_error("firmware_update_failed")

                # SSE can miss the completion event; the version check below decides.
                with suppress(TimeoutError):
                    async with asyncio.timeout(FIRMWARE_UPDATE_TIMEOUT):
                        await self._finished_event.wait()

                # allow time for SLZB-06 to reboot before updating coordinator data
                try:
                    async with asyncio.timeout(180):
                        while (
                            self.coordinator.in_progress
                            and not self._update_error
                            and self.installed_version != firmware.ver
                        ):
                            await self.coordinator.async_refresh()
                            await asyncio.sleep(1)
                except TimeoutError as err:
                    if self._update_error:
                        raise self._firmware_update_error(
                            "firmware_update_failed"
                        ) from err
                    # The last poll can see the new version just before the deadline.
                    if self.installed_version == firmware.ver:
                        return
                    if not self._finished_event.is_set():
                        raise self._firmware_update_error(
                            "firmware_update_timeout"
                        ) from err
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="reboot_timeout",
                        translation_placeholders={
                            "hostname": self.coordinator.config_entry.data[CONF_HOST],
                        },
                    ) from err

                if self._update_error:
                    raise self._firmware_update_error("firmware_update_failed")
            finally:
                self._update_done()
                self.coordinator.in_progress = False
                self._finished_event.clear()
