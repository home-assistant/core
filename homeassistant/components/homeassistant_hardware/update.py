"""Home Assistant Hardware base firmware update entity."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any, cast, override

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import RaspberryPiFirmwareInfo
from ha_silabs_firmware_client import FirmwareManifest, FirmwareMetadata
from yarl import URL

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.restore_state import ExtraStoredData
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import FirmwareUpdateCoordinator
from .helpers import async_register_firmware_info_callback
from .util import (
    ApplicationType,
    FirmwareInfo,
    FlasherType,
    async_firmware_flashing_context,
    async_flash_silabs_firmware,
    async_get_flasher_cls,
    async_get_raspberry_pi_firmware_info,
    async_update_raspberry_pi_firmware,
    humanize_rpi_firmware_version,
    rpi_firmware_release_url,
)
from .z2m import async_track_z2m_firmware_info

_LOGGER = logging.getLogger(__name__)

type FirmwareChangeCallbackType = Callable[
    [ApplicationType | None, ApplicationType | None], None
]


@dataclass(kw_only=True, frozen=True)
class FirmwareUpdateEntityDescription(UpdateEntityDescription):
    """Describes Home Assistant Hardware firmware update entity."""

    version_parser: Callable[[str], str]
    fw_type: str | None
    version_key: str | None
    expected_firmware_type: ApplicationType | None
    firmware_name: str | None


@dataclass
class FirmwareUpdateExtraStoredData(ExtraStoredData):
    """Extra stored data for Home Assistant Hardware firmware update entity."""

    firmware_manifest: FirmwareManifest | None = None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {
            "firmware_manifest": (
                self.firmware_manifest.as_dict()
                if self.firmware_manifest is not None
                else None
            )
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FirmwareUpdateExtraStoredData:
        """Initialize the extra data from a dict."""
        if data["firmware_manifest"] is None:
            return cls(firmware_manifest=None)

        return cls(
            FirmwareManifest.from_json(
                data["firmware_manifest"],
                # This data is not technically part of the manifest
                # and is loaded externally
                url=URL(data["firmware_manifest"]["url"]),
                html_url=URL(data["firmware_manifest"]["html_url"]),
            )
        )


class BaseFirmwareUpdateEntity(
    CoordinatorEntity[FirmwareUpdateCoordinator], UpdateEntity
):
    """Base Home Assistant Hardware firmware update entity."""

    # Subclasses provide the mapping between firmware types and entity descriptions
    entity_description: FirmwareUpdateEntityDescription
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )
    _attr_has_entity_name = True
    _flasher_type: FlasherType

    def __init__(
        self,
        device: str,
        config_entry: ConfigEntry,
        update_coordinator: FirmwareUpdateCoordinator,
        entity_description: FirmwareUpdateEntityDescription,
    ) -> None:
        """Initialize the Hardware firmware update entity."""
        super().__init__(update_coordinator)

        self.entity_description = entity_description
        self._current_device = device
        self._config_entry = config_entry
        self._current_firmware_info: FirmwareInfo | None = None
        self._firmware_type_change_callbacks: set[FirmwareChangeCallbackType] = set()

        self._latest_manifest: FirmwareManifest | None = None
        self._latest_firmware: FirmwareMetadata | None = None

    def add_firmware_type_changed_callback(
        self,
        change_callback: FirmwareChangeCallbackType,
    ) -> CALLBACK_TYPE:
        """Add a callback for when the firmware type changes."""
        self._firmware_type_change_callbacks.add(change_callback)

        @callback
        def remove_callback() -> None:
            self._firmware_type_change_callbacks.discard(change_callback)

        return remove_callback

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        self.async_on_remove(
            async_register_firmware_info_callback(
                self.hass,
                self._current_device,
                self._firmware_info_callback,
            )
        )

        self.async_on_remove(
            self._config_entry.async_on_state_change(self._on_config_entry_change)
        )

        # Zigbee2MQTT holds the port, so its own report is the only way to
        # learn the installed version while it runs
        self.async_on_remove(
            async_track_z2m_firmware_info(self.hass, self._current_device)
        )

        if extra_data := await self.async_get_last_extra_data():
            hardware_extra_data = FirmwareUpdateExtraStoredData.from_dict(
                extra_data.as_dict()
            )
            self._latest_manifest = hardware_extra_data.firmware_manifest

        self._update_attributes()

        # Fetch firmware info early to avoid prolonged "unknown" state when the device
        # is initially set up
        if self._latest_manifest is None:
            await self.coordinator.async_request_refresh()

    @property
    @override
    def extra_restore_state_data(self) -> FirmwareUpdateExtraStoredData:
        """Return state data to be restored."""
        return FirmwareUpdateExtraStoredData(firmware_manifest=self._latest_manifest)

    @callback
    def _on_config_entry_change(self) -> None:
        """Handle config entry changes."""
        self._update_attributes()
        self.async_write_ha_state()

    @callback
    def _firmware_info_callback(self, firmware_info: FirmwareInfo) -> None:
        """Handle updated firmware info being pushed by an integration."""
        self._current_firmware_info = firmware_info

        # If the firmware type does not change, we can just update the attributes
        if (
            self._current_firmware_info.firmware_type
            == self.entity_description.expected_firmware_type
        ):
            self._update_attributes()
            self.async_write_ha_state()
            return

        # Otherwise, fire the firmware type change callbacks. They are expected to
        # replace the entity so there is no purpose in firing other callbacks.
        for change_callback in self._firmware_type_change_callbacks.copy():
            try:
                change_callback(
                    self.entity_description.expected_firmware_type,
                    self._current_firmware_info.firmware_type,
                )
            except Exception:
                _LOGGER.warning(
                    "Failed to call firmware type changed callback", exc_info=True
                )

    def _update_attributes(self) -> None:
        """Recompute the attributes of the entity."""
        self._attr_title = self.entity_description.firmware_name or "Unknown"

        if (
            self._current_firmware_info is None
            or self._current_firmware_info.firmware_version is None
        ):
            self._attr_installed_version = None
        else:
            self._attr_installed_version = self.entity_description.version_parser(
                self._current_firmware_info.firmware_version
            )

        self._latest_firmware = None
        self._attr_latest_version = None
        self._attr_release_summary = None
        self._attr_release_url = None

        if (
            self._latest_manifest is None
            or self.entity_description.fw_type is None
            or self.entity_description.version_key is None
        ):
            return

        try:
            self._latest_firmware = next(
                f
                for f in self._latest_manifest.firmwares
                if f.filename.startswith(self.entity_description.fw_type)
            )
        except StopIteration:
            pass
        else:
            version = cast(
                str, self._latest_firmware.metadata[self.entity_description.version_key]
            )
            self._attr_latest_version = self.entity_description.version_parser(version)
            self._attr_release_summary = self._latest_firmware.release_notes
            self._attr_release_url = str(self._latest_manifest.html_url)

    @override
    async def async_release_notes(self) -> str | None:
        """Return the changelog of every firmware version since the installed one."""
        if self._latest_firmware is None or self._current_firmware_info is None:
            return None

        # The parsed installed version cannot be used: for OpenThread it drops the
        # `SL-OPENTHREAD/` prefix and `_GitHub-<hash>` suffix of changelog versions
        return self._latest_firmware.release_notes_since(
            self._current_firmware_info.firmware_version
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._latest_manifest = self.coordinator.data
        self._update_attributes()
        self.async_write_ha_state()

    def _update_progress(self, offset: int, total_size: int) -> None:
        """Handle update progress."""

        # Firmware updates in ~30s so we still get responsive update progress even
        # without decimal places
        self._attr_update_percentage = round((offset * 100) / total_size)
        self.async_write_ha_state()

        # Switch to an indeterminate progress bar after installation is complete, since
        # we probe the firmware after flashing
        if offset == total_size:
            self._attr_update_percentage = None
            self.async_write_ha_state()

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update."""
        assert self._latest_firmware is not None
        assert self.entity_description.expected_firmware_type is not None

        # Start off by setting the progress bar to an indeterminate state
        self._attr_in_progress = True
        self._attr_update_percentage = None
        self.async_write_ha_state()

        fw_data = await self.coordinator.client.async_fetch_firmware(
            self._latest_firmware
        )

        try:
            async with async_firmware_flashing_context(
                self.hass, self._current_device, self._config_entry.domain
            ):
                firmware_info = await async_flash_silabs_firmware(
                    hass=self.hass,
                    device=self._current_device,
                    fw_data=fw_data,
                    flasher_cls=await async_get_flasher_cls(
                        self.hass, self._flasher_type
                    ),
                    expected_installed_firmware_type=self.entity_description.expected_firmware_type,
                    progress_callback=self._update_progress,
                )
        finally:
            self._attr_in_progress = False
            self.async_write_ha_state()

        self._firmware_info_callback(firmware_info)


class RaspberryPiFirmwareUpdateEntity(UpdateEntity):
    """Update entity for the Raspberry Pi firmware (bootloader EEPROM and VL805).

    There is no coordinator. The firmware state only changes after a reboot
    (which restarts Core and re-fetches at setup) or right after the install
    action (re-fetched in async_install), so polling would never show anything
    new. The board integration passes in the DeviceInfo so the entity ends up
    on that board's device.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES
    )
    _attr_translation_key = "rpi_firmware"

    def __init__(
        self,
        firmware: RaspberryPiFirmwareInfo,
        device_info: DeviceInfo,
        unique_id: str,
        board: str,
    ) -> None:
        """Initialize entity."""
        self._firmware = firmware
        self._attr_device_info = device_info
        self._attr_unique_id = unique_id
        self._board = board

    @property
    @override
    def installed_version(self) -> str | None:
        """Composite installed firmware version.

        Once an update is applied (update_pending), report the new version as
        installed so the entity reads "up to date". The running firmware only
        changes after the reboot, which the Supervisor flags with a
        REBOOT_REQUIRED repair.
        """
        if self._firmware.update_pending:
            return humanize_rpi_firmware_version(self._firmware.latest_version)
        return humanize_rpi_firmware_version(self._firmware.current_version)

    @property
    @override
    def latest_version(self) -> str | None:
        """Composite available firmware version."""
        return humanize_rpi_firmware_version(self._firmware.latest_version)

    @property
    @override
    def release_url(self) -> str | None:
        """Return the EEPROM release notes for this board's SoC."""
        return rpi_firmware_release_url(self._board)

    @override
    async def async_release_notes(self) -> str | None:
        """Return the pre-install warning and reboot notice as ha-alert boxes."""
        return (
            "<ha-alert alert-type='warning'>"
            "Do not interrupt the firmware flash. "
            "Power loss during the EEPROM update can render your device "
            "inoperable."
            "</ha-alert>\n\n"
            "<ha-alert alert-type='info'>"
            "A reboot is required after install for the new firmware to "
            "take effect."
            "</ha-alert>\n"
        )

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update."""
        await async_update_raspberry_pi_firmware(self.hass)
        # Re-fetch so the entity picks up update_pending and reads "up to date".
        try:
            refreshed = await async_get_raspberry_pi_firmware_info(self.hass)
        # pylint: disable-next=home-assistant-action-swallowed-exception
        except SupervisorError:
            # The update succeeded; keep the previous info until the next fetch.
            _LOGGER.exception(
                "Failed to refresh Raspberry Pi firmware info after update"
            )
            refreshed = None
        if refreshed is not None:
            self._firmware = refreshed
        self.async_write_ha_state()
