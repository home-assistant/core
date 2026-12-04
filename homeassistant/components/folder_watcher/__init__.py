"""Component for monitoring activity on a folder."""

import logging
import os
from pathlib import PurePosixPath, PureWindowsPath
from typing import cast, override

from watchdog.events import (
    DirAttribEvent,
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    FileAttribEvent,
    FileClosedEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileSystemEvent,
    FileSystemMovedEvent,
    PatternMatchingEventHandler,
)
from watchdog.observers import Observer

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue

from .const import CONF_FOLDER, CONF_PATTERNS, DOMAIN, PLATFORMS

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up Folder watcher from a config entry."""

    path: str = entry.options[CONF_FOLDER]
    patterns: list[str] = entry.options[CONF_PATTERNS]
    if not hass.config.is_allowed_path(path):
        async_create_issue(
            hass,
            DOMAIN,
            f"setup_not_allowed_path_{path}",
            is_fixable=False,
            is_persistent=False,
            severity=IssueSeverity.ERROR,
            translation_key="setup_not_allowed_path",
            translation_placeholders={
                "path": path,
                "config_variable": "allowlist_external_dirs",
            },
            learn_more_url="https://www.home-assistant.io/docs/configuration/basic/#allowlist_external_dirs",
            config_entry_id=entry.entry_id,
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="path_not_allowed",
            translation_placeholders={"path": path},
        )
    await hass.async_add_executor_job(Watcher, path, patterns, hass, entry.entry_id)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


def create_event_handler(
    patterns: list[str], hass: HomeAssistant, entry_id: str
) -> EventHandler:
    """Return the Watchdog EventHandler object."""
    return EventHandler(patterns, hass, entry_id)


class EventHandler(PatternMatchingEventHandler):
    """Class for handling Watcher events."""

    def __init__(self, patterns: list[str], hass: HomeAssistant, entry_id: str) -> None:
        """Initialise the EventHandler."""
        # watchdog 7 uses full_match() instead of match(), so relative globs
        # would otherwise stop matching files in nested directories. Preserve
        # Folder Watcher's existing suffix-matching semantics.
        recursive_patterns = [
            pattern
            if PurePosixPath(pattern).is_absolute()
            or PureWindowsPath(pattern).anchor
            or pattern.startswith("**/")
            else f"**/{pattern}"
            for pattern in patterns
        ]
        super().__init__(patterns=recursive_patterns)
        self.hass = hass
        self.entry_id = entry_id

    def process(self, event: FileSystemEvent, moved: bool = False) -> None:
        """On Watcher event, fire HA event."""
        _LOGGER.debug("process(%s)", event)
        if not event.is_directory:
            folder, file_name = os.path.split(event.src_path)
            fireable = {
                "event_type": event.event_type,
                "path": event.src_path,
                "file": file_name,
                "folder": folder,
            }

            _extra = {}
            if moved:
                event = cast(FileSystemMovedEvent, event)
                dest_folder, dest_file_name = os.path.split(event.dest_path)
                _extra = {
                    "dest_path": event.dest_path,
                    "dest_file": dest_file_name,
                    "dest_folder": dest_folder,
                }
                fireable.update(_extra)
            self.hass.bus.fire(
                DOMAIN,
                fireable,
            )
            signal = f"folder_watcher-{self.entry_id}"
            dispatcher_send(self.hass, signal, event.event_type, fireable)

    @override
    def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
        """File modified."""
        self.process(event)

    @override
    def on_attrib(self, event: DirAttribEvent | FileAttribEvent) -> None:
        """Preserve modified events for metadata changes under watchdog 7."""
        if not event.is_directory:
            self.process(FileModifiedEvent(event.src_path))

    @override
    def on_moved(self, event: DirMovedEvent | FileMovedEvent) -> None:
        """File moved."""
        self.process(event, moved=True)

    @override
    def on_created(self, event: DirCreatedEvent | FileCreatedEvent) -> None:
        """File created."""
        self.process(event)

    @override
    def on_deleted(self, event: DirDeletedEvent | FileDeletedEvent) -> None:
        """File deleted."""
        self.process(event)

    @override
    def on_closed(self, event: FileClosedEvent) -> None:
        """File closed."""
        self.process(event)


class Watcher:
    """Class for starting Watchdog."""

    def __init__(
        self, path: str, patterns: list[str], hass: HomeAssistant, entry_id: str
    ) -> None:
        """Initialise the watchdog observer."""
        self._observer = Observer()
        self._observer.schedule(
            create_event_handler(patterns, hass, entry_id), path, recursive=True
        )
        if not hass.is_running:
            hass.bus.listen_once(EVENT_HOMEASSISTANT_START, self.startup)
        else:
            self.startup(None)
        hass.bus.listen_once(EVENT_HOMEASSISTANT_STOP, self.shutdown)

    def startup(self, event: Event | None) -> None:
        """Start the watcher."""
        self._observer.start()

    def shutdown(self, event: Event | None) -> None:
        """Shutdown the watcher."""
        self._observer.stop()
        self._observer.join()
