"""Support for update entities."""

from asyncio import shield, sleep, timeout
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, cast, override

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
    UpdateReleaseNotesMessage,
    UpdateReleaseNotesMessageSeverity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import (
    ATTR_ROUTERBOARD_FIRMWARE,
    ATTR_SYSTEM_FIRMWARE,
    BACKUP,
    DOMAIN,
    MIKROTIK_SERVICES,
    REBOOT,
    ROUTERBOARD,
    ROUTERBOARD_UPDATE,
    UPDATE,
)
from .coordinator import MikrotikConfigEntry
from .entity import MikrotikEntity
from .utils import mikrotik_config_entry_errors

PARALLEL_UPDATES = 1
REBOOT_CONFIRM_TIMEOUT = 180
REBOOT_CONFIRM_INTERVAL = 10


@dataclass(frozen=True, kw_only=True)
class MikrotikUpdateEntityDescription(UpdateEntityDescription):
    """Shared Mikrotik Update entity description."""

    release_notes: str | None = None
    supported_features: UpdateEntityFeature
    path: str
    installed_version: str
    latest_version: str


UPDATES = {
    MikrotikUpdateEntityDescription(
        key="fw-update",
        translation_key="firmware_update",
        device_class=UpdateDeviceClass.FIRMWARE,
        entity_category=EntityCategory.CONFIG,
        supported_features=UpdateEntityFeature.INSTALL | UpdateEntityFeature.BACKUP,
        path=UPDATE,
        installed_version=ATTR_SYSTEM_FIRMWARE,
        latest_version="latest-version",
        release_notes="https://cdn.mikrotik.com/routeros/{version}/CHANGELOG",
    ),
    MikrotikUpdateEntityDescription(
        key=ROUTERBOARD_UPDATE,
        translation_key="routerboard_update",
        device_class=UpdateDeviceClass.FIRMWARE,
        entity_category=EntityCategory.CONFIG,
        supported_features=UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.RELEASE_NOTES,
        release_notes_messages=(
            UpdateReleaseNotesMessage(
                translation_domain=DOMAIN,
                translation_key="routerboard_reboot",
                severity=UpdateReleaseNotesMessageSeverity.WARNING,
            ),
        ),
        path=ROUTERBOARD,
        installed_version=ATTR_ROUTERBOARD_FIRMWARE,
        latest_version="upgrade-firmware",
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MikrotikConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Mikrotik update entities."""

    coordinator = entry.runtime_data

    update_list = [
        MikrotikUpdateEntity(coordinator, update_desc)
        for update_desc in UPDATES
        if update_desc.path in coordinator.api.system
    ]

    async_add_entities(update_list)


class MikrotikUpdateEntity(MikrotikEntity, UpdateEntity):
    """Mixin for update entity specific attributes."""

    entity_description: MikrotikUpdateEntityDescription

    @property
    @override
    def supported_features(self) -> UpdateEntityFeature:
        """Flag supported features."""
        return self.entity_description.supported_features

    @property
    def _device_path_info(self) -> dict[str, Any]:
        return cast(
            dict[str, Any], self.coordinator.api.system[self.entity_description.path]
        )

    @property
    @override
    def installed_version(self) -> str | None:
        """Version currently in use."""
        return self._device_path_info.get(self.entity_description.installed_version)

    @property
    @override
    def latest_version(self) -> str | None:
        """Latest version available for install."""
        if latest_version := self._device_path_info.get(
            self.entity_description.latest_version
        ):
            return cast(str | None, latest_version)
        return self._device_path_info.get(self.entity_description.installed_version)

    @property
    @override
    def release_url(self) -> str | None:
        """URL to the full release notes of the latest version available."""
        if self.entity_description.release_notes:
            return str(self.entity_description.release_notes).format(
                version=self.latest_version
            )
        return None

    @override
    async def async_release_notes(self) -> str | None:
        """Return no changelog; the reboot warning is a release notes message."""
        return None

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update."""
        await self.coordinator.async_run_install(self._async_install_update(backup))

    async def _async_install_update(self, backup: bool) -> None:
        """Complete the device-side installation and confirm activation."""
        target_version = self.latest_version
        if TYPE_CHECKING:
            assert target_version is not None
        with mikrotik_config_entry_errors():
            if backup:
                await self.hass.async_add_executor_job(
                    self.coordinator.api.command,
                    MIKROTIK_SERVICES[BACKUP],
                )
            await self.hass.async_add_executor_job(
                self.coordinator.api.command,
                MIKROTIK_SERVICES[self.entity_description.key],
            )
            if self.entity_description.key == ROUTERBOARD_UPDATE:
                with suppress(UpdateFailed):
                    await self.hass.async_add_executor_job(
                        partial(
                            self.coordinator.api.command,
                            MIKROTIK_SERVICES[REBOOT],
                            retry_on_disconnect=False,
                        ),
                    )
                try:
                    await self._async_confirm_routerboard_update(target_version)
                except TimeoutError as err:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="reboot_not_confirmed",
                    ) from err

    async def _async_confirm_routerboard_update(self, target_version: str) -> None:
        """Refresh until the new firmware is confirmed, even without polling."""
        async with timeout(REBOOT_CONFIRM_TIMEOUT):
            while True:
                await sleep(REBOOT_CONFIRM_INTERVAL)
                # A cancelled executor await does not stop its worker.
                await shield(
                    self.hass.async_create_background_task(
                        self.coordinator.async_refresh(),
                        "Confirm RouterBOARD firmware activation",
                    )
                )
                if (
                    self.coordinator.last_update_success
                    and self.installed_version == target_version
                ):
                    return
