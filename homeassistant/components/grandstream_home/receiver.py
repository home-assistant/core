"""Webhook receiver turning GDS/GSC notifications into dispatcher signals."""

from collections.abc import Callable
import logging
from typing import Any

from aiohttp import web
from grandstream_home_api import parse_notification

from homeassistant.components import webhook
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN, SIGNAL_NOTIFICATION

_LOGGER = logging.getLogger(__name__)


async def _parse_request(request: web.Request) -> dict[str, Any]:
    """Parse a JSON body, falling back to form data."""
    content_type = request.headers.get("Content-Type", "")
    if content_type.startswith("application/json"):
        try:
            json_data = await request.json()
        except ValueError:
            _LOGGER.warning("Ignoring notification with an invalid JSON body")
            return {}
        return json_data if isinstance(json_data, dict) else {}

    post_data = await request.post()
    return {key: str(value) for key, value in post_data.items()}


@callback
def async_setup_receiver(
    hass: HomeAssistant, entry_id: str, webhook_id: str
) -> Callable[[], None]:
    """Register the event webhook for a config entry."""
    signal = f"{SIGNAL_NOTIFICATION}_{entry_id}"

    async def _handle_webhook(
        _hass: HomeAssistant, _webhook_id: str, request: web.Request
    ) -> web.Response:
        """Parse a notification via the API library and hand it to the entities."""
        data = await _parse_request(request) or dict(request.query)
        _LOGGER.debug("Received notification for entry %s: %s", entry_id, data)
        if not data:
            return web.json_response(
                {"success": False, "error": "No data provided"}, status=400
            )

        events = parse_notification(data)
        if not events:
            return web.json_response(
                {"success": False, "error": "Invalid event format"}, status=400
            )

        for kind, event in events:
            async_dispatcher_send(hass, signal, kind, event)

        return web.json_response({"success": True, "processed": len(events)})

    webhook.async_register(
        hass,
        DOMAIN,
        "Grandstream Events",
        webhook_id,
        _handle_webhook,
        local_only=True,
    )
    _LOGGER.debug("Registered event webhook for entry %s", entry_id)
    return lambda: webhook.async_unregister(hass, webhook_id)
