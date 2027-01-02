"""The Nanoleaf integration."""

import logging

from aionanoleaf2 import (
    AuthError,
    EffectsEvent,
    Nanoleaf,
    NanoleafError,
    StateEvent,
    TouchEvent,
)

from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_TOKEN,
    CONF_TYPE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    DOMAIN,
    NANOLEAF_EVENT,
    PANEL_GESTURE_EVENT_TYPES,
    SIGNAL_PANEL_TAP,
    TOUCH_GESTURE_TRIGGER_MAP,
    TOUCH_MODELS,
)
from .coordinator import NanoleafConfigEntry, NanoleafCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BUTTON, Platform.EVENT, Platform.LIGHT]


async def async_setup_entry(hass: HomeAssistant, entry: NanoleafConfigEntry) -> None:
    """Set up Nanoleaf from a config entry."""
    nanoleaf = Nanoleaf(
        async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_TOKEN]
    )

    coordinator = NanoleafCoordinator(hass, entry, nanoleaf)

    await coordinator.async_config_entry_first_refresh()

    async def light_event_callback(event: StateEvent | EffectsEvent) -> None:
        """Receive state and effect event."""
        coordinator.async_set_updated_data(None)

    if supports_touch := nanoleaf.model in TOUCH_MODELS:
        device_registry = dr.async_get(hass)
        device_entry = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, nanoleaf.serial_no)},
        )

        async def touch_event_callback(event: TouchEvent) -> None:
            """Receive touch event."""
            gesture_type = TOUCH_GESTURE_TRIGGER_MAP.get(event.gesture_id)
            if gesture_type is None:
                # Devices frequently send undocumented IDs, such as 6
                _LOGGER.debug("Received unknown touch gesture ID %s", event.gesture_id)
                return
            _LOGGER.debug("Received touch gesture %s", gesture_type)
            hass.bus.async_fire(
                NANOLEAF_EVENT,
                {CONF_DEVICE_ID: device_entry.id, CONF_TYPE: gesture_type},
            )
            async_dispatcher_send(
                hass, f"nanoleaf_gesture_{nanoleaf.serial_no}", gesture_type
            )
            if gesture_type in PANEL_GESTURE_EVENT_TYPES and event.panel_id is not None:
                async_dispatcher_send(
                    hass,
                    SIGNAL_PANEL_TAP.format(nanoleaf.serial_no),
                    event.panel_id,
                    gesture_type,
                )

    if nanoleaf.supports_events:

        async def _async_listen_events() -> None:
            """Listen for pushed events until the entry is unloaded."""
            try:
                await nanoleaf.listen_events(
                    state_callback=light_event_callback,
                    effects_callback=light_event_callback,
                    touch_callback=touch_event_callback if supports_touch else None,
                )
            except AuthError:
                _LOGGER.warning(
                    "Nanoleaf %s rejected the access token, starting reauthentication",
                    entry.title,
                )
                entry.async_start_reauth(hass)
            except NanoleafError as err:
                _LOGGER.warning(
                    "Nanoleaf %s event listener stopped, falling back to polling: %s",
                    entry.title,
                    err,
                )

        entry.async_create_background_task(
            hass,
            _async_listen_events(),
            f"{DOMAIN} {entry.title} event listener",
        )

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: NanoleafConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
