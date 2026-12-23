"""Test switching debug recording on and off per pipeline."""

from datetime import timedelta
import os
from pathlib import Path
import shutil
import time
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from homeassistant.components.assist_pipeline import CONFIG_SCHEMA, async_get_pipeline
from homeassistant.components.assist_pipeline.const import (
    CONF_DEBUG_RECORDING,
    CONF_DIR,
    CONF_MAX_AGE,
    DATA_CONFIG,
    DOMAIN,
)
from homeassistant.components.assist_pipeline.debug_recording import (
    DEFAULT_RECORDING_DIR,
    ISSUE_DIRECTORY,
    KEY_DEBUG_RECORDING,
    DebugRecording,
    prepare_default_directory,
    prune_recordings,
)
from homeassistant.const import CONF_ENABLED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

pytestmark = pytest.mark.usefixtures("init_components")


async def _async_get_state(client: MockHAClientWebSocket) -> dict[str, Any]:
    await client.send_json_auto_id({"type": "assist_pipeline/debug_recording/get"})
    msg = await client.receive_json()
    assert msg["success"]
    return msg["result"]


async def _async_set(
    client: MockHAClientWebSocket, pipeline_id: str, enabled: bool, **extra: Any
) -> dict[str, Any]:
    await client.send_json_auto_id(
        {
            "type": "assist_pipeline/debug_recording/set",
            "pipeline_id": pipeline_id,
            "enabled": enabled,
            **extra,
        }
    )
    return await client.receive_json()


async def test_debug_recording_off_by_default(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> None:
    """Test no pipeline records until switched on."""
    client = await hass_ws_client(hass)

    state = await _async_get_state(client)

    assert state["configured_in_yaml"] is False
    assert state["pipelines"] == {}
    assert Path(state["directory"]).parent == tmp_path


async def test_debug_recording_switch_on_and_off(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pipeline is switched on for a limited time and off again."""
    pipeline_id = async_get_pipeline(hass).id
    client = await hass_ws_client(hass)
    freezer.move_to("2025-10-31 12:00:00+00:00")

    msg = await _async_set(client, pipeline_id, True)
    assert msg["success"]
    assert msg["result"]["pipelines"] == {pipeline_id: "2025-10-31T12:30:00+00:00"}

    msg = await _async_set(client, pipeline_id, False)
    assert msg["success"]
    assert msg["result"]["pipelines"] == {}


async def test_debug_recording_pipelines_are_independent(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test switching off one pipeline keeps the other recording."""
    first = async_get_pipeline(hass).id
    second = "conversation.home_assistant"
    client = await hass_ws_client(hass)

    assert (await _async_set(client, first, True))["success"]
    assert (await _async_set(client, second, True))["success"]

    msg = await _async_set(client, first, False)
    assert set(msg["result"]["pipelines"]) == {second}


async def test_debug_recording_expires(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recording stops when the time is up."""
    pipeline_id = async_get_pipeline(hass).id
    client = await hass_ws_client(hass)

    assert (await _async_set(client, pipeline_id, True, minutes=5))["success"]

    freezer.tick(timedelta(minutes=4))
    async_fire_time_changed(hass)
    assert (await _async_get_state(client))["pipelines"].keys() == {pipeline_id}

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    assert (await _async_get_state(client))["pipelines"] == {}


async def test_debug_recording_extended_by_switching_on_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching on again replaces the earlier timer."""
    pipeline_id = async_get_pipeline(hass).id
    client = await hass_ws_client(hass)

    for minutes in (5, 20):
        assert (await _async_set(client, pipeline_id, True, minutes=minutes))["success"]

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    assert (await _async_get_state(client))["pipelines"].keys() == {pipeline_id}


@pytest.mark.parametrize("pipeline_id", ["unknown", "conversation.missing"])
async def test_debug_recording_unknown_pipeline(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, pipeline_id: str
) -> None:
    """Test an unknown pipeline cannot be switched on."""
    client = await hass_ws_client(hass)

    msg = await _async_set(client, pipeline_id, True)
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"
    assert (await _async_get_state(client))["pipelines"] == {}


async def test_debug_recording_switch_off_unknown_pipeline(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a pipeline that no longer exists can still be switched off."""
    client = await hass_ws_client(hass)

    msg = await _async_set(client, "deleted", False)
    assert msg["success"]
    assert msg["result"]["pipelines"] == {}


async def test_debug_recording_expires_without_timer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recording is off after the deadline even if the timer did not fire."""
    client = await hass_ws_client(hass)
    assert (await _async_set(client, async_get_pipeline(hass).id, True))["success"]

    freezer.tick(timedelta(minutes=31))

    assert (await _async_get_state(client))["pipelines"] == {}


async def test_debug_recording_stops_on_shutdown(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test no recording timer outlives Home Assistant."""
    client = await hass_ws_client(hass)
    assert (await _async_set(client, async_get_pipeline(hass).id, True))["success"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert hass.data[KEY_DEBUG_RECORDING].expires_at == {}


async def test_debug_recording_yaml_is_read_only(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    tmp_path: Path,
) -> None:
    """Test a recording directory from YAML records always and cannot be changed."""
    hass.data[DATA_CONFIG][CONF_DEBUG_RECORDING] = {
        CONF_ENABLED: True,
        CONF_DIR: str(tmp_path),
    }
    client = await hass_ws_client(hass)

    assert await _async_get_state(client) == {
        "configured_in_yaml": True,
        "directory": str(tmp_path),
        "pipelines": {},
    }

    msg = await _async_set(client, async_get_pipeline(hass).id, True)
    assert not msg["success"]
    assert msg["error"]["code"] == "not_allowed"


@pytest.mark.parametrize("minutes", [0, 7 * 24 * 60 + 1])
async def test_debug_recording_invalid_duration(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, minutes: int
) -> None:
    """Test durations outside the allowed range are refused."""
    client = await hass_ws_client(hass)

    msg = await _async_set(client, async_get_pipeline(hass).id, True, minutes=minutes)
    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


@pytest.mark.parametrize(
    "message",
    [
        {"type": "assist_pipeline/debug_recording/get"},
        {
            "type": "assist_pipeline/debug_recording/set",
            "pipeline_id": "any",
            "enabled": True,
        },
    ],
)
async def test_debug_recording_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    message: dict[str, Any],
) -> None:
    """Test non-admin users cannot read or change debug recording."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json_auto_id(message)
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


def _write_run(
    directory: Path, run_id: str, size: int, mtime: float, name: str = "pipeline"
) -> Path:
    run_dir = directory / name / run_id
    run_dir.mkdir(parents=True)
    wav = run_dir / "01_stt-engine.wav"
    wav.write_bytes(b"\0" * size)
    os.utime(wav, (mtime, mtime))
    return run_dir


def test_prune_recordings_deletes_oldest_runs_first(tmp_path: Path) -> None:
    """Test whole runs are deleted, oldest first, until the rest fits."""
    oldest = _write_run(tmp_path, "oldest", 100, 1000)
    middle = _write_run(tmp_path, "middle", 100, 2000)
    newest = _write_run(tmp_path, "newest", 100, 3000)

    prune_recordings(tmp_path, 200, None)

    assert not oldest.exists()
    assert middle.exists()
    assert newest.exists()


def test_prune_recordings_removes_empty_parent_directories(tmp_path: Path) -> None:
    """Test a pipeline or device directory is removed with its last run."""
    old = _write_run(tmp_path / "device", "old", 100, 1000, name="old pipeline")
    new = _write_run(tmp_path, "new", 100, 2000)

    prune_recordings(tmp_path, 100, None)

    assert not old.exists()
    assert not (tmp_path / "device").exists()
    assert new.exists()
    assert tmp_path.exists()


def test_prune_recordings_keeps_recordings_that_fit(tmp_path: Path) -> None:
    """Test nothing is deleted while the recordings fit."""
    run = _write_run(tmp_path, "run", 100, 1000)

    prune_recordings(tmp_path, 100, None)

    assert run.exists()


def test_prepare_default_directory_creates_private_directory(tmp_path: Path) -> None:
    """Test the directory is created for the owner only."""
    directory = tmp_path / "recording"

    assert prepare_default_directory(directory)

    assert directory.stat().st_mode & 0o777 == 0o700


def test_prepare_default_directory_empties_existing_directory(tmp_path: Path) -> None:
    """Test recordings left behind by an earlier start are deleted."""
    directory = tmp_path / "recording"
    stale = _write_run(directory, "stale", 100, 1000)

    assert prepare_default_directory(directory)

    assert directory.is_dir()
    assert not stale.exists()


def test_prepare_default_directory_rejects_symbolic_link(tmp_path: Path) -> None:
    """Test a symbolic link in the way is neither followed nor deleted."""
    target = _write_run(tmp_path / "elsewhere", "run", 100, 1000)
    directory = tmp_path / "recording"
    directory.symlink_to(tmp_path / "elsewhere")

    assert not prepare_default_directory(directory)

    assert target.exists()
    assert directory.is_symlink()


def test_prepare_default_directory_rejects_file(tmp_path: Path) -> None:
    """Test a file in the way is not deleted."""
    directory = tmp_path / "recording"
    directory.write_text("keep")

    assert not prepare_default_directory(directory)

    assert directory.read_text() == "keep"


async def test_unusable_directory_raises_repair_that_deletes_it(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    tmp_path: Path,
) -> None:
    """Test recording stays off until the user lets us delete what is in the way."""
    assert await async_setup_component(hass, "repairs", {})
    directory = tmp_path / DEFAULT_RECORDING_DIR
    shutil.rmtree(directory)
    directory.symlink_to(tmp_path)
    debug_recording = hass.data[KEY_DEBUG_RECORDING] = DebugRecording(hass)
    await debug_recording.async_prepare_default_directory()
    debug_recording.enable("pipeline", timedelta(minutes=5))

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_DIRECTORY)
    assert issue is not None
    assert issue.translation_placeholders == {"directory": str(directory)}
    assert debug_recording.session("pipeline") is None

    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_DIRECTORY)
    assert data["step_id"] == "confirm"
    data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "create_entry"
    assert directory.is_dir()
    assert not directory.is_symlink()
    assert tmp_path.exists()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_DIRECTORY) is None
    assert debug_recording.session("pipeline") is not None


async def test_no_repair_when_yaml_directory_is_configured(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, tmp_path: Path
) -> None:
    """Test an unusable temporary directory doesn't matter with a configured dir."""
    hass.data[DATA_CONFIG] = CONFIG_SCHEMA(
        {DOMAIN: {CONF_DEBUG_RECORDING: {CONF_DIR: str(tmp_path / "yaml")}}}
    )[DOMAIN]
    shutil.rmtree(tmp_path / DEFAULT_RECORDING_DIR)
    (tmp_path / DEFAULT_RECORDING_DIR).symlink_to(tmp_path)
    debug_recording = hass.data[KEY_DEBUG_RECORDING] = DebugRecording(hass)

    await debug_recording.async_prepare_default_directory()
    debug_recording.enable("pipeline", timedelta(minutes=5))

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_DIRECTORY) is None
    assert debug_recording.session("pipeline") is not None


async def test_repair_aborts_when_directory_cannot_be_deleted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    tmp_path: Path,
) -> None:
    """Test the issue stays when the directory can't be deleted."""
    assert await async_setup_component(hass, "repairs", {})
    shutil.rmtree(tmp_path / DEFAULT_RECORDING_DIR)
    (tmp_path / DEFAULT_RECORDING_DIR).write_text("in the way")
    debug_recording = hass.data[KEY_DEBUG_RECORDING] = DebugRecording(hass)
    await debug_recording.async_prepare_default_directory()
    client = await hass_client()
    data = await start_repair_fix_flow(client, DOMAIN, ISSUE_DIRECTORY)

    with patch(
        "homeassistant.components.assist_pipeline.debug_recording.reset_default_directory",
        side_effect=PermissionError,
    ):
        data = await process_repair_fix_flow(client, data["flow_id"])

    assert data["type"] == "abort"
    assert data["reason"] == "delete_failed"
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_DIRECTORY) is not None


def test_prune_recordings_only_deletes_recordings_of_runs(tmp_path: Path) -> None:
    """Test unrelated files and the configured directory are never deleted."""
    run = _write_run(tmp_path, "run", 100, 1000)
    unrelated = run / "notes.txt"
    unrelated.write_text("keep")
    stray = tmp_path / "stray.wav"
    stray.write_bytes(b"\0" * 100)
    stray_in_pipeline = tmp_path / "pipeline" / "stray.wav"
    stray_in_pipeline.write_bytes(b"\0" * 100)
    wav_directory = run / "directory.wav"
    wav_directory.mkdir()
    (wav_directory / "inside.txt").write_text("keep")
    link = run / "link.wav"
    link.symlink_to(stray)

    prune_recordings(tmp_path, 0, None)

    assert not (run / "01_stt-engine.wav").exists()
    assert unrelated.exists()
    assert stray.exists()
    assert stray_in_pipeline.exists()
    assert (wav_directory / "inside.txt").exists()
    assert link.is_symlink()
    assert tmp_path.exists()


def test_prune_recordings_keeps_recently_modified_runs(tmp_path: Path) -> None:
    """Test a run that only just started is not deleted."""
    now = time.time()
    fresh = _write_run(tmp_path, "fresh", 100, now - 10)
    older = _write_run(tmp_path, "older", 100, now - 600)

    prune_recordings(tmp_path, 0, None)

    assert fresh.exists()
    assert not older.exists()


def test_prune_recordings_keeps_active_runs(tmp_path: Path) -> None:
    """Test a run that is still being recorded is not deleted."""
    active = _write_run(tmp_path, "active", 100, 1000)
    finished = _write_run(tmp_path, "finished", 100, 2000)

    prune_recordings(tmp_path, 100, None, frozenset({active}))

    assert active.exists()
    assert not finished.exists()


def test_prune_recordings_deletes_runs_older_than_max_age(tmp_path: Path) -> None:
    """Test runs past the maximum age are deleted even when they fit."""
    now = time.time()
    old = _write_run(tmp_path, "old", 100, now - 7200)
    recent = _write_run(tmp_path, "recent", 100, now - 600)

    prune_recordings(tmp_path, None, timedelta(hours=1))

    assert not old.exists()
    assert recent.exists()


async def test_prune_applies_defaults_to_temporary_directory(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Test the temporary directory is limited without any options."""
    directory = Path(hass.data[KEY_DEBUG_RECORDING].directory)
    old = _write_run(directory, "old", 100, time.time() - 2 * 86400)
    recent = _write_run(directory, "recent", 100, time.time() - 600)

    await hass.data[KEY_DEBUG_RECORDING].async_prune()

    assert not old.exists()
    assert recent.exists()


@pytest.mark.parametrize(
    ("options", "old_deleted"),
    [
        pytest.param({}, False, id="no_options"),
        pytest.param({CONF_MAX_AGE: {"hours": 1}}, True, id="max_age"),
    ],
)
async def test_prune_only_limits_yaml_directory_when_configured(
    hass: HomeAssistant,
    tmp_path: Path,
    options: dict[str, Any],
    old_deleted: bool,
) -> None:
    """Test a directory in the YAML configuration is only limited by its options."""
    yaml_directory = tmp_path / "yaml"
    hass.data[DATA_CONFIG] = CONFIG_SCHEMA(
        {DOMAIN: {CONF_DEBUG_RECORDING: {CONF_DIR: str(yaml_directory), **options}}}
    )[DOMAIN]
    old = _write_run(yaml_directory, "old", 100, time.time() - 7200)

    await hass.data[KEY_DEBUG_RECORDING].async_prune()

    assert old.exists() is not old_deleted


async def test_prune_failure_is_logged(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a failure to delete recordings does not raise."""
    with patch(
        "homeassistant.components.assist_pipeline.debug_recording.prune_recordings",
        side_effect=PermissionError,
    ):
        await hass.data[KEY_DEBUG_RECORDING].async_prune()

    assert "Could not delete old debug recordings" in caplog.text


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        pytest.param(
            {"debug_recording_dir": "/share/assist"},
            {"debug_recording": {"enabled": True, "dir": "/share/assist"}},
            id="deprecated_dir",
        ),
        pytest.param(
            {
                "debug_recording_dir": "/share/assist",
                "debug_recording": {"enabled": False, "dir": "/share/other"},
            },
            {"debug_recording": {"enabled": False, "dir": "/share/other"}},
            id="deprecated_dir_does_not_override",
        ),
        pytest.param(
            {"debug_recording": {"max_age": {"days": 2}}},
            {"debug_recording": {"max_age": timedelta(days=2)}},
            id="nested",
        ),
    ],
)
def test_config_schema(config: dict[str, Any], expected: dict[str, Any]) -> None:
    """Test the options of the YAML configuration."""
    assert CONFIG_SCHEMA({DOMAIN: config})[DOMAIN] == expected


@pytest.mark.parametrize(
    "debug_recording",
    [
        {"max_size_mb": 0},
        {"enabled": "maybe"},
        {"unknown": 1},
    ],
)
def test_config_schema_invalid(debug_recording: dict[str, Any]) -> None:
    """Test invalid options of the YAML configuration are rejected."""
    with pytest.raises(probatio.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"debug_recording": debug_recording}})


async def test_debug_recording_enabled_in_yaml_uses_temporary_directory(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> None:
    """Test enabling recording without a directory records to the temporary one."""
    hass.data[DATA_CONFIG] = CONFIG_SCHEMA(
        {DOMAIN: {CONF_DEBUG_RECORDING: {CONF_ENABLED: True}}}
    )[DOMAIN]
    client = await hass_ws_client(hass)

    state = await _async_get_state(client)

    assert state["configured_in_yaml"] is True
    assert Path(state["directory"]).parent == tmp_path
