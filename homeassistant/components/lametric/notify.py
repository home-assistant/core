"""Support for LaMetric notifications."""

from typing import TYPE_CHECKING, Any, override

from demetriek import (
    AlarmSound,
    LaMetricError,
    Model,
    Notification,
    NotificationIconType,
    NotificationPriority,
    NotificationSound,
    Simple,
    Sound,
    SoundURL,
)
import probatio

from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    BaseNotificationService,
    NotifyEntity,
    NotifyServiceArgument,
)
from homeassistant.const import CONF_ICON, CONF_REPEAT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util.enum import try_parse_enum

from .const import (
    CONF_CYCLES,
    CONF_ICON_TYPE,
    CONF_PRIORITY,
    CONF_SOUND,
    CONF_SOUND_URL,
    DOMAIN,
)
from .coordinator import LaMetricConfigEntry, LaMetricDataUpdateCoordinator
from .entity import LaMetricEntity
from .helpers import (
    async_resolve_sound_url,
    has_audio,
    lametric_exception_handler,
    media_content_id,
)
from .services import async_build_notification

PARALLEL_UPDATES = 1

REPEAT_SCHEMA = probatio.All(probatio.Coerce(int), probatio.Range(min=0))


def _coerce_repeat(repeat: Any) -> int:
    """Coerce the sound repeat count, refusing invalid or negative values."""
    try:
        return REPEAT_SCHEMA(repeat)
    except probatio.Invalid as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_repeat",
            translation_placeholders={"repeat": str(repeat)},
        ) from err


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LaMetricConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LaMetric notify entity based on a config entry."""
    async_add_entities([LaMetricNotifyEntity(entry.runtime_data.device)])


class LaMetricNotifyEntity(LaMetricEntity, NotifyEntity):
    """Representation of a LaMetric notify entity."""

    _attr_translation_key = "message"

    def __init__(self, coordinator: LaMetricDataUpdateCoordinator) -> None:
        """Initialize the notify entity."""
        super().__init__(coordinator=coordinator)
        self._attr_unique_id = f"{coordinator.data.serial_number}-message"

    @lametric_exception_handler
    @override
    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a message to the LaMetric device."""
        await self.coordinator.lametric.notify(
            notification=Notification(
                icon_type=NotificationIconType.NONE,
                priority=NotificationPriority.INFO,
                model=Model(frames=[Simple(text=message)]),
            )
        )

    @lametric_exception_handler
    async def async_send_lametric_message(
        self, message: str, icon: str, **kwargs: Any
    ) -> None:
        """Send a message with an icon and notification options."""
        await self.coordinator.lametric.notify(
            notification=await async_build_notification(
                self.coordinator, kwargs, [Simple(icon=icon, text=message)]
            )
        )
        self._async_record_notification()


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> LaMetricNotificationService | None:
    """Get the LaMetric notification service."""
    if discovery_info is None:
        return None
    entry: LaMetricConfigEntry | None = hass.config_entries.async_get_entry(
        discovery_info["entry_id"]
    )
    if TYPE_CHECKING:
        assert entry is not None
    return LaMetricNotificationService(entry.runtime_data.device)


class LaMetricNotificationService(BaseNotificationService):
    """Implement the notification service for LaMetric."""

    def __init__(self, coordinator: LaMetricDataUpdateCoordinator) -> None:
        """Initialize the service."""
        self.coordinator = coordinator

    @override
    async def async_send_message(self, message: str = "", **kwargs: Any) -> None:
        """Send a message to a LaMetric device."""
        entity_id = er.async_get(self.hass).async_get_entity_id(
            NOTIFY_DOMAIN, DOMAIN, f"{self.coordinator.data.serial_number}-message"
        )
        if TYPE_CHECKING:
            assert entity_id is not None
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"deprecated_notify_action_{self._service_name}",
            breaks_in_ha_version="2027.7.0",
            config_entry_id=self.coordinator.config_entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_notify_action",
            translation_placeholders={
                "action": f"{NOTIFY_DOMAIN}.{self._service_name}",
                "entity_id": entity_id,
                "title": self.coordinator.data.name,
            },
        )

        if not (data := kwargs.get(NotifyServiceArgument.DATA)):
            data = {}

        # Validated up front, so an invalid count is refused even when it can
        # only apply to a fallback sound, or to none at all.
        repeat = _coerce_repeat(data.get(CONF_REPEAT, 1))

        builtin_sound: Sound | None = None
        if CONF_SOUND in data:
            snd: AlarmSound | NotificationSound | None
            if (snd := try_parse_enum(AlarmSound, data[CONF_SOUND])) is None and (
                snd := try_parse_enum(NotificationSound, data[CONF_SOUND])
            ) is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_sound",
                    translation_placeholders={"sound": str(data[CONF_SOUND])},
                )
            builtin_sound = Sound(
                sound=snd,
                category=None,
                repeat=repeat,
            )

        # A built-in sound given as well plays when the URL cannot be fetched.
        sound: Sound | SoundURL | None = builtin_sound
        if CONF_SOUND_URL in data:
            sound = SoundURL(
                url=await async_resolve_sound_url(
                    self.hass, media_content_id(data[CONF_SOUND_URL])
                ),
                fallback=builtin_sound,
            )

        # Leave the sound out for a device that cannot play it, rather than have
        # it refuse the whole notification.
        if not has_audio(self.coordinator.data):
            sound = None

        notification = Notification(
            icon_type=NotificationIconType(data.get(CONF_ICON_TYPE, "none")),
            priority=NotificationPriority(data.get(CONF_PRIORITY, "info")),
            model=Model(
                frames=[
                    Simple(
                        icon=data.get(CONF_ICON, "a7956"),
                        text=message,
                    )
                ],
                cycles=int(data.get(CONF_CYCLES, 1)),
                sound=sound,
            ),
        )

        try:
            await self.coordinator.lametric.notify(notification=notification)
        except LaMetricError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="notification_failed",
                translation_placeholders={"error": str(ex)},
            ) from ex
