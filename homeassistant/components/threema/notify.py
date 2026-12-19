"""Notify platform for Threema Gateway integration."""

from typing import Any, override

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_RECIPIENT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import (
    ThreemaAuthError,
    ThreemaConnectionError,
    ThreemaNoCreditsError,
    ThreemaRateLimitError,
    ThreemaSendError,
)
from .const import DOMAIN, SUBENTRY_TYPE_RECIPIENT
from .coordinator import ThreemaConfigEntry

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThreemaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Threema notify entities from config entry subentries."""
    for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_RECIPIENT):
        async_add_entities(
            [ThreemaNotifyEntity(entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )


class ThreemaNotifyEntity(NotifyEntity):
    """Notify entity for sending messages to a Threema recipient."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(
        self,
        entry: ThreemaConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Initialize the notify entity."""
        self._entry = entry
        self._client = entry.runtime_data.client
        self._recipient_id: str = subentry.data[CONF_RECIPIENT]

        self._attr_unique_id = f"{self._client.gateway_id}_{self._recipient_id}"
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="Threema",
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=subentry.title,
        )

    @override
    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a message to the configured Threema recipient."""
        text = f"*{title}*\n{message}" if title else message
        try:
            await self._client.send_text_message(self._recipient_id, text)
        except ThreemaAuthError as err:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except ThreemaNoCreditsError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_credits",
            ) from err
        except ThreemaRateLimitError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="rate_limited",
            ) from err
        except (ThreemaSendError, ThreemaConnectionError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="send_error",
                translation_placeholders={"error": str(err)},
            ) from err
