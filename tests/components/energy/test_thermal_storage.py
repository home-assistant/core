"""Test Energy when thermal storage cannot be loaded."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from copy import deepcopy
from datetime import timedelta
import errno
import json
import logging
import os
from pathlib import Path
import stat
import threading
from typing import Any
from unittest.mock import patch

from atomicwrites import AtomicWriter
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_fire_time_changed,
    async_test_home_assistant,
    flush_store,
)

from homeassistant.components import repairs, websocket_api
from homeassistant.components.energy import DOMAIN, data, websocket_api as energy_ws
from homeassistant.components.energy.llm import UpdatePreferencesTool
from homeassistant.components.repairs import issue_handler
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.json import prepare_save_json
from homeassistant.helpers.llm import LLMContext, ToolInput
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError, write_utf8_file_atomic
from homeassistant.util.json import SerializationError, json_loads, load_json

OUTPUT = "sensor.delivered_heat"
INPUT = "sensor.heating_electricity"
OBSOLETE_OUTPUT = "sensor.other_heat"


class _EnergyClient:
    """Send Energy commands through a native WebSocket connection."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Open an owner connection that decodes queued responses."""
        self.responses: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.connection = websocket_api.ActiveConnection(
            logging.getLogger(__name__),
            hass,
            self._send,
            MockUser(is_owner=True),
            None,
            remote=None,
        )

    def _send(self, message: bytes | str | dict[str, Any]) -> None:
        response = message if isinstance(message, dict) else json_loads(message)
        assert isinstance(response, dict)
        self.responses.put_nowait(response)

    async def receive(self) -> dict[str, Any]:
        """Wait for the next response."""
        return await asyncio.wait_for(self.responses.get(), timeout=5)

    async def command(self, name: str, **fields: Any) -> dict[str, Any]:
        """Send the next message ID and return its response."""
        message_id = self.connection.last_id + 1
        self.connection.async_handle(
            {"id": message_id, "type": f"energy/{name}", **fields}
        )
        response = await self.receive()
        assert response["id"] == message_id
        return response


async def _save_heat_preferences(config_dir: Path, outputs: set[str]) -> None:
    """Save native Heat preferences before simulating thermal corruption."""
    async with async_test_home_assistant(config_dir=str(config_dir)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            await manager.async_update(
                {
                    "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                        [
                            {"type": "heat", "stat_energy_from": output}
                            for output in sorted(outputs)
                        ]
                    )
                }
            )
            await flush_store(manager._store)
        finally:
            await hass.async_stop(force=True)


async def test_corrupt_thermal_storage(tmp_path: Path) -> None:
    """Preserve the corrupt backup and reject writes after a fresh start."""
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    corrupt_json = '{"data":'
    await _save_heat_preferences(tmp_path, {OUTPUT})
    thermal_file.write_text(corrupt_json, encoding="utf-8")

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = data.EnergyManager(hass)
        await manager.async_initialize()
        assert not thermal_file.exists()
        (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
        assert backup.read_text(encoding="utf-8") == corrupt_json
        with pytest.raises(data.ThermalSystemError) as err:
            await manager.async_mutate_thermal_system(OUTPUT, None, None)
        assert err.value.code == "storage_unavailable"
        await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = data.EnergyManager(hass)
        await manager.async_initialize()
        with pytest.raises(data.ThermalSystemError) as err:
            await manager.async_mutate_thermal_system(OUTPUT, None, None)
        assert err.value.code == "storage_unavailable"
        await hass.async_stop(force=True)

    assert not thermal_file.exists()
    assert list(directory.glob(f"{thermal_file.name}.corrupt.*")) == [backup]
    assert backup.read_text(encoding="utf-8") == corrupt_json


@pytest.mark.parametrize(
    "raw",
    [
        '{"data":',
        '{"version": 1, "data": {"sensor.delivered_heat": {"revision": null}}}',
    ],
    ids=["invalid-json", "invalid-payload"],
)
async def test_recover_quarantined_thermal_storage(
    tmp_path: Path, raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Reset only thermal attachments after confirming the Repair."""
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    outputs = {OUTPUT, OBSOLETE_OUTPUT}
    await _save_heat_preferences(tmp_path, outputs)
    thermal_file.write_text(raw, encoding="utf-8")
    preserved = directory / f"{thermal_file.name}.preserved.older"
    preserved.write_bytes(b'{"version":1,"data":{}}')
    native = (directory / data.STORAGE_KEY).read_bytes()

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        issue_handler.async_setup(hass)
        hass.config.components.add(DOMAIN)
        manager = await data.async_get_manager(hass)
        # pylint: disable-next=home-assistant-tests-registry-fixtures
        registry = ir.async_get(hass)
        issue_id = "thermal_storage_corrupt"
        issue = registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.is_fixable
        core_issues = {key for key in registry.issues if key[0] == "homeassistant"}
        flows = repairs.repairs_flow_manager(hass)
        form = await flows.async_init(DOMAIN, context={"issue_id": issue_id})
        stale = await flows.async_init(DOMAIN, context={"issue_id": issue_id})
        assert form["type"] is stale["type"] is FlowResultType.FORM
        assert form["flow_id"] != stale["flow_id"]
        assert not thermal_file.exists()

        with patch.object(
            AtomicWriter, "open", side_effect=OSError("Write failed")
        ) as writer_open:
            failed = await flows.async_configure(form["flow_id"], {})
        writer_open.assert_called_once_with()
        assert failed["type"] is FlowResultType.FORM
        assert failed["flow_id"] == form["flow_id"]
        assert failed["errors"] == {"base": "write_failed"}
        assert any(
            record.name == "homeassistant.components.energy.repairs"
            and record.exc_info is not None
            and "Unable to reset thermal system storage" in record.message
            for record in caplog.records
        )
        assert failed["description_placeholders"] == form["description_placeholders"]
        assert registry.async_get_issue(DOMAIN, issue_id) is not None
        assert not thermal_file.exists()
        (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
        assert backup.read_text(encoding="utf-8") == raw
        assert (directory / data.STORAGE_KEY).read_bytes() == native
        assert core_issues <= registry.issues.keys()
        assert (
            registry.async_get_issue(DOMAIN, "thermal_storage_restart_required") is None
        )
        with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
            await manager.async_get_thermal_systems()

        saving = asyncio.Event()
        release = threading.Event()
        real_open = AtomicWriter.open

        def pause_open(writer: AtomicWriter) -> Any:
            hass.loop.call_soon_threadsafe(saving.set)
            assert release.wait(timeout=5)
            return real_open(writer)

        with patch.object(AtomicWriter, "open", autospec=True, side_effect=pause_open):
            recovery = hass.async_create_task(
                flows.async_configure(form["flow_id"], {})
            )
            try:
                await asyncio.wait_for(saving.wait(), timeout=5)
                assert registry.async_get_issue(DOMAIN, issue_id) is not None
                assert core_issues <= registry.issues.keys()
                assert not thermal_file.exists()
                with pytest.raises(
                    data.ThermalSystemError, match="storage is unavailable"
                ):
                    await manager.async_get_thermal_systems()
            finally:
                release.set()
                done = await recovery
        assert done["type"] is FlowResultType.CREATE_ENTRY
        assert registry.async_get_issue(DOMAIN, issue_id) is None
        assert core_issues.isdisjoint(registry.issues)
        systems = await manager.async_get_thermal_systems()
        assert systems.keys() == outputs
        assert len({system["revision"] for system in systems.values()}) == 2
        for output, system in systems.items():
            assert system == {"revision": system["revision"]}
            for revision in (None, "ab4a94c8391749d59f90862a93ce49c8"):
                with pytest.raises(data.ThermalSystemError) as err:
                    await manager.async_mutate_thermal_system(output, revision, None)
                assert err.value.code == "conflict"
        assert json_loads(thermal_file.read_bytes())["data"] == systems
        try:
            result = await flows.async_configure(stale["flow_id"], {})
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == "already_reset"
            assert (
                registry.async_get_issue(DOMAIN, "thermal_storage_restart_required")
                is None
            )
            assert await manager.async_get_thermal_systems() == systems
            assert json_loads(thermal_file.read_bytes())["data"] == systems
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=issue_id,
        )
        manager = await data.async_get_manager(hass)
        assert await manager.async_get_thermal_systems() == systems
        # pylint: disable-next=home-assistant-tests-registry-fixtures
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
        await hass.async_stop(force=True)

    assert (directory / data.STORAGE_KEY).read_bytes() == native
    (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
    assert backup.read_text(encoding="utf-8") == raw


def _write_restored_store(thermal_file: Path, restored: str) -> None:
    thermal_file.write_text(restored, encoding="utf-8")
    thermal_file.chmod(0o600)


def _restore_before_submit(
    thermal_file: Path, restored: str
) -> AbstractContextManager[Any]:
    """Restore the store before the open repair is submitted."""
    _write_restored_store(thermal_file, restored)
    return nullcontext()


def _restore_during_write(
    thermal_file: Path, restored: str
) -> AbstractContextManager[Any]:
    """Restore the store once the submitted repair opens its reset write."""
    real_open = AtomicWriter.open

    def restore_before_commit(writer: AtomicWriter) -> Any:
        _write_restored_store(thermal_file, restored)
        return real_open(writer)

    return patch.object(
        AtomicWriter, "open", autospec=True, side_effect=restore_before_commit
    )


@pytest.mark.parametrize(
    "restore",
    [
        pytest.param(_restore_before_submit, id="before-submit"),
        pytest.param(_restore_during_write, id="during-write"),
    ],
)
async def test_repair_after_thermal_store_restored(
    tmp_path: Path,
    restore: Callable[[Path, str], AbstractContextManager[Any]],
) -> None:
    """Keep the replacement store when an already opened repair is submitted."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_text('{"data":', encoding="utf-8")
    restored = (
        '{"version":1,"minor_version":1,"key":"energy.thermal_systems","data":{}}'
    )

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        issue_handler.async_setup(hass)
        hass.config.components.add(DOMAIN)
        manager = await data.async_get_manager(hass)
        issue_id = "thermal_storage_corrupt"
        flows = repairs.repairs_flow_manager(hass)
        form = await flows.async_init(DOMAIN, context={"issue_id": issue_id})
        stale_form = await flows.async_init(DOMAIN, context={"issue_id": issue_id})

        try:
            with restore(thermal_file, restored):
                result = await flows.async_configure(form["flow_id"], {})
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == "no_longer_quarantined"
            stale_result = await flows.async_configure(stale_form["flow_id"], {})
            assert stale_result["type"] is FlowResultType.ABORT
            assert stale_result["reason"] == "no_longer_quarantined"
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            assert registry.async_get_issue(DOMAIN, issue_id) is None
            issue = registry.async_get_issue(DOMAIN, "thermal_storage_restart_required")
            assert issue is not None
            assert not issue.is_fixable
            assert issue.translation_key == "thermal_storage_restart_required"
            assert any(
                domain == "homeassistant"
                and issue.translation_key == "storage_corruption"
                for (domain, _), issue in registry.issues.items()
            )
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
        finally:
            await hass.async_stop(force=True)

    assert thermal_file.read_text(encoding="utf-8") == restored
    assert stat.S_IMODE(thermal_file.stat().st_mode) == 0o600
    (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
    assert backup.read_text(encoding="utf-8") == '{"data":'

    unrelated = "unrelated_storage_corruption"
    thermal_file.write_text('{"version":2,"data":{}}', encoding="utf-8")
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            await ir.async_load(hass)
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            (matching,) = (key for key in registry.issues if key[0] == "homeassistant")
            ir.async_create_issue(
                hass,
                "homeassistant",
                unrelated,
                is_fixable=True,
                is_persistent=True,
                severity=ir.IssueSeverity.CRITICAL,
                translation_key="storage_corruption",
                translation_placeholders={
                    "storage_key": data.THERMAL_STORAGE_KEY,
                    "original_path": str(directory / "unrelated"),
                },
            )
            manager = await data.async_get_manager(hass)
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
            assert matching in registry.issues
        finally:
            await hass.async_stop(force=True)

    thermal_file.write_text(restored, encoding="utf-8")
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            await ir.async_load(hass)
            manager = await data.async_get_manager(hass)
            assert await manager.async_get_thermal_systems() == {}
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            assert registry.async_get_issue(DOMAIN, issue_id) is None
            assert (
                registry.async_get_issue(DOMAIN, "thermal_storage_restart_required")
                is None
            )
            assert matching not in registry.issues
            assert registry.async_get_issue("homeassistant", unrelated) is not None
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    ("failed_key", "committed", "code", "message"),
    [
        pytest.param(
            data.STORAGE_KEY, False, "home_assistant_error", "Write failed", id="native"
        ),
        pytest.param(
            data.THERMAL_STORAGE_KEY,
            True,
            "partial_save",
            "Energy preferences were saved, but thermal link cleanup could not be saved. "
            "Reload Energy preferences and retry the save.",
            id="thermal",
        ),
    ],
)
async def test_save_prefs_disk_write_failure(
    tmp_path: Path, failed_key: str, committed: bool, code: str, message: str
) -> None:
    """Distinguish a failed native save from pending thermal retirement."""
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    await _save_heat_preferences(tmp_path, {OUTPUT})
    thermal.write_text(
        json.dumps(
            {
                **load_json(str(thermal)),
                "data": {OUTPUT: {"revision": "stored"}},
            }
        ),
        encoding="utf-8",
    )
    original = load_json(str(native))["data"]
    original_thermal = thermal.read_bytes()
    removed = {**original, "energy_sources": []}
    expected = removed if committed else original

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        command = client.command
        writing = asyncio.Event()
        release = threading.Event()

        def write(path: str, *args: Any, **kwargs: Any) -> None:
            if path == str(directory / failed_key):
                hass.loop.call_soon_threadsafe(writing.set)
                assert release.wait(5)
                raise WriteError("Write failed")
            write_utf8_file_atomic(path, *args, **kwargs)

        try:
            assert (await command("get_prefs"))["result"] == original
            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                client.connection.async_handle(
                    {"id": 42, "type": "energy/save_prefs", "energy_sources": []}
                )
                try:
                    await asyncio.wait_for(writing.wait(), timeout=5)
                    assert client.responses.empty()
                    assert load_json(str(native))["data"] == expected
                    assert thermal.read_bytes() == original_thermal
                finally:
                    release.set()

            assert await client.receive() == {
                "id": 42,
                "type": "result",
                "success": False,
                "error": {"code": code, "message": message},
            }
            assert (await command("get_prefs"))["result"] == expected
            systems = (await command("get_thermal_systems"))["result"]
            assert systems == ({} if committed else {OUTPUT: {"revision": "stored"}})

            assert (await command("save_prefs", energy_sources=[]))["success"]
            retired = load_json(str(thermal))["data"][OUTPUT]
            assert retired == {"revision": retired["revision"], "retired": True}
            assert retired["revision"] != "stored"
            assert (
                await command("save_prefs", energy_sources=original["energy_sources"])
            )["success"]
            assert (await command("get_thermal_systems"))["result"] == {
                OUTPUT: {"revision": retired["revision"]}
            }
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


FIRST_SAVE_SOURCES = [{"type": "heat", "stat_energy_from": OUTPUT}]
STORAGE_WRITE_FAILED = {
    "code": "home_assistant_error",
    "message": "Energy storage write failed",
}
THERMAL_UNAVAILABLE = {
    "code": "storage_unavailable",
    "message": "Thermal system storage is unavailable",
}


async def _orphan_heat_link(tmp_path: Path) -> tuple[Path, Path, dict[str, Any]]:
    """Leave a linked thermal file without the native preferences behind it."""
    await _save_heat_preferences(tmp_path, {OUTPUT})
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    native.unlink()
    thermal = directory / data.THERMAL_STORAGE_KEY
    original = json.loads(thermal.read_bytes())
    original["data"][OUTPUT]["heating"] = VALID_HEATING
    thermal.write_text(json.dumps(original), encoding="utf-8")
    return native, thermal, original


@pytest.mark.parametrize("error_number", [errno.EPERM, errno.ENOTSUP])
async def test_first_save_cannot_preserve_heat_link(
    tmp_path: Path, error_number: int
) -> None:
    """Do not retire links if the config filesystem cannot preserve them."""
    native, thermal, _ = await _orphan_heat_link(tmp_path)
    original = thermal.read_bytes()
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            with patch(
                "homeassistant.components.energy.data.os.link",
                side_effect=OSError(error_number, "Hard links unavailable"),
            ):
                failed = await client.command(
                    "save_prefs", energy_sources=FIRST_SAVE_SOURCES
                )
            assert failed["error"]["code"] == "storage_unavailable"
            assert "backup" in failed["error"]["message"]
            assert not native.exists()
            assert thermal.read_bytes() == original
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


def _fail_write(target: Path, *, replace_first: bool) -> Callable[..., None]:
    """Fail one file's atomic write, optionally after it replaced the file."""

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path != str(target):
            write_utf8_file_atomic(path, *args, **kwargs)
            return
        if replace_first:
            write_utf8_file_atomic(path, *args, **kwargs)
        raise WriteError(STORAGE_WRITE_FAILED["message"])

    return write


def _fail_preserved_restore(thermal: Path) -> Callable[[str, str], None]:
    """Fail only the rename that would put the preserved thermal file back."""
    replace = os.replace

    def restore(source: str, destination: str) -> None:
        if str(source).startswith(f"{thermal}.preserved."):
            raise OSError("Restore failed")
        replace(source, destination)

    return restore


async def _assert_cold_first_save_resets_link(
    config_dir: Path, original: dict[str, Any]
) -> None:
    """After a restart, the next first save must still retire the old link."""
    async with async_test_home_assistant(config_dir=str(config_dir)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            assert (await client.command("get_thermal_systems"))["result"] == {}
            saved = await client.command(
                "save_prefs", energy_sources=FIRST_SAVE_SOURCES
            )
            assert saved["success"]
            systems = (await client.command("get_thermal_systems"))["result"]
            assert systems == {OUTPUT: {"revision": systems[OUTPUT]["revision"]}}
            assert systems[OUTPUT]["revision"] != original["data"][OUTPUT]["revision"]
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    ("failed_key", "replace_first"),
    [
        pytest.param(data.STORAGE_KEY, False, id="native_before_replace"),
        pytest.param(data.THERMAL_STORAGE_KEY, False, id="thermal_before_replace"),
        pytest.param(data.THERMAL_STORAGE_KEY, True, id="thermal_after_replace"),
    ],
)
async def test_failed_first_save_restores_heat_links(
    tmp_path: Path, failed_key: str, replace_first: bool
) -> None:
    """Put the old links back when the native file was never created."""
    native, thermal, original = await _orphan_heat_link(tmp_path)
    original_bytes = thermal.read_bytes()
    write = _fail_write(native.parent / failed_key, replace_first=replace_first)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            assert (await client.command("get_thermal_systems"))["result"] == {}
            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                failed = await client.command(
                    "save_prefs", energy_sources=FIRST_SAVE_SOURCES
                )
            assert failed["error"] == STORAGE_WRITE_FAILED
            assert not native.exists()
            assert thermal.read_bytes() == original_bytes
            assert (await client.command("get_prefs"))["error"]["code"] == "not_found"
            assert (await client.command("get_thermal_systems"))["result"] == {}
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert not native.exists()
    await _assert_cold_first_save_resets_link(tmp_path, original)


@pytest.mark.parametrize(
    ("failed_key", "replace_first"),
    [
        pytest.param(data.STORAGE_KEY, False, id="native_before_replace"),
        pytest.param(data.THERMAL_STORAGE_KEY, True, id="thermal_after_replace"),
    ],
)
async def test_failed_first_save_rollback_keeps_backup(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    failed_key: str,
    replace_first: bool,
) -> None:
    """Keep the preserved links when they cannot be put back."""
    native, thermal, original = await _orphan_heat_link(tmp_path)
    original_bytes = thermal.read_bytes()
    write = _fail_write(native.parent / failed_key, replace_first=replace_first)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            with (
                patch(
                    "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
                ),
                patch(
                    "homeassistant.components.energy.data.os.replace",
                    new=_fail_preserved_restore(thermal),
                ),
            ):
                failed = await client.command(
                    "save_prefs", energy_sources=FIRST_SAVE_SOURCES
                )
            assert failed["error"] == STORAGE_WRITE_FAILED
            assert not native.exists()
            assert thermal.read_bytes() != original_bytes
            (backup,) = thermal.parent.glob(f"{thermal.name}.preserved.*")
            assert backup.read_bytes() == original_bytes
            assert str(backup) in caplog.text
            rejected = await client.command("save_prefs", device_consumption=[])
            assert rejected.get("error") == THERMAL_UNAVAILABLE
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert backup.read_bytes() == original_bytes
    await _assert_cold_first_save_resets_link(tmp_path, original)


async def test_first_native_serialization_failure_restores_link(tmp_path: Path) -> None:
    """The native write never starts if its data cannot be encoded."""
    native, thermal, _original = await _orphan_heat_link(tmp_path)
    original_bytes = thermal.read_bytes()

    def serialize(payload: dict[str, Any], **kwargs: Any) -> Any:
        if payload["key"] == data.STORAGE_KEY:
            raise SerializationError("Native serialization failed")
        return prepare_save_json(payload, **kwargs)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            with patch("homeassistant.helpers.json.prepare_save_json", new=serialize):
                failed = await client.command(
                    "save_prefs", energy_sources=FIRST_SAVE_SOURCES
                )
            assert not failed["success"]
            assert not native.exists()
            assert thermal.read_bytes() == original_bytes
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


async def test_first_save_after_native_replace_stays_live(tmp_path: Path) -> None:
    """A later edit must keep Heat sources that a failed first save left on disk."""
    native, thermal, original = await _orphan_heat_link(tmp_path)
    original_bytes = thermal.read_bytes()
    write = _fail_write(native, replace_first=True)
    device = [{"stat_consumption": INPUT}]

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        manager = await data.async_get_manager(hass)
        notified: list[data.EnergyPreferences | None] = []

        async def listener() -> None:
            notified.append(manager.data)

        manager.async_listen_updates(listener)
        try:
            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                failed = await client.command(
                    "save_prefs", energy_sources=FIRST_SAVE_SOURCES
                )
            assert failed["error"]["code"] == "partial_save"
            assert "Reload Energy preferences" in failed["error"]["message"]
            committed = json_loads(native.read_bytes())["data"]
            assert committed["energy_sources"] == data.ENERGY_SOURCE_SCHEMA(
                FIRST_SAVE_SOURCES
            )
            assert (await client.command("get_prefs"))["result"] == committed
            systems = (await client.command("get_thermal_systems"))["result"]
            assert systems == {OUTPUT: {"revision": systems[OUTPUT]["revision"]}}
            assert systems[OUTPUT]["revision"] != original["data"][OUTPUT]["revision"]
            assert json_loads(thermal.read_bytes())["data"] == systems
            (backup,) = thermal.parent.glob(f"{thermal.name}.preserved.*")
            assert backup.read_bytes() == original_bytes
            await hass.async_block_till_done()
            assert notified == [committed]

            saved = await client.command("save_prefs", device_consumption=device)
            assert saved["result"] == {**committed, "device_consumption": device}
            assert (await client.command("get_thermal_systems"))["result"] == systems
            await flush_store(manager._store)
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            assert (await client.command("get_prefs"))["result"] == {
                **committed,
                "device_consumption": device,
            }
            assert (await client.command("get_thermal_systems"))["result"] == systems
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)
    assert backup.read_bytes() == original_bytes


async def test_unconfirmed_first_save_blocks_edits(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Fail closed when the native file differs from the attempted first save."""
    native, thermal, _original = await _orphan_heat_link(tmp_path)
    original_bytes = thermal.read_bytes()
    foreign = json.dumps(
        {
            "version": data.STORAGE_VERSION,
            "minor_version": data.STORAGE_MINOR_VERSION,
            "key": data.STORAGE_KEY,
            "data": data.EnergyManager.default_preferences(),
        }
    )

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path != str(native):
            write_utf8_file_atomic(path, *args, **kwargs)
            return
        write_utf8_file_atomic(path, foreign)
        raise WriteError(STORAGE_WRITE_FAILED["message"])

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                failed = await client.command(
                    "save_prefs", energy_sources=FIRST_SAVE_SOURCES
                )
            assert failed["error"] == STORAGE_WRITE_FAILED
            assert (await client.command("get_prefs"))["error"]["code"] == "not_found"
            assert (await client.command("get_thermal_systems"))[
                "error"
            ] == THERMAL_UNAVAILABLE
            device = [{"stat_consumption": INPUT}]
            rejected = await client.command("save_prefs", device_consumption=device)
            assert rejected["error"] == THERMAL_UNAVAILABLE
            (backup,) = thermal.parent.glob(f"{thermal.name}.preserved.*")
            assert backup.read_bytes() == original_bytes
            assert str(backup) in caplog.text
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert native.read_text(encoding="utf-8") == foreign
    assert backup.read_bytes() == original_bytes


async def test_failed_heat_addition_keeps_accepted_preferences(tmp_path: Path) -> None:
    """A failed thermal write must not discard an earlier accepted edit."""
    await _save_heat_preferences(tmp_path, {OUTPUT})
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    original_native = native.read_bytes()
    original_thermal = thermal.read_bytes()
    attempts: list[str] = []

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path in (str(native), str(thermal)):
            attempts.append(path)
            raise WriteError("Energy storage write failed")
        write_utf8_file_atomic(path, *args, **kwargs)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            response = await client.command(
                "save_prefs", device_consumption=[{"stat_consumption": INPUT}]
            )
            assert response["success"]
            accepted = response["result"]
            assert accepted["device_consumption"] == [{"stat_consumption": INPUT}]
            assert native.read_bytes() == original_native
            systems = (await client.command("get_thermal_systems"))["result"]
            assert systems.keys() == {OUTPUT}

            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                # Consume the delayed save without writing it, then reject the Heat edit.
                async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
                await hass.async_block_till_done()
                response = await client.command(
                    "save_prefs",
                    energy_sources=[
                        *accepted["energy_sources"],
                        {"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT},
                    ],
                )
            assert attempts == [str(native), str(thermal)]
            assert not response["success"]
            assert response["error"] == {
                "code": "home_assistant_error",
                "message": "Energy storage write failed",
            }
            assert (await client.command("get_prefs"))["result"] == accepted
            assert (await client.command("get_thermal_systems"))["result"] == systems
            assert thermal.read_bytes() == original_thermal
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert json.loads(native.read_bytes())["data"] == accepted
    assert thermal.read_bytes() == original_thermal


async def test_native_removal_serialization_failure_allows_retry(
    tmp_path: Path,
) -> None:
    """A failure before writing does not leave native preferences read-only."""
    await _save_heat_preferences(tmp_path, {OUTPUT})
    native = tmp_path / ".storage" / data.STORAGE_KEY
    original = native.read_bytes()

    def serialize(payload: dict[str, Any], **kwargs: Any) -> Any:
        if payload["key"] == data.STORAGE_KEY and not payload["data"]["energy_sources"]:
            raise SerializationError("Native serialization failed")
        return prepare_save_json(payload, **kwargs)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            with patch("homeassistant.helpers.json.prepare_save_json", new=serialize):
                failed = await client.command("save_prefs", energy_sources=[])
            assert not failed["success"]
            assert native.read_bytes() == original
            assert (await client.command("save_prefs", energy_sources=[]))["success"]
            assert json_loads(native.read_bytes())["data"]["energy_sources"] == []
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


async def test_unconfirmed_native_removal_blocks_edits(tmp_path: Path) -> None:
    """Fail closed when a replaced native removal cannot be read back."""
    await _save_heat_preferences(tmp_path, {OUTPUT})
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    original = load_json(str(native))["data"]
    original_thermal = thermal.read_bytes()
    revision = json_loads(original_thermal)["data"][OUTPUT]["revision"]
    device = [{"stat_consumption": INPUT}]
    accepted = {**original, "device_consumption": device}
    removed = {**accepted, "energy_sources": []}
    real_read_bytes = Path.read_bytes
    replaced = threading.Event()
    fail_write = _fail_write(native, replace_first=True)

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path == str(native):
            replaced.set()
        fail_write(path, *args, **kwargs)

    def read_bytes(path: Path) -> bytes:
        # The pre-write read succeeds; only the readback after replacement fails.
        if path == native and replaced.is_set():
            raise OSError(errno.EIO, "Readback failed")
        return real_read_bytes(path)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            assert (await client.command("get_prefs"))["result"] == original
            pending = await client.command("save_prefs", device_consumption=device)
            assert pending["result"] == accepted
            assert json_loads(native.read_bytes())["data"] == original
            with (
                patch(
                    "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
                ),
                patch.object(Path, "read_bytes", autospec=True, side_effect=read_bytes),
            ):
                failed = await client.command("save_prefs", energy_sources=[])
            assert failed["error"]["code"] == "storage_unavailable"
            assert "Restart Home Assistant" in failed["error"]["message"]
            assert json_loads(native.read_bytes())["data"] == removed

            rejected = await client.command("save_prefs", device_consumption=[])
            assert not rejected["success"]
            assert rejected["error"]["code"] == "storage_unavailable"
            unlinked = await client.command(
                "mutate_thermal_system",
                output_statistic_id=OUTPUT,
                revision=revision,
                action="unlink",
            )
            assert not unlinked["success"]
            assert unlinked["error"]["code"] == "storage_unavailable"
            assert json_loads(native.read_bytes())["data"] == removed
            assert thermal.read_bytes() == original_thermal
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    # A stale delayed save of the old preferences must not land at shutdown.
    assert json_loads(native.read_bytes())["data"] == removed
    assert thermal.read_bytes() == original_thermal

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            assert (await client.command("get_prefs"))["result"] == removed
            assert (await client.command("get_thermal_systems"))["result"] == {}
            saved = await client.command("save_prefs", device_consumption=[])
            assert saved["result"] == {**removed, "device_consumption": []}
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


async def test_native_removal_leaving_other_snapshot_blocks_edits(
    tmp_path: Path,
) -> None:
    """Keep a third native snapshot that a failed removal write left on disk."""
    await _save_heat_preferences(tmp_path, {OUTPUT})
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    original_thermal = thermal.read_bytes()
    revision = json_loads(original_thermal)["data"][OUTPUT]["revision"]
    other = {
        **data.EnergyManager.default_preferences(),
        "device_consumption": [{"stat_consumption": "sensor.other_device"}],
    }
    other_json = json.dumps(
        {
            "version": data.STORAGE_VERSION,
            "minor_version": data.STORAGE_MINOR_VERSION,
            "key": data.STORAGE_KEY,
            "data": other,
        }
    )

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path != str(native):
            write_utf8_file_atomic(path, *args, **kwargs)
            return
        write_utf8_file_atomic(path, other_json)
        raise WriteError(STORAGE_WRITE_FAILED["message"])

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        command = client.command
        try:
            pending = await command(
                "save_prefs", device_consumption=[{"stat_consumption": INPUT}]
            )
            assert pending["success"]
            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                failed = await command("save_prefs", energy_sources=[])
            assert failed["error"]["code"] == "storage_unavailable"
            assert "Restart Home Assistant" in failed["error"]["message"]
            assert native.read_text(encoding="utf-8") == other_json

            # Neither the accepted edit nor the removal may replace unknown bytes.
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
            await hass.async_block_till_done()
            assert native.read_text(encoding="utf-8") == other_json

            rejected = await command("save_prefs", device_consumption=[])
            assert rejected["error"]["code"] == "storage_unavailable"
            unlinked = await command(
                "mutate_thermal_system",
                output_statistic_id=OUTPUT,
                revision=revision,
                action="unlink",
            )
            assert unlinked["error"]["code"] == "storage_unavailable"
            assert native.read_text(encoding="utf-8") == other_json
            assert thermal.read_bytes() == original_thermal
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert native.read_text(encoding="utf-8") == other_json
    assert thermal.read_bytes() == original_thermal

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            assert (await client.command("get_prefs"))["result"] == other
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)


SOLAR_SOURCE = {"type": "solar", "stat_energy_from": "sensor.solar"}
OBSOLETE_HEAT_SOURCE = {"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT}


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(
            lambda sources: {"energy_sources": [*sources, SOLAR_SOURCE]}, id="solar"
        ),
        pytest.param(
            lambda sources: {
                "energy_sources": sources,
                "device_consumption": [{"stat_consumption": INPUT}],
            },
            id="device",
        ),
    ],
)
async def test_pending_cleanup_keeps_unrelated_edits(
    tmp_path: Path,
    edit: Callable[[list[dict[str, Any]]], dict[str, Any]],
) -> None:
    """Save unrelated edits while a failed removal cleanup is still pending."""
    await _save_heat_preferences(tmp_path, {OUTPUT, OBSOLETE_OUTPUT})
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    stored = json_loads(thermal.read_bytes())
    stored["data"][OBSOLETE_OUTPUT]["heating"] = VALID_HEATING
    thermal.write_text(json.dumps(stored), encoding="utf-8")
    original_thermal = thermal.read_bytes()
    original_revision = stored["data"][OBSOLETE_OUTPUT]["revision"]
    thermal_fails = threading.Event()
    thermal_fails.set()

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path == str(thermal) and thermal_fails.is_set():
            raise WriteError(STORAGE_WRITE_FAILED["message"])
        write_utf8_file_atomic(path, *args, **kwargs)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        command = client.command
        try:
            with patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic", new=write
            ):
                removal = await command(
                    "save_prefs",
                    energy_sources=[{"type": "heat", "stat_energy_from": OUTPUT}],
                )
                assert removal["error"]["code"] == "partial_save"
                assert thermal.read_bytes() == original_thermal
                prefs = (await command("get_prefs"))["result"]

                saved = await command("save_prefs", **edit(prefs["energy_sources"]))
                assert saved["success"]
                edited = saved["result"]
                assert edited != prefs
                assert (await command("get_prefs"))["result"] == edited
                async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
                await hass.async_block_till_done()
                assert json_loads(native.read_bytes())["data"] == edited

                retry = await command(
                    "save_prefs", energy_sources=edited["energy_sources"]
                )
                assert not retry["success"]
                reintroduced = await command(
                    "save_prefs",
                    energy_sources=[*edited["energy_sources"], OBSOLETE_HEAT_SOURCE],
                )
                assert not reintroduced["success"]
                assert (await command("get_prefs"))["result"] == edited
                assert (
                    OBSOLETE_HEAT_SOURCE
                    not in (json_loads(native.read_bytes())["data"]["energy_sources"])
                )
                assert thermal.read_bytes() == original_thermal

                thermal_fails.clear()
                retry = await command(
                    "save_prefs", energy_sources=edited["energy_sources"]
                )
                assert retry["success"]
                retired = json_loads(thermal.read_bytes())["data"][OBSOLETE_OUTPUT]
                assert retired == {"revision": retired["revision"], "retired": True}
                assert retired["revision"] != original_revision

                reintroduced = await command(
                    "save_prefs",
                    energy_sources=[*edited["energy_sources"], OBSOLETE_HEAT_SOURCE],
                )
                assert reintroduced["success"]
                final = reintroduced["result"]
                assert json_loads(thermal.read_bytes())["data"][OBSOLETE_OUTPUT] == {
                    "revision": retired["revision"]
                }
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert json_loads(native.read_bytes())["data"] == final


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "cause", [None, PermissionError("Permission denied")], ids=["load", "permission"]
)
async def test_unavailable_thermal_storage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    cause: PermissionError | None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Keep native preferences writable while preserving unreadable thermal data."""
    prefs = {
        **data.EnergyManager.default_preferences(),
        "energy_sources": data.ENERGY_SOURCE_SCHEMA(
            [{"type": "heat", "stat_energy_from": OUTPUT}]
        ),
        "device_consumption": [{"stat_consumption": INPUT}],
    }
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "key": data.STORAGE_KEY,
        "data": prefs,
    }
    thermal_file = {
        "version": data.THERMAL_STORAGE_VERSION,
        "minor_version": 1,
        "key": data.THERMAL_STORAGE_KEY,
        "data": {
            OUTPUT: {
                "revision": "stored",
                "heating": {
                    "input": {"type": "electricity", "stat_consumption": INPUT},
                    "effective_from": "2026-01-01T00:00:00+00:00",
                },
            }
        },
    }
    thermal_file["data"][OBSOLETE_OUTPUT] = {
        **thermal_file["data"][OUTPUT],
        "revision": "obsolete",
    }
    hass_storage[data.THERMAL_STORAGE_KEY] = deepcopy(thermal_file)
    load = Store.async_load

    async def fail_thermal_load(store: Store[Any]) -> Any:
        if store.key == data.THERMAL_STORAGE_KEY:
            raise HomeAssistantError("Unable to load thermal storage") from cause
        return await load(store)

    with (
        patch.object(Store, "async_load", autospec=True, side_effect=fail_thermal_load),
        patch.object(
            Store,
            "_async_write_data",
            autospec=True,
            side_effect=Store._async_write_data,
        ) as write,
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        client = _EnergyClient(hass)
        command = client.command
        response = await command("get_prefs")
        assert response["success"], response
        assert response["result"] == prefs

        unavailable = {
            "code": "storage_unavailable",
            "message": "Thermal system storage is unavailable",
        }
        assert (await command("get_thermal_systems"))["error"] == unavailable
        assert (
            await command(
                "mutate_thermal_system",
                action="set",
                output_statistic_id=OUTPUT,
                revision=None,
                input={"type": "electricity", "stat_consumption": INPUT},
            )
        )["error"] == unavailable
        assert (
            await command(
                "mutate_thermal_system",
                action="unlink",
                output_statistic_id=OUTPUT,
                revision=None,
            )
        )["error"] == unavailable

        manager = await data.async_get_manager(hass)
        assert issue_registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
        assert (
            await command(
                "save_prefs",
                energy_sources=[
                    *prefs["energy_sources"],
                    {"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT},
                ],
            )
        ) == {
            "id": client.connection.last_id,
            "type": "result",
            "success": False,
            "error": unavailable,
        }
        assert (await command("save_prefs", energy_sources=[]))["error"] == unavailable
        assert (
            await command(
                "save_prefs",
                energy_sources=[{"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT}],
            )
        )["error"] == unavailable
        tool = UpdatePreferencesTool()
        result = await tool.async_call(
            hass,
            ToolInput(tool.name, {"heat_sources": []}),
            LLMContext(
                platform=DOMAIN,
                context=None,
                language="*",
                assistant="conversation",
                device_id=None,
            ),
        )
        assert result.error
        assert result.data == {
            "code": unavailable["code"],
            "error": unavailable["message"],
        }
        assert (await command("get_prefs"))["result"] == prefs
        await flush_store(manager._store)
        assert hass_storage[data.STORAGE_KEY]["data"] == prefs
        assert not any(
            call.args[0].key in (data.STORAGE_KEY, data.THERMAL_STORAGE_KEY)
            for call in write.call_args_list
        )

        sources = data.ENERGY_SOURCE_SCHEMA(
            [
                *prefs["energy_sources"],
                {"type": "solar", "stat_energy_from": "sensor.solar"},
            ]
        )
        updated = {
            **prefs,
            "energy_sources": sources,
            "device_consumption_water": [{"stat_consumption": "sensor.water"}],
        }
        assert (
            await command(
                "save_prefs",
                energy_sources=sources,
                device_consumption_water=updated["device_consumption_water"],
            )
        )["result"] == updated
        assert (await command("get_prefs"))["result"] == updated
        await flush_store(manager._store)

    assert hass_storage[data.STORAGE_KEY]["data"] == updated
    assert hass_storage[data.THERMAL_STORAGE_KEY] == thermal_file
    assert not any(
        call.args[0].key == data.THERMAL_STORAGE_KEY for call in write.call_args_list
    )

    recovered = data.EnergyManager(hass)
    await recovered.async_initialize()
    systems = await recovered.async_get_thermal_systems()
    assert systems.keys() == {OUTPUT}
    assert systems[OUTPUT]["revision"] == "stored"
    retired = hass_storage[data.THERMAL_STORAGE_KEY]["data"][OBSOLETE_OUTPUT]
    assert retired == {"revision": retired["revision"], "retired": True}
    assert retired["revision"] != "obsolete"

    with (
        patch(
            "homeassistant.components.energy.websocket_api.async_get_manager",
            return_value=recovered,
        ),
        patch(
            "homeassistant.components.recorder.statistics.async_list_statistic_ids",
            return_value=[],
        ),
    ):
        assert (
            await command(
                "mutate_thermal_system",
                action="set",
                output_statistic_id=OUTPUT,
                revision="stored",
                input={"type": "electricity", "stat_consumption": INPUT},
            )
        )["error"] == {
            "code": "unavailable",
            "message": "No recorded statistics are available for this heating input yet",
        }

    await recovered.async_update({"energy_sources": sources[1:]})
    await flush_store(recovered._store)
    await recovered.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                [*sources, {"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT}]
            )
        }
    )
    await flush_store(recovered._store)
    restarted = data.EnergyManager(hass)
    await restarted.async_initialize()
    systems = await restarted.async_get_thermal_systems()
    assert systems[OBSOLETE_OUTPUT] == {"revision": retired["revision"]}
    with pytest.raises(data.ThermalSystemError) as err:
        await restarted.async_mutate_thermal_system(OBSOLETE_OUTPUT, "obsolete", None)
    assert err.value.code == "conflict"
    link = systems[OUTPUT]
    assert link.keys() == {"revision"}
    assert link["revision"] != "stored"


VALID_HEATING = {
    "input": {"type": "electricity", "stat_consumption": INPUT},
    "effective_from": "2026-01-01T00:00:00+00:00",
}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(None, id="null"),
        pytest.param([], id="list"),
        pytest.param({OUTPUT: None}, id="null-entry"),
        pytest.param({OUTPUT: {}}, id="missing-revision"),
        pytest.param({OUTPUT: {"revision": 1}}, id="numeric-revision"),
        pytest.param({OUTPUT: {"revision": ""}}, id="empty-revision"),
        pytest.param({OUTPUT: {"revision": "old", "retired": False}}, id="retired"),
        pytest.param(
            {OUTPUT: {"revision": "old", "retired": True, "heating": VALID_HEATING}},
            id="retired-with-heating",
        ),
        pytest.param({OUTPUT: {"revision": "old", "heating": []}}, id="heating"),
        pytest.param(
            {OUTPUT: {"revision": "old", "heating": {**VALID_HEATING, "input": []}}},
            id="input",
        ),
        pytest.param(
            {
                OUTPUT: {
                    "revision": "old",
                    "heating": {
                        **VALID_HEATING,
                        "input": {"type": "gas", "stat_consumption": INPUT},
                    },
                }
            },
            id="input-type",
        ),
        pytest.param(
            {
                OUTPUT: {
                    "revision": "old",
                    "heating": {
                        **VALID_HEATING,
                        "input": {"type": "electricity", "stat_consumption": 1},
                    },
                }
            },
            id="input-statistic",
        ),
        pytest.param(
            {
                OUTPUT: {
                    "revision": "old",
                    "heating": {
                        **VALID_HEATING,
                        "effective_from": "2026-02-31T00:00:00+00:00",
                    },
                }
            },
            id="effective-from",
        ),
    ],
)
async def test_invalid_thermal_payload(tmp_path: Path, payload: object) -> None:
    """Quarantine valid JSON with an invalid thermal payload."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    raw = json.dumps(
        {"version": 1, "minor_version": 1, "key": thermal_file.name, "data": payload},
        indent=4,
    ).encode()
    thermal_file.write_bytes(raw)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            energy_ws.async_setup(hass)
            assert await _EnergyClient(hass).command("get_thermal_systems") == {
                "id": 1,
                "type": "result",
                "success": False,
                "error": {
                    "code": "storage_unavailable",
                    "message": "Thermal system storage is unavailable",
                },
            }
            assert not thermal_file.exists()
            (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
            assert backup.read_bytes() == raw
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    ("restore", "read_backup"),
    [
        pytest.param(False, False, id="unreadable"),
        pytest.param(True, False, id="restored"),
        pytest.param(False, True, id="unreadable-backup"),
    ],
)
async def test_thermal_quarantine_rechecks_disk(
    tmp_path: Path, restore: bool, read_backup: bool
) -> None:
    """Preserve the active file if the quarantine recheck cannot confirm corruption."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    invalid = b'{"version":1,"data":[]}'
    valid = b'{"version":1,"data":{}}'
    thermal_file.write_bytes(invalid)

    read_bytes = Path.read_bytes

    def recheck(path: Path) -> bytes:
        if read_backup and path == thermal_file:
            return read_bytes(path)
        if restore:
            thermal_file.write_bytes(valid)
            return read_bytes(path)
        raise PermissionError("Read failed")

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            with patch.object(Path, "read_bytes", new=recheck):
                manager = await data.async_get_manager(hass)
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            issue = registry.async_get_issue(DOMAIN, "thermal_storage_unavailable")
            assert issue is not None
            assert not issue.is_fixable
            assert (
                await manager.async_recover_thermal_storage() == "no_longer_quarantined"
            )
            assert thermal_file.read_bytes() == (valid if restore else invalid)
            assert not list(directory.glob(f"{thermal_file.name}.corrupt.*"))
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize("raw", [b'{"version":1,"data":[]}', b'{"data":'])
@pytest.mark.parametrize(
    "replacement_timing", ["none", "before-relink", "after-relink"]
)
@pytest.mark.parametrize("in_place", [False, True], ids=["swap", "rewrite"])
@pytest.mark.parametrize("version", [1, 2], ids=["valid", "unsupported"])
async def test_replacement_at_thermal_quarantine_rename(
    tmp_path: Path, replacement_timing: str, raw: bytes, in_place: bool, version: int
) -> None:
    """Preserve a valid file swapped in immediately before quarantine renames it."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_bytes(raw)
    restored = json.dumps(
        {"version": version, "data": {OUTPUT: {"revision": "restored"}}}
    ).encode()
    replacement = directory / "restored"
    replacement.write_bytes(restored)
    latest = b'{"version":1,"data":{"sensor.delivered_heat":{"revision":"latest"}}}'
    latest_file = directory / "latest"
    latest_file.write_bytes(latest)
    real_rename = os.rename
    real_link = os.link

    def replace_before_rename(src: str, dst: str) -> None:
        if src == str(thermal_file):
            if in_place:
                before = thermal_file.stat()
                thermal_file.write_bytes(restored)
                os.utime(thermal_file, ns=(before.st_atime_ns, before.st_mtime_ns))
            else:
                replacement.replace(thermal_file)
            real_rename(src, dst)
            if replacement_timing == "before-relink":
                latest_file.replace(thermal_file)
            return
        real_rename(src, dst)

    def replace_after_link(src: str, dst: str, *, follow_symlinks: bool) -> None:
        real_link(src, dst, follow_symlinks=follow_symlinks)
        if dst == str(thermal_file) and replacement_timing == "after-relink":
            latest_file.replace(thermal_file)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            with (
                patch(
                    "homeassistant.util.file.os.rename",
                    side_effect=replace_before_rename,
                ),
                patch(
                    "homeassistant.util.file.os.link", side_effect=replace_after_link
                ),
            ):
                manager = await data.async_get_manager(hass)
            assert thermal_file.read_bytes() == (
                restored if replacement_timing == "none" else latest
            )
            assert [
                backup.read_bytes()
                for backup in directory.glob(f"{thermal_file.name}.preserved.*")
            ] == [restored]
            assert not list(directory.glob(f"{thermal_file.name}.recovery.*"))
            assert not list(directory.glob(f"{thermal_file.name}.corrupt.*"))
            # This test uses a standalone Home Assistant instance.
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            issue_registry = ir.async_get(hass)
            issue = issue_registry.async_get_issue(DOMAIN, "thermal_storage_corrupt")
            assert issue is None
            assert (
                await manager.async_recover_thermal_storage() == "no_longer_quarantined"
            )
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    "suffix",
    [
        pytest.param("recovery.interrupted", id="interrupted"),
        pytest.param("corrupt.restored", id="restored-backup"),
    ],
)
async def test_interrupted_quarantine_does_not_offer_reset(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    """Leave usable bytes for a manual recovery the warning points to."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    recovery = directory / f"{thermal_file.name}.{suffix}"
    recovered = b'{"version":1,"data":{}}'
    recovery.write_bytes(recovered)
    old = directory / f"{thermal_file.name}.corrupt.old"
    old.write_bytes(b"not valid JSON")

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            with caplog.at_level(logging.INFO, logger=data.__name__):
                manager = await data.async_get_manager(hass)
            assert [
                (record.levelno, record.getMessage())
                for record in caplog.records
                if record.name == data.__name__
            ] == [
                (
                    logging.WARNING,
                    f"Thermal system storage {thermal_file} is unavailable; stop "
                    "Home Assistant before repairing it and inspect these recovery "
                    f"files: {', '.join(sorted((str(old), str(recovery))))}",
                )
            ]
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            issue = registry.async_get_issue(DOMAIN, "thermal_storage_unavailable")
            assert issue is not None
            assert not issue.is_fixable
            assert issue.translation_placeholders == {
                "original_path": str(thermal_file)
            }
            assert registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
            assert (
                await manager.async_recover_thermal_storage() == "no_longer_quarantined"
            )
            assert not thermal_file.exists()
            assert recovery.read_bytes() == recovered
        finally:
            await hass.async_stop(force=True)


def _keep_in_place_restore(_directory: Path, _thermal_file: Path) -> None:
    """Leave the in-place restore as the active store."""


def _atomic_restore_latest(directory: Path, thermal_file: Path) -> None:
    """Replace the in-place restore with a newer atomic restore."""
    (directory / "latest").replace(thermal_file)


@pytest.mark.parametrize(
    "raw",
    [b'{"version":1,"data":[]}', b'{"data":'],
    ids=["invalid-payload", "invalid-json"],
)
@pytest.mark.parametrize(
    ("after_in_place", "active_revision"),
    [
        pytest.param(_keep_in_place_restore, "restored", id="in-place"),
        pytest.param(_atomic_restore_latest, "latest", id="then-atomic"),
    ],
)
async def test_in_place_restore_at_quarantine_promotion(
    tmp_path: Path,
    raw: bytes,
    after_in_place: Callable[[Path, Path], None],
    active_revision: str,
) -> None:
    """Keep a restore an open writer finishes after corruption was confirmed."""
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    await _save_heat_preferences(tmp_path, {OUTPUT})
    thermal_file.write_bytes(raw)

    def envelope(revision: str) -> bytes:
        return json.dumps(
            {
                "version": data.THERMAL_STORAGE_VERSION,
                "minor_version": 1,
                "key": data.THERMAL_STORAGE_KEY,
                "data": {OUTPUT: {"revision": revision}},
            }
        ).encode()

    restored = envelope("restored")
    (directory / "latest").write_bytes(envelope("latest"))
    recovery_prefix = f"{thermal_file}.recovery."
    corrupt_prefix = f"{thermal_file}.corrupt."
    real_rename = os.rename
    promotions: list[str] = []

    with thermal_file.open("r+b") as writer:

        def finish_restore(src: str, dst: str) -> None:
            if promotions or not (
                src.startswith(recovery_prefix) and dst.startswith(corrupt_prefix)
            ):
                return
            promotions.append(dst)
            # The writer opened the active inode before quarantine moved it.
            before = os.stat(src)
            writer.seek(0)
            writer.truncate()
            writer.write(restored)
            writer.flush()
            os.utime(src, ns=(before.st_atime_ns, before.st_mtime_ns))
            after_in_place(directory, thermal_file)

        def rename(src: str, dst: str) -> None:
            finish_restore(src, dst)
            real_rename(src, dst)

        async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
            try:
                with patch(
                    "homeassistant.components.energy.data.os.rename", side_effect=rename
                ):
                    await data.async_get_manager(hass)
                assert len(promotions) == 1
                assert json_loads(thermal_file.read_bytes())["data"] == {
                    OUTPUT: {"revision": active_revision}
                }
                assert restored in [
                    path.read_bytes()
                    for path in directory.iterdir()
                    if path.name.startswith(thermal_file.name)
                ]
                assert not list(directory.glob(f"{thermal_file.name}.corrupt.*"))
                assert not list(directory.glob(f"{thermal_file.name}.recovery.*"))
                # pylint: disable-next=home-assistant-tests-registry-fixtures
                registry = ir.async_get(hass)
                assert (
                    registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
                )
                assert not [
                    key
                    for key, issue in registry.issues.items()
                    if issue.translation_key == "storage_corruption"
                ]
            finally:
                await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            await ir.async_load(hass)
            manager = await data.async_get_manager(hass)
            assert await manager.async_get_thermal_systems() == {
                OUTPUT: {"revision": active_revision}
            }
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            assert registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
            assert (
                registry.async_get_issue(DOMAIN, "thermal_storage_unavailable") is None
            )
            assert not [
                key
                for key, issue in registry.issues.items()
                if issue.translation_key == "storage_corruption"
            ]
        finally:
            await hass.async_stop(force=True)


async def test_first_use_does_not_log_thermal_storage(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A missing thermal store without recovery artifacts is a normal first use."""
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            with caplog.at_level(logging.INFO, logger=data.__name__):
                manager = await data.async_get_manager(hass)
            assert await manager.async_get_thermal_systems() == {}
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            assert (
                registry.async_get_issue(DOMAIN, "thermal_storage_unavailable") is None
            )
            assert registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
            assert not [
                record for record in caplog.records if record.name == data.__name__
            ]
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize("field", ["version", "minor_version"])
@pytest.mark.parametrize(
    "value",
    [
        pytest.param(0, id="zero"),
        pytest.param(-1, id="negative"),
        pytest.param(True, id="bool-equal"),
        pytest.param(False, id="bool-unequal"),
        pytest.param(1.0, id="float-equal"),
        pytest.param(2.0, id="float-unequal"),
        pytest.param("1", id="string"),
        pytest.param(None, id="null"),
        pytest.param([], id="list"),
        pytest.param({}, id="object"),
    ],
)
async def test_malformed_thermal_storage_version(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, field: str, value: object
) -> None:
    """Quarantine malformed version fields even when their values compare equal."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    envelope = {"version": 1, "minor_version": 1, "data": {}, field: value}
    raw = json.dumps(envelope).encode()
    thermal_file.write_bytes(raw)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            with caplog.at_level(logging.INFO, logger="homeassistant.helpers.storage"):
                manager = await data.async_get_manager(hass)
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
            assert not thermal_file.exists()
            (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
            assert backup.read_bytes() == raw
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            issue = registry.async_get_issue(DOMAIN, "thermal_storage_corrupt")
            assert issue is not None
            assert issue.is_fixable
            assert (
                registry.async_get_issue(DOMAIN, "thermal_storage_unavailable") is None
            )
            assert [
                record.getMessage()
                for record in caplog.records
                if record.name == data.__name__
            ] == [f"Invalid thermal system storage saved as {backup}"]
            assert not [
                record
                for record in caplog.records
                if record.name == "homeassistant.helpers.storage"
                and data.THERMAL_STORAGE_KEY in record.getMessage()
            ]
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    "original",
    [b'{"version":1,"minor_version":2,"data":{}}', b'{"version":2,"data":{}}'],
    ids=["minor", "major"],
)
async def test_newer_thermal_storage_version(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, original: bytes
) -> None:
    """Keep unknown versions intact, including their storage metadata."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_bytes(original)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            assert [
                record.getMessage()
                for record in caplog.records
                if record.name == data.__name__
            ] == [
                f"Thermal system storage {thermal_file} is unavailable; stop Home Assistant "
                "before repairing it and inspect these recovery files: none"
            ]
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            issue = registry.async_get_issue(DOMAIN, "thermal_storage_unavailable")
            assert issue is not None
            assert not issue.is_fixable
            assert issue.severity is ir.IssueSeverity.ERROR
            assert (
                await manager.async_recover_thermal_storage() == "no_longer_quarantined"
            )
        finally:
            await hass.async_stop(force=True)

    assert thermal_file.read_bytes() == original
    assert not list(directory.glob(f"{thermal_file.name}.corrupt.*"))

    for raw, unavailable in ((original, True), (b'{"version":1,"data":{}}', False)):
        thermal_file.write_bytes(raw)
        async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
            try:
                await ir.async_load(hass)
                await data.async_get_manager(hass)
                # pylint: disable-next=home-assistant-tests-registry-fixtures
                registry = ir.async_get(hass)
                issue = registry.async_get_issue(DOMAIN, "thermal_storage_unavailable")
                assert (issue is not None) is unavailable
                assert (
                    registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
                )
            finally:
                await hass.async_stop(force=True)


def _fail_thermal_write(*_args: Any, **_kwargs: Any) -> None:
    raise WriteError("Write failed")


async def _let_commit_finish(_update: asyncio.Task[Any]) -> None:
    """Leave the admitted commit running."""


async def _cancel_commit_twice(update: asyncio.Task[Any]) -> None:
    """Cancel the admitted commit, then check it still accepts cancellation."""
    update.cancel("test cancellation")
    await asyncio.sleep(0)
    assert update.cancel("second cancellation")


@pytest.mark.parametrize(
    ("interrupt", "thermal_write", "outcome", "thermal_kept", "stored_fields"),
    [
        pytest.param(
            _let_commit_finish,
            write_utf8_file_atomic,
            (type(None), "None"),
            False,
            {"retired": True},
            id="committed",
        ),
        pytest.param(
            _cancel_commit_twice,
            write_utf8_file_atomic,
            (asyncio.CancelledError, "test cancellation"),
            False,
            {"retired": True},
            id="cancelled",
        ),
        pytest.param(
            _let_commit_finish,
            _fail_thermal_write,
            (data.ThermalSystemError, "partial_save"),
            True,
            {},
            id="write-failed",
        ),
        pytest.param(
            _cancel_commit_twice,
            _fail_thermal_write,
            (asyncio.CancelledError, "test cancellation"),
            True,
            {},
            id="cancelled-write-failed",
        ),
    ],
)
async def test_shutdown_drains_thermal_commit(
    tmp_path: Path,
    interrupt: Callable[[asyncio.Task[Any]], Awaitable[None]],
    thermal_write: Callable[..., None],
    outcome: tuple[type, str],
    thermal_kept: bool,
    stored_fields: dict[str, bool],
) -> None:
    """The native final write sees the outcome of an already admitted commit."""
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    native_file = directory / data.STORAGE_KEY
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = await data.async_get_manager(hass)
        await manager.async_update(
            {
                "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                    [{"type": "heat", "stat_energy_from": OUTPUT}]
                )
            }
        )
        original = (await manager.async_get_thermal_systems())[OUTPUT]
        await flush_store(manager._store)
        thermal = thermal_file.read_bytes()
        writing = asyncio.Event()
        stopped = asyncio.Event()
        final_write = asyncio.Event()
        release = threading.Event()
        release_listener = asyncio.Event()
        listener_finished = asyncio.Event()
        writes: list[str] = []

        async def preference_listener() -> None:
            await release_listener.wait()
            listener_finished.set()

        manager.async_listen_updates(preference_listener)

        def write(path: str, *args: Any, **kwargs: Any) -> None:
            if path == str(thermal_file):
                writes.append(path)
                hass.loop.call_soon_threadsafe(writing.set)
                if not release.wait(5):
                    raise AssertionError("Test did not release the thermal write")
                thermal_write(path, *args, **kwargs)
                return
            write_utf8_file_atomic(path, *args, **kwargs)

        @callback
        def on_stop(event: Event) -> None:
            stopped.set()

        @callback
        def on_final_write(event: Event) -> None:
            final_write.set()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_FINAL_WRITE, on_final_write)
        with patch(
            "homeassistant.helpers.storage.write_utf8_file_atomic", side_effect=write
        ):
            update = asyncio.create_task(manager.async_update({"energy_sources": []}))
            await asyncio.wait_for(writing.wait(), 5)
            await interrupt(update)
            stop = asyncio.create_task(hass.async_stop(force=True))
            final = asyncio.create_task(final_write.wait())
            try:
                await asyncio.wait_for(stopped.wait(), 5)
                await asyncio.wait((final,), timeout=0.1)
                advanced = final_write.is_set()
                assert await manager.async_get_thermal_systems() == {OUTPUT: original}
            finally:
                release.set()
                try:
                    await asyncio.wait_for(asyncio.shield(final), timeout=1)
                    assert not listener_finished.is_set()
                finally:
                    release_listener.set()
                    try:
                        result = await update
                    except (asyncio.CancelledError, data.ThermalSystemError) as err:
                        result = err
                    finally:
                        await stop
                        await final

        assert not advanced, "Final write started before thermal I/O completed"
        assert writes == [str(thermal_file)]
        # Errors expose their code; cancellations and None compare by text.
        assert (type(result), getattr(result, "code", str(result))) == outcome

        assert json_loads(native_file.read_bytes())["data"]["energy_sources"] == []
        assert (thermal_file.read_bytes() == thermal) is thermal_kept
        stored = json_loads(thermal_file.read_bytes())["data"][OUTPUT]
        assert stored == {"revision": stored["revision"], **stored_fields}
        assert (stored["revision"] == original["revision"]) is thermal_kept
        assert await manager.async_get_thermal_systems() == {}


async def test_missing_thermal_storage_version(tmp_path: Path) -> None:
    """Preserve the bytes of an envelope missing its required version."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    raw = b'{"data":{}}\n'
    thermal_file.write_bytes(raw)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_get_thermal_systems()
            assert not thermal_file.exists()
            (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
            assert backup.read_bytes() == raw
        finally:
            await hass.async_stop(force=True)


async def test_reset_then_readd_heat_output(tmp_path: Path) -> None:
    """A reset with no native outputs cannot make a stale null revision valid."""
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    sources = data.ENERGY_SOURCE_SCHEMA([{"type": "heat", "stat_energy_from": OUTPUT}])
    await _save_heat_preferences(tmp_path, {OUTPUT})
    thermal_file.unlink(missing_ok=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            assert manager.data["energy_sources"] == sources
            assert await manager.async_get_thermal_systems() == {}
            await manager.async_update({"energy_sources": []})
            await flush_store(manager._store)
        finally:
            await hass.async_stop(force=True)

    thermal_file.write_text('{"data":', encoding="utf-8")
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            assert await manager.async_recover_thermal_storage() is None
            assert json_loads(thermal_file.read_bytes())["data"] == {}
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            assert await manager.async_get_thermal_systems() == {}
            await manager.async_update({"energy_sources": sources})
            with pytest.raises(data.ThermalSystemError) as err:
                await manager.async_mutate_thermal_system(OUTPUT, None, None)
            assert err.value.code == "conflict"
            current = (await manager.async_get_thermal_systems())[OUTPUT]
            assert current["revision"]
            assert json_loads(thermal_file.read_bytes())["data"] == {OUTPUT: current}
            await manager.async_update({"device_consumption_water": []})
            assert await manager.async_get_thermal_systems() == {OUTPUT: current}
            await flush_store(manager._store)
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            assert await manager.async_get_thermal_systems() == {OUTPUT: current}
        finally:
            await hass.async_stop(force=True)


async def test_unreadable_thermal_store_without_native_preferences(
    tmp_path: Path,
) -> None:
    """An I/O error cannot turn an existing attachment into a first use."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    raw = json.dumps(
        {
            "version": 1,
            "data": {OUTPUT: {"revision": "stored", "heating": VALID_HEATING}},
        }
    ).encode()
    thermal_file.write_bytes(raw)
    sources = data.ENERGY_SOURCE_SCHEMA([{"type": "heat", "stat_energy_from": OUTPUT}])

    def load(path: str) -> object:
        if path == str(thermal_file):
            raise PermissionError("Temporary read error")
        return load_json(path)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            with patch("homeassistant.helpers.storage.json_util.load_json", new=load):
                manager = await data.async_get_manager(hass)
            assert manager.data is None
            with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
                await manager.async_update({"energy_sources": sources})
            assert manager.data is None
            assert not (directory / data.STORAGE_KEY).exists()
            assert thermal_file.read_bytes() == raw
            assert not list(directory.glob(f"{thermal_file.name}.corrupt.*"))
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            assert manager.data is None
            assert thermal_file.read_bytes() == raw
            with (
                patch(
                    "homeassistant.helpers.storage.write_utf8_file_atomic",
                    new=_fail_write(thermal_file, replace_first=False),
                ),
                pytest.raises(WriteError, match=STORAGE_WRITE_FAILED["message"]),
            ):
                await manager.async_update({"energy_sources": sources})
            assert not (directory / data.STORAGE_KEY).exists()
            assert thermal_file.read_bytes() == raw

            await manager.async_update({"energy_sources": sources})
            await manager.async_update({"device_consumption_water": []})
            with patch(
                "homeassistant.components.recorder.statistics.async_list_statistic_ids",
                return_value=[],
            ):
                system = (await manager.async_get_thermal_systems())[OUTPUT]
            assert system.keys() == {"revision"}
            assert system["revision"] != "stored"
            with pytest.raises(data.ThermalSystemError, match="revision has changed"):
                await manager.async_mutate_thermal_system(OUTPUT, "stored", None)
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    "update",
    [
        pytest.param({"energy_sources": FIRST_SAVE_SOURCES}, id="heat"),
        pytest.param({"energy_sources": []}, id="no_sources"),
        pytest.param(
            {"device_consumption": [{"stat_consumption": INPUT}]}, id="device_only"
        ),
    ],
)
async def test_unreadable_thermal_store_blocks_every_first_save(
    tmp_path: Path, update: dict[str, Any]
) -> None:
    """No first save may land before unreadable links can be retired."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    raw = json.dumps(
        {
            "version": 1,
            "data": {OUTPUT: {"revision": "stored", "heating": VALID_HEATING}},
        }
    ).encode()
    thermal_file.write_bytes(raw)

    def load(path: str) -> object:
        if path == str(thermal_file):
            raise PermissionError("Temporary read error")
        return load_json(path)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        client = _EnergyClient(hass)
        try:
            with patch("homeassistant.helpers.storage.json_util.load_json", new=load):
                await data.async_get_manager(hass)
            rejected = await client.command("save_prefs", **update)
            assert rejected["error"] == THERMAL_UNAVAILABLE
            assert (await client.command("get_prefs"))["error"]["code"] == "not_found"
        finally:
            client.connection.async_handle_close()
            await hass.async_stop(force=True)

    assert not (directory / data.STORAGE_KEY).exists()
    assert thermal_file.read_bytes() == raw


async def test_reset_clears_only_matching_core_corruption_issue(tmp_path: Path) -> None:
    """Clear the Core repair only after the replacement exists on disk."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_text('{"data":', encoding="utf-8")

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            await data.async_get_manager(hass)
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            await ir.async_load(hass)
            manager = await data.async_get_manager(hass)
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            (matching,) = (key for key in registry.issues if key[0] == "homeassistant")
            unrelated = "storage_corruption_energy_other"
            ir.async_create_issue(
                hass,
                "homeassistant",
                unrelated,
                is_fixable=True,
                is_persistent=True,
                severity=ir.IssueSeverity.CRITICAL,
                translation_key="storage_corruption",
                translation_placeholders={
                    "storage_key": data.STORAGE_KEY,
                    "original_path": str(directory / data.STORAGE_KEY),
                },
            )
            with (
                patch.object(
                    AtomicWriter, "open", side_effect=WriteError("Write failed")
                ),
                pytest.raises(WriteError, match="Write failed"),
            ):
                await manager.async_recover_thermal_storage()
            assert matching in registry.issues
            assert not thermal_file.exists()

            assert await manager.async_recover_thermal_storage() is None
            assert stat.S_IMODE(thermal_file.stat().st_mode) == 0o644
            assert matching not in registry.issues
            assert registry.async_get_issue("homeassistant", unrelated) is not None
            (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
            assert backup.read_text(encoding="utf-8") == '{"data":'
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            await ir.async_load(hass)
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            registry = ir.async_get(hass)
            assert matching not in registry.issues
            assert registry.async_get_issue("homeassistant", unrelated) is not None
        finally:
            await hass.async_stop(force=True)


async def test_thermal_repair_exposes_confirmed_backup(tmp_path: Path) -> None:
    """Show the backup created by quarantine, even if another file exists."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_text('{"version":1,"data":[]}', encoding="utf-8")
    other = directory / f"{thermal_file.name}.corrupt.other"
    other.write_text("older copy", encoding="utf-8")

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            issue_handler.async_setup(hass)
            hass.config.components.add(DOMAIN)
            await data.async_get_manager(hass)
            (backup,) = set(directory.glob(f"{thermal_file.name}.corrupt.*")) - {other}
            form = await repairs.repairs_flow_manager(hass).async_init(
                DOMAIN, context={"issue_id": "thermal_storage_corrupt"}
            )
            assert form["description_placeholders"] == {
                "backup_path": str(backup),
                "original_path": str(thermal_file),
            }
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            issue_handler.async_setup(hass)
            hass.config.components.add(DOMAIN)
            await data.async_get_manager(hass)
            form = await repairs.repairs_flow_manager(hass).async_init(
                DOMAIN, context={"issue_id": "thermal_storage_corrupt"}
            )
            assert form["description_placeholders"] == {
                "backup_path": ", ".join(sorted((str(backup), str(other)))),
                "original_path": str(thermal_file),
            }
        finally:
            await hass.async_stop(force=True)


@pytest.fixture
async def first_link_store(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    """Prepare a fresh config or native Heat preferences with no thermal store."""
    thermal_file = tmp_path / ".storage" / data.THERMAL_STORAGE_KEY
    if request.param:
        await _save_heat_preferences(tmp_path, {OUTPUT})
        thermal_file.unlink(missing_ok=True)
    return thermal_file


@pytest.mark.parametrize(
    ("first_link_store", "revision_type", "store_written"),
    [(False, str, True), (True, type(None), False)],
    ids=["first-use", "existing-heat"],
    indirect=["first_link_store"],
)
async def test_first_link_uses_read_api_revision(
    tmp_path: Path, first_link_store: Path, revision_type: type, store_written: bool
) -> None:
    """Link from a missing sidecar using the revision observed by the UI."""
    thermal_file = first_link_store
    sources = [{"type": "heat", "stat_energy_from": OUTPUT}]
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        energy_ws.async_setup(hass)
        command = _EnergyClient(hass).command
        try:
            assert not thermal_file.exists()
            assert (await command("get_thermal_systems"))["result"] == {}
            assert (
                await command(
                    "save_prefs",
                    energy_sources=sources,
                    device_consumption=[{"stat_consumption": INPUT}],
                )
            )["success"]
            systems = (await command("get_thermal_systems"))["result"]
            revision = systems.get(OUTPUT, {}).get("revision")
            assert isinstance(revision, revision_type)
            assert thermal_file.exists() == store_written
            with (
                patch(
                    "homeassistant.components.recorder.statistics.async_list_statistic_ids",
                    return_value=[
                        {
                            "statistic_id": INPUT,
                            "statistics_unit_of_measurement": "kWh",
                            "has_sum": True,
                        }
                    ],
                ),
                patch(
                    "homeassistant.components.recorder.is_entity_recorded",
                    return_value=True,
                ),
            ):
                result = await command(
                    "mutate_thermal_system",
                    action="set",
                    output_statistic_id=OUTPUT,
                    revision=revision,
                    input=VALID_HEATING["input"],
                )
            assert result["success"], result
            linked = result["result"]
            assert linked["revision"] != revision
            assert linked["heating"]["input"] == VALID_HEATING["input"]
            assert (
                json_loads(thermal_file.read_bytes())["data"][OUTPUT]["revision"]
                == (linked["revision"])
            )
        finally:
            await hass.async_stop(force=True)
