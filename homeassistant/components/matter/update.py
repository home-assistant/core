"""Matter update."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, override

from chip.clusters import Objects as clusters
from matter_server.common.errors import UpdateCheckError, UpdateError
from matter_server.common.models import MatterSoftwareVersion, UpdateSource

from homeassistant.components.update import (
    RELEASE_NOTES_MESSAGE_DO_NOT_INTERRUPT,
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
    UpdateReleaseNotesMessage,
    UpdateReleaseNotesMessageSeverity,
)
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import ExtraStoredData

from .const import DOMAIN
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema

SCAN_INTERVAL = timedelta(hours=12)
POLL_AFTER_INSTALL = 10

ATTR_SOFTWARE_UPDATE = "software_update"

RELEASE_NOTES_MESSAGE_UPDATE_DURATION = UpdateReleaseNotesMessage(
    translation_domain=DOMAIN,
    translation_key="update_duration",
)

# Update states that indicate an update procedure is active on the device.
UPDATE_IN_PROGRESS_STATES = frozenset(
    {
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kApplying,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDelayedOnApply,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDelayedOnQuery,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDelayedOnUserConsent,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDownloading,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kQuerying,
        clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kRollingBack,
    }
)


@dataclass
class MatterUpdateExtraStoredData(ExtraStoredData):
    """Extra stored data for Matter node firmware update entity."""

    software_update: MatterSoftwareVersion | None = None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {
            ATTR_SOFTWARE_UPDATE: self.software_update.as_dict()
            if self.software_update is not None
            else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MatterUpdateExtraStoredData:
        """Initialize the extra data from a dict."""
        if data[ATTR_SOFTWARE_UPDATE] is None:
            return cls()
        return cls(MatterSoftwareVersion.from_dict(data[ATTR_SOFTWARE_UPDATE]))


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter lock from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.UPDATE, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterUpdateEntityDescription(UpdateEntityDescription, MatterEntityDescription):
    """Describe Matter Update entities."""


class MatterUpdate(MatterEntity, UpdateEntity):
    """Representation of a Matter node capable of updating."""

    # Matter attribute changes are generally not polled, but the update check
    # itself is. The update check is not done by the device itself, but by the
    # Matter server.
    _attr_should_poll = True
    _software_update: MatterSoftwareVersion | None = None
    _installed_software_version: int | None = None
    _cancel_update: CALLBACK_TYPE | None = None
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.SPECIFIC_VERSION
        | UpdateEntityFeature.RELEASE_NOTES
    )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""

        installed_software_version: int | None = self.get_matter_attribute_value(
            clusters.BasicInformation.Attributes.SoftwareVersion
        )
        self._installed_software_version = installed_software_version
        self._attr_installed_version = self.get_matter_attribute_value(
            clusters.BasicInformation.Attributes.SoftwareVersionString
        )

        if self._software_update is not None and self._is_newer_than_installed(
            self._software_update
        ):
            # The cached update is still newer than the installed version, so
            # keep offering it. Reformat it in case the installed version
            # string was reported after the numeric version.
            self._attr_latest_version = self._format_latest_version(
                self._software_update
            )
        else:
            # The device caught up with the cached update, or there is no
            # cached update. Reset it until the next update check.
            self._software_update = None
            self._attr_release_url = None
            self._attr_latest_version = self._attr_installed_version

        update_state: clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum = (
            self.get_matter_attribute_value(
                clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateState
            )
        )
        if update_state not in UPDATE_IN_PROGRESS_STATES:
            self._attr_in_progress = False
            self._attr_update_percentage = None
            return

        update_progress: int = self.get_matter_attribute_value(
            clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateStateProgress
        )

        self._attr_in_progress = True
        if (
            update_state
            == clusters.OtaSoftwareUpdateRequestor.Enums.UpdateStateEnum.kDownloading
            and update_progress is not None
            and update_progress > 0
        ):
            self._attr_update_percentage = update_progress
        else:
            self._attr_update_percentage = None

    def _is_newer_than_installed(
        self, update_information: MatterSoftwareVersion
    ) -> bool:
        """Return whether an update is newer than the installed version."""
        return (
            self._installed_software_version is None
            or update_information.software_version > self._installed_software_version
        )

    def _format_latest_version(
        self, update_information: MatterSoftwareVersion
    ) -> str | None:
        """Return the version string to expose in Home Assistant."""
        latest_version = update_information.software_version_string
        if self._installed_software_version is None:
            return latest_version

        if update_information.software_version == self._installed_software_version:
            return self._attr_installed_version or latest_version

        if latest_version == self._attr_installed_version:
            return f"{latest_version} ({update_information.software_version})"

        return latest_version

    async def async_update(self) -> None:
        """Call when the entity needs to be updated."""
        try:
            update_information = await self.matter_client.check_node_update(
                node_id=self._endpoint.node.node_id
            )
            if not update_information or not self._is_newer_than_installed(
                update_information
            ):
                self._software_update = None
                self._attr_latest_version = self._attr_installed_version
                self._attr_release_url = None
                return

            self._software_update = update_information
            self._attr_latest_version = self._format_latest_version(update_information)
            self._attr_release_url = update_information.release_notes_url

        except UpdateCheckError as err:
            raise HomeAssistantError(f"Error finding applicable update: {err}") from err

    @property
    @override
    def release_notes_messages(self) -> tuple[UpdateReleaseNotesMessage, ...]:
        """Messages shown before the release notes."""
        messages: tuple[UpdateReleaseNotesMessage, ...] = (
            RELEASE_NOTES_MESSAGE_DO_NOT_INTERRUPT,
            RELEASE_NOTES_MESSAGE_UPDATE_DURATION,
        )
        if (
            self._software_update is not None
            and self._software_update.update_source is not UpdateSource.MAIN_NET_DCL
        ):
            # Extra heavy warning in case the update is not from the main net
            messages = (
                UpdateReleaseNotesMessage(
                    translation_domain=DOMAIN,
                    translation_key="non_main_net_update_source",
                    severity=UpdateReleaseNotesMessageSeverity.WARNING,
                    translation_placeholders={
                        "update_source": self._software_update.update_source.value
                    },
                ),
                *messages,
            )
        return messages

    @override
    async def async_release_notes(self) -> str | None:
        """Return full release notes.

        Matter provides no release notes; the guidance is in the release notes
        messages.
        """
        return None

    @override
    async def async_added_to_hass(self) -> None:
        """Call when the entity is added to hass."""
        await super().async_added_to_hass()

        if state := await self.async_get_last_state():
            self._attr_latest_version = state.attributes.get(
                UpdateEntityStateAttribute.LATEST_VERSION
            )

        if extra_data := await self.async_get_last_extra_data():
            matter_extra_data = MatterUpdateExtraStoredData.from_dict(
                extra_data.as_dict()
            )
            self._software_update = matter_extra_data.software_update
            self._update_from_device()
        else:
            # Check for updates when added the first time.
            await self.async_update()

    @property
    @override
    def extra_restore_state_data(self) -> MatterUpdateExtraStoredData:
        """Return Matter specific state data to be restored."""
        return MatterUpdateExtraStoredData(self._software_update)

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return the entity picture to use in the frontend.

        This overrides UpdateEntity.entity_picture because the Matter brand picture
        is not appropriate for a matter device which has its own brand.
        """
        return None

    @override
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install a new software version."""

        if not self.get_matter_attribute_value(
            clusters.OtaSoftwareUpdateRequestor.Attributes.UpdatePossible
        ):
            raise HomeAssistantError("Device is not ready to install updates")

        software_version: str | int | None = version
        if self._software_update is not None and (
            version is None
            or version
            in {
                self._software_update.software_version_string,
                self._attr_latest_version,
            }
        ):
            # Update to the version previously fetched and shown.
            # We can pass the integer version directly to speedup download.
            software_version = self._software_update.software_version

        if software_version is None:
            raise HomeAssistantError("No software version specified")

        self._attr_in_progress = True
        # Immediately update the progress state change to make frontend feel responsive.
        # Progress updates from the device usually take few seconds to come in.
        self.async_write_ha_state()
        try:
            await self.matter_client.update_node(
                node_id=self._endpoint.node.node_id,
                software_version=software_version,
            )
        except UpdateCheckError as err:
            raise HomeAssistantError(f"Error finding applicable update: {err}") from err
        except UpdateError as err:
            raise HomeAssistantError(f"Error updating: {err}") from err
        finally:
            # Check for updates right after the update since Matter devices
            # can have strict update paths (e.g. Eve)
            self._cancel_update = async_call_later(
                self.hass, POLL_AFTER_INSTALL, self._async_update_future
            )

    async def _async_update_future(self, now: datetime | None = None) -> None:
        """Request update."""
        await self.async_update()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Entity removed."""
        await super().async_will_remove_from_hass()
        if self._cancel_update is not None:
            self._cancel_update()


DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.UPDATE,
        entity_description=MatterUpdateEntityDescription(
            key="MatterUpdate",
            device_class=UpdateDeviceClass.FIRMWARE,
        ),
        entity_class=MatterUpdate,
        required_attributes=(
            clusters.BasicInformation.Attributes.SoftwareVersion,
            clusters.BasicInformation.Attributes.SoftwareVersionString,
            clusters.OtaSoftwareUpdateRequestor.Attributes.UpdatePossible,
            clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateState,
            clusters.OtaSoftwareUpdateRequestor.Attributes.UpdateStateProgress,
        ),
        allow_none_value=True,
    ),
]
