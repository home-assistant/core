"""Representation of Z-Wave updates."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, cast, override

from awesomeversion import AwesomeVersion
from zwave_js_server.exceptions import BaseZwaveJSServerError, FailedZWaveCommand
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.firmware import (
    FirmwareUpdateInfo,
    FirmwareUpdateProgress,
    FirmwareUpdateResult,
)
from zwave_js_server.model.node.firmware import NodeFirmwareUpdateInfo

from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
    UpdateReleaseNotesMessage,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import ExtraStoredData

from .const import API_KEY_FIRMWARE_UPDATE_SERVICE, DOMAIN, LOGGER
from .entity import ZWaveNodeBaseEntity, ZWaveNodeDiscoveryInfo
from .helpers import is_firmware_update_supported
from .models import ZwaveJSConfigEntry, ZWaveNodeDiscoverySchema

PARALLEL_UPDATES = 0

UPDATE_DELAY_STRING = "delay"
UPDATE_DELAY_INTERVAL = 15  # In seconds
ATTR_LATEST_VERSION_FIRMWARE = "latest_version_firmware"

RELEASE_NOTES_MESSAGE_SLEEPING_DEVICE = UpdateReleaseNotesMessage(
    translation_domain=DOMAIN,
    translation_key="sleeping_device",
)


class FirmwareInstallCoordinator:
    """Run node firmware installs in parallel and the controller install alone."""

    def __init__(self) -> None:
        """Initialize the coordinator."""
        self._condition = asyncio.Condition()
        self._node_installs = 0
        self._controller_install = False

    @asynccontextmanager
    async def node_install(self) -> AsyncIterator[None]:
        """Run a node firmware install."""
        # Fail right away because the driver restarts after a controller update
        if self._controller_install:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="controller_firmware_update_in_progress",
            )
        self._node_installs += 1
        try:
            yield
        finally:
            async with self._condition:
                self._node_installs -= 1
                self._condition.notify_all()

    @asynccontextmanager
    async def controller_install(self) -> AsyncIterator[None]:
        """Run the controller firmware install once no node install is running."""
        # Yield once so node installs from the same service call start first
        await asyncio.sleep(0)
        async with self._condition:
            await self._condition.wait_for(lambda: self._node_installs == 0)
            self._controller_install = True
        try:
            yield
        finally:
            self._controller_install = False


@dataclass(frozen=True, kw_only=True)
class ZWaveUpdateEntityDescription(UpdateEntityDescription):
    """Class describing Z-Wave update entity."""

    install_slot: Callable[
        [FirmwareInstallCoordinator], AbstractAsyncContextManager[None]
    ]
    install_method: Callable[
        [ZWaveFirmwareUpdateEntity, FirmwareUpdateInfo],
        Awaitable[FirmwareUpdateResult],
    ]
    progress_method: Callable[[ZWaveFirmwareUpdateEntity], Callable[[], None]]
    finished_method: Callable[[ZWaveFirmwareUpdateEntity], Callable[[], None]]


CONTROLLER_UPDATE_ENTITY_DESCRIPTION = ZWaveUpdateEntityDescription(
    key="controller_firmware_update",
    install_slot=lambda coordinator: coordinator.controller_install(),
    install_method=(
        lambda entity, firmware_update_info: entity.driver.async_firmware_update_otw(
            update_info=firmware_update_info
        )
    ),
    progress_method=lambda entity: entity.driver.on(
        "firmware update progress", entity.update_progress
    ),
    finished_method=lambda entity: entity.driver.on(
        "firmware update finished", entity.update_finished
    ),
)
NODE_UPDATE_ENTITY_DESCRIPTION = ZWaveUpdateEntityDescription(
    key="node_firmware_update",
    install_slot=lambda coordinator: coordinator.node_install(),
    install_method=(
        lambda entity, firmware_update_info: (
            entity.driver.controller.async_firmware_update_ota(
                entity.node, cast(NodeFirmwareUpdateInfo, firmware_update_info)
            )
        )
    ),
    progress_method=lambda entity: entity.node.on(
        "firmware update progress", entity.update_progress
    ),
    finished_method=lambda entity: entity.node.on(
        "firmware update finished", entity.update_finished
    ),
)


@dataclass
class ZWaveFirmwareUpdateExtraStoredData(ExtraStoredData):
    """Extra stored data for Z-Wave node firmware update entity."""

    latest_version_firmware: FirmwareUpdateInfo | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {
            ATTR_LATEST_VERSION_FIRMWARE: self.latest_version_firmware.to_dict()
            if self.latest_version_firmware
            else None
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ZWaveFirmwareUpdateExtraStoredData:
        """Initialize the extra data from a dict."""
        # If there was no firmware info stored, or if it's stale info, we don't restore
        # anything.
        if (
            not (firmware_dict := data[ATTR_LATEST_VERSION_FIRMWARE])
            or "normalizedVersion" not in firmware_dict
        ):
            return cls(None)

        return cls(FirmwareUpdateInfo.from_dict(firmware_dict))


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave update entity from config entry."""
    client = config_entry.runtime_data.client
    beta_firmware_node_ids = config_entry.runtime_data.beta_firmware_node_ids
    cnt: Counter = Counter()
    install_coordinator = FirmwareInstallCoordinator()

    @callback
    def async_add_node_update(info: ZWaveNodeDiscoveryInfo) -> None:
        """Add Z-Wave node update entity."""
        # Delay the first update of each entity to avoid spamming the firmware server.
        # Maintain a counter to schedule first update in UPDATE_DELAY_INTERVAL
        # second increments.
        cnt[UPDATE_DELAY_STRING] += 1
        delay = timedelta(seconds=(cnt[UPDATE_DELAY_STRING] * UPDATE_DELAY_INTERVAL))
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        # The entity class is not taken from the discovery info, since the firmware
        # update entity needs extra arguments.
        async_add_entities(
            [
                ZWaveFirmwareUpdateEntity(
                    config_entry,
                    driver,
                    info,
                    delay=delay,
                    install_coordinator=install_coordinator,
                    beta_firmware_node_ids=beta_firmware_node_ids,
                )
            ]
        )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_node_{UPDATE_DOMAIN}",
            async_add_node_update,
        )
    )


class ZWaveFirmwareUpdateEntity(ZWaveNodeBaseEntity, UpdateEntity):
    """Representation of a firmware update entity."""

    entity_description: ZWaveUpdateEntityDescription
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.RELEASE_NOTES
        | UpdateEntityFeature.PROGRESS
    )
    _remove_on_reinterview = True

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZWaveNodeDiscoveryInfo,
        *,
        delay: timedelta,
        install_coordinator: FirmwareInstallCoordinator,
        beta_firmware_node_ids: set[int],
    ) -> None:
        """Initialize a Z-Wave device firmware update entity."""
        super().__init__(config_entry, driver, info)
        self._latest_version_firmware: FirmwareUpdateInfo | None = None
        self._poll_unsub: Callable[[], None] | None = None
        self._progress_unsub: Callable[[], None] | None = None
        self._finished_unsub: Callable[[], None] | None = None
        self._finished_event = asyncio.Event()
        self._result: FirmwareUpdateResult | None = None
        self._delay: Final[timedelta] = delay
        self._install_coordinator = install_coordinator
        self._beta_firmware_node_ids = beta_firmware_node_ids
        # Checks must run one at a time, so only one daily check is scheduled.
        # Toggling the beta firmware switch quickly starts overlapping checks.
        self._update_lock = asyncio.Lock()
        self._removed = False

        # Entity class attributes
        self._attr_name = "Firmware"
        self._attr_installed_version = info.node.firmware_version

    @property
    @override
    def extra_restore_state_data(self) -> ZWaveFirmwareUpdateExtraStoredData:
        """Return ZWave Node Firmware Update specific state data to be restored."""
        return ZWaveFirmwareUpdateExtraStoredData(self._latest_version_firmware)

    @callback
    def update_progress(self, event: dict[str, Any]) -> None:
        """Update install progress on event."""
        progress: FirmwareUpdateProgress = event["firmware_update_progress"]
        if not self._latest_version_firmware:
            return
        self._attr_in_progress = True
        self._attr_update_percentage = int(progress.progress)
        self.async_write_ha_state()

    @callback
    def update_finished(self, event: dict[str, Any]) -> None:
        """Update install progress on event."""
        result: FirmwareUpdateResult = event["firmware_update_finished"]
        self._result = result
        self._finished_event.set()

    @callback
    def _unsub_firmware_events_and_reset_progress(
        self, write_state: bool = True
    ) -> None:
        """Unsubscribe from firmware events and reset update install progress."""
        if self._progress_unsub:
            self._progress_unsub()
            self._progress_unsub = None

        if self._finished_unsub:
            self._finished_unsub()
            self._finished_unsub = None

        self._result = None
        self._finished_event.clear()
        self._attr_in_progress = False
        self._attr_update_percentage = None
        if write_state:
            self.async_write_ha_state()

    async def _async_update(self, _: HomeAssistant | datetime | None = None) -> None:
        """Update the entity."""
        async with self._update_lock:
            # Checks must not run once the entity is removed. This covers checks
            # queued behind the lock and timers that fire after the removal.
            if self._removed:
                return
            await self._async_check_for_updates()

    async def _async_check_for_updates(self) -> None:
        """Check for firmware updates and schedule the next check."""
        if self._poll_unsub:
            self._poll_unsub()
            self._poll_unsub = None

        # Push the check to the next day while hass is starting, so the offsets
        # between the nodes stay. Also skip it during an install, because the
        # offered firmware must not change until the install ends.
        if self.hass.state is not CoreState.running or self._attr_in_progress:
            # Drop a restored beta offer now, because the check waits a day
            if not self._attr_in_progress:
                self._async_drop_beta_firmware()
            self._poll_unsub = async_call_later(
                self.hass, timedelta(days=1), self._async_update
            )
            return

        all_updates: list[NodeFirmwareUpdateInfo] | None = None
        try:
            # Request beta firmware too and drop it unless the beta firmware
            # switch for this node is on
            all_updates = (
                await self.driver.controller.async_get_available_firmware_updates(
                    self.node, API_KEY_FIRMWARE_UPDATE_SERVICE, True
                )
            )
        except FailedZWaveCommand as err:
            LOGGER.debug(
                "Failed to get firmware updates for node %s: %s",
                self.node.node_id,
                err,
            )
        finally:
            # Skip the daily check for an entity removed during the request
            if not self._removed:
                self._poll_unsub = async_call_later(
                    self.hass, timedelta(days=1), self._async_update
                )

        # Drop the result if the entity was removed or an install started
        # during the request
        if self._removed or self.in_progress:
            return

        if all_updates is None:
            self._async_drop_beta_firmware()
            return

        include_beta = self.node.node_id in self._beta_firmware_node_ids

        # If we have an available firmware update that is a higher version than
        # what's on the node, we should advertise it, otherwise the installed
        # version is the latest.
        latest_firmware = max(
            (
                update
                for update in all_updates
                if include_beta or update.channel == "stable"
            ),
            key=lambda x: AwesomeVersion(x.version),
            default=None,
        )
        if latest_firmware is not None and AwesomeVersion(
            latest_firmware.version
        ) > AwesomeVersion(self.node.firmware_version):
            self._latest_version_firmware = latest_firmware
            self._attr_latest_version = latest_firmware.version
            self.async_write_ha_state()
        else:
            self._latest_version_firmware = None
            if self._attr_latest_version != self._attr_installed_version:
                self._attr_latest_version = self._attr_installed_version
                self.async_write_ha_state()

    @callback
    def _async_drop_beta_firmware(self) -> None:
        """Stop offering beta firmware unless the beta firmware switch is on."""
        # The entity then shows no update until the next successful check, even
        # when an older stable update exists
        if (
            self.node.node_id not in self._beta_firmware_node_ids
            and self._latest_version_firmware is not None
            and self._latest_version_firmware.channel != "stable"
        ):
            self._latest_version_firmware = None
            self._attr_latest_version = self._attr_installed_version
            self.async_write_ha_state()

    @property
    @override
    def release_notes_messages(self) -> tuple[UpdateReleaseNotesMessage, ...]:
        """Messages shown before the release notes."""
        if not self.node.can_sleep:
            return ()
        if wakeup := (self.node.device_config.metadata.wakeup or "").strip():
            return (
                UpdateReleaseNotesMessage(
                    translation_domain=DOMAIN,
                    translation_key="sleeping_device_wakeup",
                    translation_placeholders={"wakeup_instructions": wakeup},
                ),
            )
        return (RELEASE_NOTES_MESSAGE_SLEEPING_DEVICE,)

    @override
    async def async_release_notes(self) -> str | None:
        """Get release notes."""
        if self._latest_version_firmware is None:
            return None
        return self._latest_version_firmware.changelog

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update."""
        firmware = self._latest_version_firmware
        assert firmware
        self._unsub_firmware_events_and_reset_progress(False)
        self._attr_in_progress = True
        self._attr_update_percentage = None
        self.async_write_ha_state()

        try:
            async with self.entity_description.install_slot(self._install_coordinator):
                await self._async_install_firmware(firmware)
        except HomeAssistantError:
            self._unsub_firmware_events_and_reset_progress()
            # Run the checks that were skipped during the install
            self.hass.async_create_task(self._async_update())
            raise

        # If we get here, all files were installed successfully
        self._attr_installed_version = self._attr_latest_version = firmware.version
        self._latest_version_firmware = None
        self._unsub_firmware_events_and_reset_progress()

    async def _async_install_firmware(self, firmware: FirmwareUpdateInfo) -> None:
        """Install the firmware and wait until the update finishes."""
        self._progress_unsub = self.entity_description.progress_method(self)
        self._finished_unsub = self.entity_description.finished_method(self)

        try:
            await self.entity_description.install_method(self, firmware)
        except BaseZwaveJSServerError as err:
            raise HomeAssistantError(err) from err

        # We need to block until we receive the `firmware update finished` event
        await self._finished_event.wait()
        assert self._result is not None

        # If the update was not successful, we should throw an error
        # to let the user know
        if not self._result.success:
            error_msg = self._result.status.name.replace("_", " ").title()
            raise HomeAssistantError(error_msg)

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()

        # Make sure these variables are set for the elif evaluation
        state = None
        latest_version = None

        # If we have a complete previous state, use that to set the latest version
        if (
            (state := await self.async_get_last_state())
            and (
                latest_version := state.attributes.get(
                    UpdateEntityStateAttribute.LATEST_VERSION
                )
            )
            is not None
            and (extra_data := await self.async_get_last_extra_data())
            and (
                latest_version_firmware := ZWaveFirmwareUpdateExtraStoredData.from_dict(
                    extra_data.as_dict()
                ).latest_version_firmware
            )
        ):
            self._attr_latest_version = latest_version
            self._latest_version_firmware = latest_version_firmware
        # If we have no state or latest version to restore, or the latest version is
        # the same as the installed version, we can set the latest
        # version to installed so that the entity starts as off. If we have partial
        # restore data due to an upgrade to an HA version where this feature is released
        # from one that is not the entity will start in an unknown state until we can
        # correct on next update
        elif (
            not state
            or not latest_version
            or latest_version == self._attr_installed_version
        ):
            self._attr_latest_version = self._attr_installed_version

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{DOMAIN}_{self._base_unique_id}_beta_firmware_changed",
                self._async_update,
            )
        )

        # Spread updates out in 15 second increments
        # to avoid spamming the firmware server
        self.async_on_remove(
            async_call_later(self.hass, self._delay, self._async_update)
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Call when entity will be removed."""
        self._removed = True
        if self._poll_unsub:
            self._poll_unsub()
            self._poll_unsub = None

        self._unsub_firmware_events_and_reset_progress(False)


NODE_DISCOVERY_SCHEMAS: list[ZWaveNodeDiscoverySchema] = [
    ZWaveNodeDiscoverySchema(
        platform=Platform.UPDATE,
        entity_class=ZWaveFirmwareUpdateEntity,
        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        unique_id_suffix="firmware_update",
        is_controller_node=True,
        entity_description=CONTROLLER_UPDATE_ENTITY_DESCRIPTION,
        node_filter=is_firmware_update_supported,
        discover_on_ready=True,
    ),
    ZWaveNodeDiscoverySchema(
        platform=Platform.UPDATE,
        entity_class=ZWaveFirmwareUpdateEntity,
        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        unique_id_suffix="firmware_update",
        is_controller_node=False,
        entity_description=NODE_UPDATE_ENTITY_DESCRIPTION,
        node_filter=is_firmware_update_supported,
        discover_on_ready=True,
    ),
]
