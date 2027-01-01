"""Set up components differently inside a worker."""

from typing import override

from homeassistant.config_entries import ConfigEntryRouter
from homeassistant.const import SERVER_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.importlib import async_import_module
from homeassistant.util.ssl import SSLProfile


class WorkerRouter(ConfigEntryRouter):
    """Provide http without a server, which main already runs.

    Many integrations need http only to load, as a dependency of a platform or of
    network. They can register views, but nothing can reach those.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise with the worker's Home Assistant."""
        self._hass = hass

    @override
    async def async_setup_component(self, domain: str) -> bool | None:
        """Set up http here, and everything else in the normal way."""
        if domain != "http":
            return None
        # Importing http takes about 36 MB, so only workers that need it do.
        http = await async_import_module(self._hass, "homeassistant.components.http")
        self._hass.http = http.HomeAssistantHTTP(
            self._hass,
            ssl_certificate=None,
            ssl_peer_certificate=None,
            ssl_key=None,
            server_host=None,
            server_port=SERVER_PORT,
            trusted_proxies=[],
            ssl_profile=SSLProfile.MODERN_V4,
        )
        self._hass.config.components.add(domain)
        return True
