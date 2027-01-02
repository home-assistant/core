"""The event entity tests for Folder Watcher."""

import asyncio
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from watchdog.events import (
    DirAttribEvent,
    DirModifiedEvent,
    FileAttribEvent,
    FileCreatedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileSystemEvent,
)

from homeassistant.components.folder_watcher import create_event_handler
from homeassistant.components.folder_watcher.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


async def test_event_entity(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    tmp_path: Path,
) -> None:
    """Test the event entity."""
    entry = load_int
    await hass.async_block_till_done()

    # Watchdog delivers events from its own threads, so wait for the final one.
    moved = asyncio.Event()

    @callback
    def _async_state_changed(event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        if new_state and new_state.attributes.get("event_type") == "moved":
            moved.set()

    hass.bus.async_listen(EVENT_STATE_CHANGED, _async_state_changed)

    file = tmp_path.joinpath("hello.txt")
    file.write_text("Hello, world!")
    new_file = tmp_path.joinpath("hello2.txt")
    file.rename(new_file)

    async with asyncio.timeout(10):
        await moved.wait()

    entity_entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert entity_entries

    def limit_attrs(prop, path):
        exclude_attrs = {
            "entity_id",
            "friendly_name",
            "folder",
            "path",
            "dest_folder",
            "dest_path",
            # The state is a strictly-increasing event timestamp; its exact
            # value depends on how many filesystem notifications the real
            # watchdog backend emits (varies by platform), so it is asserted
            # dynamically below instead of being pinned in the snapshot.
            "state",
        }
        return prop in exclude_attrs

    for entity_entry in entity_entries:
        assert entity_entry == snapshot(
            name=f"{entity_entry.unique_id}-entry", exclude=limit_attrs
        )
        assert (state := hass.states.get(entity_entry.entity_id))
        assert dt_util.parse_datetime(state.state) is not None
        assert state == snapshot(
            name=f"{entity_entry.unique_id}-state", exclude=limit_attrs
        )


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux inotify")
@pytest.mark.timeout(15)
async def test_renamed_samba_directory_remains_watched(
    hass: HomeAssistant,
    tmp_path: Path,
) -> None:
    """Watch a directory renamed before its queued create event is handled.

    Samba creates directories using temporary names and renames them almost
    immediately. If the inotify reader handles the create after that rename,
    watchdog must still register a watch for the final directory.
    """
    # Do not use load_int: its frozen clock prevents watchdog's delayed
    # inotify move-event queue from advancing.
    path = str(tmp_path)
    hass.config.allowlist_external_dirs = {path}
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        title="Folder Watcher test",
        data={},
        options={"folder": path, "patterns": ["*"]},
        entry_id="1",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    temp_dir = tmp_path / ".::TMPNAME:D:recordings"
    day_dir = tmp_path / "20261102"
    initial_file = day_dir / "initial.mp4"
    ready_marker = tmp_path / "ready-marker.txt"
    later_file = day_dir / "later.mp4"
    marker_seen = threading.Event()
    later_seen = threading.Event()

    @callback
    def on_folder_event(event: Event) -> None:
        if event.data["path"] == str(ready_marker):
            marker_seen.set()
        elif event.data["path"] == str(later_file):
            later_seen.set()

    hass.bus.async_listen(DOMAIN, on_folder_event)

    # Pause the actual inotify FD read, not the HA event handler. All three
    # kernel events (create, move-from, move-to) must be queued before watchdog
    # processes the create event. This makes the Samba race reproducible.
    original_read = os.read
    read_blocked = threading.Event()
    allow_read = threading.Event()

    def paused_read(fd: int, size: int) -> bytes:
        try:
            is_inotify = os.readlink(f"/proc/self/fd/{fd}") == "anon_inode:inotify"
        except OSError:
            is_inotify = False
        if is_inotify and not allow_read.is_set():
            read_blocked.set()
            if not allow_read.wait(10):
                raise TimeoutError("Timed out waiting to release inotify")
        return original_read(fd, size)

    # Patch watchdog's private module reference, not the process-wide os.read.
    with patch(
        "watchdog.observers.inotify_c.os",
        SimpleNamespace(**{**vars(os), "read": paused_read}),
    ):
        assert os.read is original_read
        try:
            (tmp_path / "wake-reader.txt").touch()
            assert await asyncio.to_thread(read_blocked.wait, 3), (
                "The inotify reader did not reach the test barrier"
            )

            temp_dir.mkdir()
            temp_dir.rename(day_dir)
            initial_file.write_bytes(b"recording")
            ready_marker.touch()

            allow_read.set()
            # An event in the watched root confirms the queued rename was
            # consumed without depending on whether the initial file receives
            # a synthetic event. The new write must then be observed separately.
            assert await asyncio.to_thread(marker_seen.wait, 4), (
                "The inotify reader did not process the watched-root marker"
            )

            # The repaired recursive watch must continue delivering new files,
            # not just synthesize events for files found during reconciliation.
            later_file.write_bytes(b"another recording")
            assert await asyncio.to_thread(later_seen.wait, 4), (
                "The renamed directory stopped reporting new file events"
            )
        finally:
            allow_read.set()


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("*", "/watched/day/recording.mp4", True),
        ("*.mp4", "/watched/day/recording.mp4", True),
        ("*.mp4", "/watched/day/recording.txt", False),
        ("day/*.mp4", "/watched/camera/day/recording.mp4", True),
        ("media/*.mp4", "/media/recording.mp4", True),
        ("media/*.mp4", "/watched/media/recording.mp4", True),
        ("day/**/recording.mp4", "/watched/day/a/b/recording.mp4", False),
        ("day/**/recording.mp4", "/watched/day/a/recording.mp4", True),
        ("**", "/watched/day/recording.mp4", True),
        ("**/*.mp4", "/watched/day/recording.mp4", True),
        ("/watched/**/*.mp4", "/watched/recording.mp4", False),
        ("/watched/**/*.mp4", "/watched/day/recording.mp4", True),
        ("/watched/*.mp4", "/watched/day/recording.mp4", False),
        ("/watched/*.mp4", "/watched/recording.mp4", True),
        ("c:*.mp4", "/watched/day/c:recording.mp4", False),
    ],
)
async def test_patterns_match_path_suffixes(
    hass: HomeAssistant, pattern: str, path: str, matches: bool
) -> None:
    """Match path suffixes without broadening anchored or globstar patterns."""
    seen_paths: list[str] = []

    @callback
    def on_event(event: Event) -> None:
        seen_paths.append(event.data["path"])

    hass.bus.async_listen(DOMAIN, on_event)
    create_event_handler([pattern], hass, "test").dispatch(FileCreatedEvent(path))
    await hass.async_block_till_done()

    assert (path in seen_paths) is matches


@pytest.mark.parametrize(
    ("patterns", "matches"),
    [([], False), (["*"], True)],
)
async def test_empty_patterns_match_no_files(
    hass: HomeAssistant, patterns: list[str], matches: bool
) -> None:
    """An empty pattern selection must not match every file."""
    path = "/watched/day/recording.mp4"
    seen_paths: list[str] = []

    @callback
    def on_event(event: Event) -> None:
        seen_paths.append(event.data["path"])

    hass.bus.async_listen(DOMAIN, on_event)
    create_event_handler(patterns, hass, "test").dispatch(FileCreatedEvent(path))
    await hass.async_block_till_done()

    assert (path in seen_paths) is matches


@pytest.mark.parametrize("event_class", [FileAttribEvent, FileModifiedEvent])
async def test_file_attribute_events_keep_modified_contract(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
    event_class: type[FileSystemEvent],
) -> None:
    """Keep the modified event contract for file metadata changes."""
    path = str(tmp_path / "20261102" / "recording.mp4")
    events: list[Event] = []

    @callback
    def on_folder_event(event: Event) -> None:
        events.append(event)

    hass.bus.async_listen(DOMAIN, on_folder_event)
    create_event_handler(["*"], hass, load_int.entry_id).dispatch(event_class(path))
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data == {
        "event_type": "modified",
        "path": path,
        "file": "recording.mp4",
        "folder": str(tmp_path / "20261102"),
    }
    entries = er.async_entries_for_config_entry(entity_registry, load_int.entry_id)
    assert len(entries) == 1
    assert (state := hass.states.get(entries[0].entity_id))
    assert state.attributes["event_type"] == "modified"


@pytest.mark.parametrize("event_class", [DirAttribEvent, DirModifiedEvent])
async def test_directory_attribute_events_leave_entity_unchanged(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
    event_class: type[FileSystemEvent],
) -> None:
    """Directory-only metadata changes must not generate HA events."""
    entries = er.async_entries_for_config_entry(entity_registry, load_int.entry_id)
    assert len(entries) == 1
    state_before = hass.states.get(entries[0].entity_id)
    events: list[Event] = []

    @callback
    def on_folder_event(event: Event) -> None:
        events.append(event)

    hass.bus.async_listen(DOMAIN, on_folder_event)
    create_event_handler(["*"], hass, load_int.entry_id).dispatch(
        event_class(str(tmp_path / "20261102"))
    )
    await hass.async_block_till_done()

    assert not events
    assert hass.states.get(entries[0].entity_id) == state_before


@pytest.mark.parametrize(
    ("source_extension", "destination_extension"),
    [(".mp4", ".txt"), (".txt", ".mp4")],
)
async def test_moved_file_matches_source_or_destination(
    hass: HomeAssistant,
    source_extension: str,
    destination_extension: str,
) -> None:
    """Preserve move events even if only one path matches the file filter."""
    source = f"/watched/day/recording{source_extension}"
    destination = f"/watched/day/recording{destination_extension}"
    events: list[Event] = []

    @callback
    def on_folder_event(event: Event) -> None:
        events.append(event)

    hass.bus.async_listen(DOMAIN, on_folder_event)
    create_event_handler(["*.mp4"], hass, "test").dispatch(
        FileMovedEvent(source, destination)
    )
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["event_type"] == "moved"
    assert events[0].data["path"] == source
    assert events[0].data["dest_path"] == destination
