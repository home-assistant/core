"""The Netatmo integration."""

import asyncio
from dataclasses import dataclass
from http import HTTPStatus
import logging
import secrets
from typing import Any

import aiohttp
from aiohttp.web import Request
import pyatmo

from homeassistant.components import cloud
from homeassistant.components.webhook import (
    async_generate_url as webhook_generate_url,
    async_register as webhook_register,
    async_unregister as webhook_unregister,
)
from homeassistant.const import (
    ATTR_DEVICE_ID,
    ATTR_ID,
    ATTR_NAME,
    ATTR_PERSONS,
    CONF_WEBHOOK_ID,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later

from .const import (
    ATTR_EVENT_TYPE,
    ATTR_FACE_URL,
    ATTR_HOME_ID,
    ATTR_IS_KNOWN,
    CONF_CLOUDHOOK_URL,
    DEFAULT_PERSON,
    DOMAIN,
    EVENT_ID_MAP,
    MAX_WEBHOOK_RETRY_DELAY,
    NETATMO_EVENT,
    WEBHOOK_DEACTIVATION,
    WEBHOOK_PUSH_TYPE,
    WEBHOOK_RETRY_DELAY,
)
from .coordinator import NetatmoConfigEntry, NetatmoDataHandler

_LOGGER = logging.getLogger(__name__)

# Netatmo's answer to registering while the application already has a webhook
WEBHOOK_LIMIT_REACHED_CODE = "WH009"
# Activations can take one to two minutes to arrive
WEBHOOK_REARM_GRACE = 150
# Netatmo refuses a registration that follows a drop too closely
WEBHOOK_REARM_PAUSE = 10

SUBEVENT_TYPE_MAP = {
    "outdoor": "",
    "therm_mode": "",
}


async def async_handle_webhook(
    hass: HomeAssistant, webhook_id: str, request: Request
) -> None:
    """Handle webhook callback."""
    try:
        data = await request.json()
    except ValueError as err:
        _LOGGER.error("Error in data: %s", err)
        return

    _LOGGER.debug("Got webhook data: %s", data)

    entry = next(
        (
            entry
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
            if entry.data.get(CONF_WEBHOOK_ID) == webhook_id
        ),
        None,
    )
    if entry is None:
        return
    data_handler = entry.runtime_data
    if data.get(WEBHOOK_PUSH_TYPE) != WEBHOOK_DEACTIVATION:
        data_handler.mark_webhook_delivering()

    event_type = data.get(ATTR_EVENT_TYPE)

    if event_type in SUBEVENT_TYPE_MAP:
        async_send_event(data_handler, event_type, data)

        for event_data in data.get(SUBEVENT_TYPE_MAP[event_type], []):
            async_evaluate_event(data_handler, event_data)

    else:
        async_evaluate_event(data_handler, data)


def async_evaluate_event(data_handler: NetatmoDataHandler, event_data: dict) -> None:
    """Evaluate events from webhook."""
    event_type = event_data.get(ATTR_EVENT_TYPE, "None")

    if event_type == "person":
        for person in event_data.get(ATTR_PERSONS, {}):
            person_event_data = dict(event_data)
            person_event_data[ATTR_ID] = person.get(ATTR_ID)
            person_event_data[ATTR_NAME] = data_handler.persons[
                event_data[ATTR_HOME_ID]
            ].get(person_event_data[ATTR_ID], DEFAULT_PERSON)
            person_event_data[ATTR_IS_KNOWN] = person.get(ATTR_IS_KNOWN)
            person_event_data[ATTR_FACE_URL] = person.get(ATTR_FACE_URL)

            async_send_event(data_handler, event_type, person_event_data)

    else:
        async_send_event(data_handler, event_type, event_data)


def async_send_event(
    data_handler: NetatmoDataHandler, event_type: str, data: dict
) -> None:
    """Send events."""
    hass = data_handler.hass
    _LOGGER.debug("%s: %s", event_type, data)
    async_dispatcher_send(
        hass,
        f"signal-{DOMAIN}-webhook-{event_type}",
        {"type": event_type, "data": data},
    )

    event_data: dict[str, Any] = {
        "type": event_type,
        "data": data,
    }

    if event_type in EVENT_ID_MAP:
        data_device_id = data[EVENT_ID_MAP[event_type]]
        event_data[ATTR_DEVICE_ID] = data_handler.device_ids.get(data_device_id)

    hass.bus.async_fire(
        event_type=NETATMO_EVENT,
        event_data=event_data,
    )


async def async_cloudhook_generate_url(
    hass: HomeAssistant, entry: NetatmoConfigEntry
) -> str:
    """Generate the full URL for a webhook_id."""
    if CONF_CLOUDHOOK_URL not in entry.data:
        # Get or create: the cloud can still hold a hook this entry lost track of,
        # and creating a second one for the same id is refused outright
        webhook_url = await cloud.async_get_or_create_cloudhook(
            hass, entry.data[CONF_WEBHOOK_ID]
        )
        data = {**entry.data, CONF_CLOUDHOOK_URL: webhook_url}
        hass.config_entries.async_update_entry(entry, data=data)
        return webhook_url
    return str(entry.data[CONF_CLOUDHOOK_URL])


async def async_unregister_webhook(
    hass: HomeAssistant, entry: NetatmoConfigEntry, *, drop_remote: bool = True
) -> None:
    """Unregister the webhook from the Netatmo backend.

    Dropped at most once per teardown, and never gated on whether this load was
    the one that registered: what Netatmo holds outlives a restart. The registration
    is left alone when it is known to be someone else's.
    """
    if CONF_WEBHOOK_ID not in entry.data:
        return

    if entry.runtime_data.webhook_dropped:
        return

    entry.runtime_data.webhook_dropped = True
    entry.runtime_data.webhook_registered = False

    _LOGGER.debug("Unregister Netatmo webhook (%s)", entry.data[CONF_WEBHOOK_ID])
    async_dispatcher_send(
        hass,
        f"signal-{DOMAIN}-webhook-None",
        {"type": "None", "data": {WEBHOOK_PUSH_TYPE: WEBHOOK_DEACTIVATION}},
    )

    webhook_unregister(hass, entry.data[CONF_WEBHOOK_ID])

    if not drop_remote:
        return

    try:
        await entry.runtime_data.auth.async_dropwebhook()
    except pyatmo.ApiError, TimeoutError, aiohttp.ClientError:
        _LOGGER.debug("No webhook to be dropped for %s", entry.data[CONF_WEBHOOK_ID])


@dataclass(frozen=True, slots=True)
class WebhookAttempt:
    """The outcome of an attempt to register the webhook.

    A settled attempt needs no retry. A URL that cannot work is settled without
    having been registered: trying again cannot help until the configuration
    changes. A URL that cannot be built yet is the opposite - unsettled, so that
    the caller tries again.
    """

    settled: bool
    registration: pyatmo.WebhookRegistration | None = None
    foreign: bool = False


async def async_register_webhook(
    hass: HomeAssistant, entry: NetatmoConfigEntry
) -> WebhookAttempt:
    """Register the webhook with the Netatmo backend."""
    if CONF_WEBHOOK_ID not in entry.data:
        data = {**entry.data, CONF_WEBHOOK_ID: secrets.token_hex()}
        hass.config_entries.async_update_entry(entry, data=data)

    if cloud.async_active_subscription(hass):
        try:
            webhook_url = await async_cloudhook_generate_url(hass, entry)
        except cloud.CloudNotAvailable:
            # The cloud can drop out between the caller's check and this call
            _LOGGER.debug("No cloudhook to register yet")
            return WebhookAttempt(settled=False)
    else:
        webhook_url = webhook_generate_url(hass, entry.data[CONF_WEBHOOK_ID])

    if entry.data["auth_implementation"] == cloud.DOMAIN and not webhook_url.startswith(
        "https://"
    ):
        _LOGGER.warning(
            "Webhook not registered - "
            "https and port 443 is required to register the webhook"
        )
        return WebhookAttempt(settled=True)

    webhook_unregister(hass, entry.data[CONF_WEBHOOK_ID])
    webhook_register(
        hass,
        DOMAIN,
        "Netatmo",
        entry.data[CONF_WEBHOOK_ID],
        async_handle_webhook,
    )
    entry.runtime_data.webhook_registered = True
    entry.runtime_data.webhook_dropped = False

    try:
        registration = await entry.runtime_data.auth.async_addwebhook(webhook_url)
    except pyatmo.ApiError as err:
        if err.status == HTTPStatus.CONFLICT and err.code == WEBHOOK_LIMIT_REACHED_CODE:
            return await _async_replace_stale_webhook(entry, webhook_url)
        _LOGGER.error("Error during webhook registration - %s", err)
        return WebhookAttempt(settled=False)
    except (TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.error("Error during webhook registration - %s", err)
        return WebhookAttempt(settled=False)

    _LOGGER.debug("Register Netatmo webhook: %s", webhook_url)
    return WebhookAttempt(settled=True, registration=registration)


async def _async_replace_stale_webhook(
    entry: NetatmoConfigEntry, webhook_url: str
) -> WebhookAttempt:
    """Replace the webhook Netatmo holds, if it is one this entry registered.

    Netatmo allows one webhook per application. A URL that differs from the
    current one is replaced only when it is recognisably this entry's, such as
    the cloudhook from before the cloud subscription ended or the local URL
    from before the external URL changed. Anything else is left alone.
    """
    auth = entry.runtime_data.auth

    try:
        registered = await auth.async_list_webhooks()
    except (pyatmo.ApiError, TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.error("Error listing the registered webhook - %s", err)
        return WebhookAttempt(settled=False)

    # Nothing listed means the registration changed since the conflict
    if not registered:
        return WebhookAttempt(settled=False)

    if not all(_is_own_webhook_url(entry, url) for url in registered):
        return WebhookAttempt(settled=False, foreign=True)

    try:
        registration = await auth.async_addwebhook(webhook_url, replace=True)
    except (pyatmo.ApiError, TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.error("Error replacing the registered webhook - %s", err)
        return WebhookAttempt(settled=False)

    _LOGGER.debug("Replaced the stale Netatmo webhook")
    return WebhookAttempt(settled=True, registration=registration)


def _is_own_webhook_url(entry: NetatmoConfigEntry, url: str) -> bool:
    """Return whether a registered URL belongs to this entry."""
    return (
        url == entry.data.get(CONF_CLOUDHOOK_URL) or entry.data[CONF_WEBHOOK_ID] in url
    )


class NetatmoWebhookManager:
    """Keep the Netatmo webhook registered for as long as the entry is loaded.

    Registering, retrying and dropping all act on the one registration Netatmo
    holds for the account, so they take a lock. A drop that overtakes the
    registration it is meant to undo leaves Netatmo delivering to a webhook Home
    Assistant no longer answers, and the failed deliveries suspend the URL.
    """

    def __init__(self, hass: HomeAssistant, entry: NetatmoConfigEntry) -> None:
        """Initialize the webhook manager."""
        self.hass = hass
        self.entry = entry
        self._register_lock = asyncio.Lock()
        self._registered = False
        self._attempt_delay = WEBHOOK_RETRY_DELAY
        self._cancel_attempt: CALLBACK_TYPE | None = None
        self._cancel_rearm: CALLBACK_TYPE | None = None
        self._rearm_used = False
        self._foreign = False
        self._foreign_warned = False

    @callback
    def cancel_pending_attempt(self) -> None:
        """Drop a scheduled registration attempt or re-arm, if one is pending."""
        self._cancel_retry()
        if self._cancel_rearm is not None:
            self._cancel_rearm()
            self._cancel_rearm = None

    @callback
    def _cancel_retry(self) -> None:
        """Drop a scheduled registration attempt, if one is pending."""
        if self._cancel_attempt is not None:
            self._cancel_attempt()
            self._cancel_attempt = None

    @callback
    def _schedule_attempt(self) -> None:
        """Arm the next attempt, replacing any already pending."""
        self._cancel_retry()
        self._cancel_attempt = async_call_later(
            self.hass, self._attempt_delay, self.async_ensure_registered
        )

    async def async_ensure_registered(self, _: Any = None) -> None:
        """Register the webhook, and keep trying until it sticks."""
        async with self._register_lock:
            self._cancel_retry()
            if self._registered:
                return

            # Registering while the cloud is down points Netatmo at an endpoint
            # that cannot answer, and the failed deliveries suspend the URL
            attempt = WebhookAttempt(settled=False)
            if not cloud.async_active_subscription(
                self.hass
            ) or cloud.async_is_connected(self.hass):
                attempt = await async_register_webhook(self.hass, self.entry)
                if attempt.foreign:
                    self._foreign = True
                elif attempt.registration is not None:
                    self._foreign = False

            if attempt.settled:
                self._registered = True
                self._attempt_delay = WEBHOOK_RETRY_DELAY
                self._schedule_rearm(attempt.registration)
                return

            if attempt.foreign and not self._foreign_warned:
                self._foreign_warned = True
                _LOGGER.warning(
                    "Another webhook is registered for the Netatmo application "
                    "and is left in place, so this installation receives no "
                    "webhook events until it is removed"
                )

            self._schedule_attempt()
            self._attempt_delay = min(self._attempt_delay * 2, MAX_WEBHOOK_RETRY_DELAY)

    @callback
    def _schedule_rearm(self, registration: pyatmo.WebhookRegistration | None) -> None:
        """Arm a re-arm for a registration Netatmo had already, once per load.

        Netatmo sends no activation for a registration that is unchanged, so
        after an unclean restart nothing proves the webhook is delivering, other
        than a push of any kind reaching this entry.
        """
        data_handler = self.entry.runtime_data
        if (
            self._rearm_used
            or registration is not pyatmo.WebhookRegistration.ALREADY_REGISTERED
            or data_handler.webhook_delivering
        ):
            return

        self._cancel_rearm = async_call_later(
            self.hass, WEBHOOK_REARM_GRACE, self._async_rearm
        )

    async def _async_rearm(self, _: Any = None) -> None:
        """Drop the registration and register again, to get an activation."""
        async with self._register_lock:
            self._cancel_rearm = None
            data_handler = self.entry.runtime_data
            if not self._registered or data_handler.webhook_delivering:
                return

            _LOGGER.debug("No webhook activation received, registering again")

            # Whatever is registered now may no longer be ours to drop
            dropped = False
            try:
                registered = await data_handler.auth.async_list_webhooks()
                if registered and all(
                    _is_own_webhook_url(self.entry, url) for url in registered
                ):
                    await data_handler.auth.async_dropwebhook()
                    dropped = True
            except pyatmo.ApiError, TimeoutError, aiohttp.ClientError:
                _LOGGER.debug("The webhook could not be dropped to register again")

            if dropped:
                self._rearm_used = True
                self._attempt_delay = WEBHOOK_REARM_PAUSE

            self._registered = False
            self._schedule_attempt()
            self._attempt_delay = WEBHOOK_RETRY_DELAY

    async def async_unregister(self, _: Any = None) -> None:
        """Drop the webhook, waiting out a registration still in flight."""
        async with self._register_lock:
            self.cancel_pending_attempt()
            self._registered = False
            await async_unregister_webhook(
                self.hass, self.entry, drop_remote=not self._foreign
            )

    async def async_handle_cloud_state(self, state: cloud.CloudConnectionState) -> None:
        """Follow the cloud connection the webhook URL is delivered over."""
        self._attempt_delay = WEBHOOK_RETRY_DELAY

        if state is cloud.CloudConnectionState.CLOUD_CONNECTED:
            await self.async_ensure_registered()

        if state is cloud.CloudConnectionState.CLOUD_DISCONNECTED:
            await self.async_unregister()
            self._schedule_attempt()
