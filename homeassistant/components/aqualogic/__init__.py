"""Support for AquaLogic devices."""

import contextlib
from datetime import timedelta
import logging
import threading
import time
from typing import override

from aqualogic.core import AquaLogic

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import dispatcher_send

from .const import DOMAIN, PLATFORMS, UPDATE_TOPIC

_LOGGER = logging.getLogger(__name__)

RECONNECT_INTERVAL = timedelta(seconds=10)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type AquaLogicConfigEntry = ConfigEntry[AquaLogicProcessor]


async def async_setup_entry(hass: HomeAssistant, entry: AquaLogicConfigEntry) -> None:
    """Set up AquaLogic from a config entry."""
    processor = AquaLogicProcessor(hass, entry.data[CONF_HOST], entry.data[CONF_PORT])
    entry.runtime_data = processor

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    processor.start()


async def async_unload_entry(hass: HomeAssistant, entry: AquaLogicConfigEntry) -> None:
    """Unload an AquaLogic config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    processor = entry.runtime_data
    processor.shutdown()
    await hass.async_add_executor_job(lambda: processor.join(timeout=5))
    if processor.is_alive():
        _LOGGER.warning("Processor thread did not stop within timeout")


class AquaLogicProcessor(threading.Thread):
    """AquaLogic event processor thread."""

    def __init__(self, hass: HomeAssistant, host: str, port: int) -> None:
        """Initialize the data object."""
        super().__init__(daemon=True)
        self._hass = hass
        self._host = host
        self._port = port
        self._shutdown = False
        self._panel: AquaLogic | None = None

    def shutdown(self) -> None:
        """Signal shutdown of processing event."""
        _LOGGER.debug("Event processing signaled exit")
        self._shutdown = True
        if (panel := self._panel) is not None and panel._socket is not None:  # noqa: SLF001
            with contextlib.suppress(OSError):
                panel._socket.close()  # noqa: SLF001

    def data_changed(self, panel: AquaLogic) -> None:
        """Aqualogic data changed callback."""
        dispatcher_send(self._hass, UPDATE_TOPIC)

    @override
    def run(self) -> None:
        """Event thread."""

        while True:
            panel = AquaLogic()
            self._panel = panel
            try:
                panel.connect(self._host, self._port)
                panel.process(self.data_changed)
            except OSError:
                pass
            except Exception as err:
                _LOGGER.exception(
                    "Unexpected error in AquaLogic processor: %s",
                    type(err).__name__,
                )

            if self._shutdown:
                return

            _LOGGER.warning(
                "Connection to %s:%d lost, retrying in %d seconds",
                self._host,
                self._port,
                int(RECONNECT_INTERVAL.total_seconds()),
            )
            time.sleep(RECONNECT_INTERVAL.total_seconds())

    @property
    def panel(self) -> AquaLogic | None:
        """Retrieve the AquaLogic object."""
        return self._panel
