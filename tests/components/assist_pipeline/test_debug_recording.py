"""Test cleaning up the Assist pipeline debug recordings."""

from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import AbstractContextManager
from datetime import timedelta
import os
from pathlib import Path
import shutil
import time
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import assist_pipeline, stt
from homeassistant.components.assist_pipeline.const import (
    CONF_DEBUG_RECORDING_DIR,
    DOMAIN,
    MS_PER_CHUNK,
)
from homeassistant.components.assist_pipeline.debug_recording import (
    ISSUE_LEFT_OVER,
    ISSUE_STILL_ENABLED,
    STORAGE_KEY,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import make_10ms_chunk

WAKE = Path("satellite", "Home Assistant", "1", "00_wake-wake_word.test.wav")
STT = Path("satellite", "Home Assistant", "1", "01_stt-stt.test.wav")
OTHER_RUN_STT = Path("Home Assistant", "2", "01_stt-stt.test.wav")
# The pipeline name "Local/English" adds a directory level.
NESTED_RUN_STT = Path("satellite", "Local", "English", "3", "01_stt-stt.test.wav")
# An empty pipeline name without a device writes the run directly below.
ROOT_RUN_STT = Path("4", "01_stt-stt.test.wav")
RECORDINGS = (WAKE, STT, OTHER_RUN_STT, NESTED_RUN_STT, ROOT_RUN_STT)
OTHER_FILE = Path("notes.txt")
OTHER_WAV = Path("sounds", "01_doorbell.wav")
# Numbered audio in a numeric directory, like a shared media directory has.
NUMBERED_WAV = Path("music", "1999", "01_intro.wav")
EMPTY_DIR = Path("empty")
KEPT_FILES = [
    EMPTY_DIR,
    NUMBERED_WAV.parent.parent,
    NUMBERED_WAV.parent,
    NUMBERED_WAV,
    OTHER_FILE,
    OTHER_WAV.parent,
    OTHER_WAV,
]


async def _audio_stream(*chunks: bytes) -> AsyncGenerator[bytes]:
    for chunk in chunks:
        yield chunk


def _write_recordings(recording_dir: Path, days_old: int) -> None:
    """Write recordings like the debug recording thread leaves behind."""
    modified = time.time() - days_old * 86400
    for recording in RECORDINGS:
        path = recording_dir / recording
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\0" * 500_000)
        os.utime(path, (modified, modified))
    (recording_dir / OTHER_FILE).write_text("keep")
    (recording_dir / OTHER_WAV).parent.mkdir()
    (recording_dir / OTHER_WAV).write_bytes(b"keep")
    (recording_dir / NUMBERED_WAV).parent.mkdir(parents=True)
    (recording_dir / NUMBERED_WAV).write_bytes(b"keep")
    (recording_dir / EMPTY_DIR).mkdir()


def _delete_one_then_fail(recording_dir: Path, skip_dirs: list[Path]) -> None:
    """Delete one recording, then fail like a file without write access."""
    (recording_dir / WAKE).unlink()
    raise PermissionError


def _list_files(recording_dir: Path) -> list[Path]:
    """Return the files and directories below the recording directory."""
    return sorted(path.relative_to(recording_dir) for path in recording_dir.rglob("*"))


def _stored_dirs(hass_storage: dict[str, Any]) -> list[str]:
    """Return the stored recording directories."""
    return hass_storage[STORAGE_KEY]["data"]["recording_dirs"]


async def _async_setup(hass: HomeAssistant, recording_dir: Path | None) -> None:
    """Set up Assist pipeline, with or without a debug recording directory."""
    config: dict[str, Any] = {}
    if recording_dir is not None:
        config[CONF_DEBUG_RECORDING_DIR] = str(recording_dir)
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
def left_over_dir(tmp_path: Path, hass_storage: dict[str, Any]) -> Path:
    """Return a directory that was used for debug recordings before."""
    _write_recordings(tmp_path, days_old=1)
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"recording_dirs": [str(tmp_path)]},
    }
    return tmp_path


@pytest.mark.usefixtures("init_supporting_components")
async def test_left_over_repair(
    hass: HomeAssistant,
    left_over_dir: Path,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue for recordings left after turning recording off."""
    await _async_setup(hass, None)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {
        "count": "5",
        "size": "2.5",
        "path": str(left_over_dir),
    }

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_LEFT_OVER)
    assert flow["step_id"] == "confirm"

    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"

    # Files that aren't recordings, and directories that weren't emptied, are kept.
    assert await hass.async_add_executor_job(_list_files, left_over_dir) == KEPT_FILES
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None
    assert _stored_dirs(hass_storage) == []


@pytest.mark.usefixtures("init_supporting_components")
async def test_left_over_after_changing_directory(
    hass: HomeAssistant,
    left_over_dir: Path,
    tmp_path_factory: pytest.TempPathFactory,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the previous directory counts as left over after changing it."""
    new_dir = tmp_path_factory.mktemp("new")
    await _async_setup(hass, new_dir)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER)
    assert issue is not None
    assert issue.translation_placeholders["path"] == str(left_over_dir)
    assert _stored_dirs(hass_storage) == [str(left_over_dir), str(new_dir)]


def _delete_recordings(recording_dir: Path) -> None:
    """Delete the recordings, like a user cleaning up by hand."""
    for recording in RECORDINGS:
        (recording_dir / recording).unlink()


def _make_recordings_active(recording_dir: Path) -> None:
    """Mark the recordings as just written, like a run that is still recording."""
    for recording in RECORDINGS:
        os.utime(recording_dir / recording)


def _walk_with_error(
    top: Path, onerror: Callable[[OSError], None]
) -> Iterator[tuple[str, list[str], list[str]]]:
    """Fail like a directory that can't be listed."""
    onerror(PermissionError())
    return iter([])


@pytest.mark.parametrize(
    "remove",
    [
        pytest.param(_delete_recordings, id="recordings"),
        pytest.param(shutil.rmtree, id="directory"),
    ],
)
@pytest.mark.usefixtures("init_supporting_components")
async def test_left_over_deleted_manually(
    hass: HomeAssistant,
    left_over_dir: Path,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    remove: Callable[[Path], None],
) -> None:
    """Test a previous directory without recordings is forgotten."""
    await hass.async_add_executor_job(remove, left_over_dir)
    await _async_setup(hass, None)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None
    assert _stored_dirs(hass_storage) == []


@pytest.mark.usefixtures("init_supporting_components")
async def test_left_over_kept_while_recording_active(
    hass: HomeAssistant,
    left_over_dir: Path,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a previous directory with skipped recordings is checked again."""
    await hass.async_add_executor_job(_make_recordings_active, left_over_dir)
    await _async_setup(hass, None)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None
    assert _stored_dirs(hass_storage) == [str(left_over_dir)]

    freezer.tick(timedelta(days=1, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is not None


@pytest.mark.parametrize(
    ("patcher", "stored_dirs"),
    [
        pytest.param(
            patch.object(Path, "lstat", side_effect=PermissionError),
            1,
            id="unreadable_recording",
        ),
        pytest.param(
            patch.object(Path, "lstat", side_effect=FileNotFoundError),
            0,
            id="recording_removed",
        ),
        pytest.param(
            patch.object(os, "walk", side_effect=_walk_with_error),
            1,
            id="unlistable_directory",
        ),
        pytest.param(
            patch.object(Path, "stat", side_effect=PermissionError),
            1,
            id="unreadable_directory",
        ),
    ],
)
@pytest.mark.usefixtures("init_supporting_components", "left_over_dir")
async def test_left_over_scan_errors(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    patcher: AbstractContextManager[Any],
    stored_dirs: int,
) -> None:
    """Test a previous directory is only forgotten when nothing was skipped."""
    with patcher:
        await _async_setup(hass, None)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None
    assert len(_stored_dirs(hass_storage)) == stored_dirs


@pytest.mark.usefixtures("init_supporting_components")
async def test_left_over_repair_delete_failed(
    hass: HomeAssistant,
    left_over_dir: Path,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the fix flow aborts when the recordings can't be deleted."""
    await _async_setup(hass, None)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_LEFT_OVER)
    with patch(
        "homeassistant.components.assist_pipeline.repairs.delete_debug_recordings",
        side_effect=_delete_one_then_fail,
    ):
        result = await process_repair_fix_flow(client, flow["flow_id"])

    assert result["type"] == "abort"
    assert result["reason"] == "delete_failed"
    # The issue shows the recordings that are left.
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER)
    assert issue is not None
    assert issue.translation_placeholders == {
        "count": "4",
        "size": "2.0",
        "path": str(left_over_dir),
    }


_lstat = Path.lstat


def _lstat_unreadable_wake(path: Path) -> os.stat_result:
    """Fail for the wake word recording, like a file without read access."""
    if path.name == WAKE.name:
        raise PermissionError
    return _lstat(path)


@pytest.mark.usefixtures("init_supporting_components")
async def test_left_over_repair_scan_failed(
    hass: HomeAssistant,
    left_over_dir: Path,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test the fix flow aborts when a recording can't be read."""
    await _async_setup(hass, None)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_LEFT_OVER)
    with patch.object(Path, "lstat", _lstat_unreadable_wake):
        result = await process_repair_fix_flow(client, flow["flow_id"])

    assert result["type"] == "abort"
    assert result["reason"] == "delete_failed"
    # The readable recordings are deleted, and the directory is checked again.
    for recording in RECORDINGS:
        assert await hass.async_add_executor_job(
            (left_over_dir / recording).exists
        ) == (recording == WAKE)
    assert _stored_dirs(hass_storage) == [str(left_over_dir)]


@pytest.mark.usefixtures("init_supporting_components")
async def test_other_dir_unreadable(
    hass: HomeAssistant,
    left_over_dir: Path,
    tmp_path_factory: pytest.TempPathFactory,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the directories are checked again when another one can't be read."""
    new_dir = tmp_path_factory.mktemp("new")
    await hass.async_add_executor_job(_write_recordings, new_dir, 8)
    with patch.object(Path, "stat", side_effect=PermissionError):
        await _async_setup(hass, new_dir)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is None
    assert _stored_dirs(hass_storage) == [str(left_over_dir), str(new_dir)]

    freezer.tick(timedelta(days=1, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is not None
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is not None


@pytest.mark.usefixtures("init_supporting_components")
async def test_still_enabled_repair(
    hass: HomeAssistant,
    tmp_path: Path,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue for recording that was left on for more than 7 days."""
    await hass.async_add_executor_job(_write_recordings, tmp_path, 8)
    await _async_setup(hass, tmp_path)

    assert _stored_dirs(hass_storage) == [str(tmp_path)]
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {
        "count": "5",
        "size": "2.5",
        "path": str(tmp_path),
    }

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_STILL_ENABLED)
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"

    assert await hass.async_add_executor_job(_list_files, tmp_path) == KEPT_FILES
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is None


@pytest.mark.usefixtures("init_supporting_components")
async def test_still_enabled_checked_daily(
    hass: HomeAssistant,
    tmp_path: Path,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the recording age is checked again every day."""
    await hass.async_add_executor_job(_write_recordings, tmp_path, 6)
    await _async_setup(hass, tmp_path)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is None

    freezer.tick(timedelta(days=1, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is not None


@pytest.mark.usefixtures("init_supporting_components")
async def test_failed_save_retried(
    hass: HomeAssistant,
    tmp_path: Path,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """Test the directories are saved again after a write that was lost."""
    # Store logs a failed write instead of raising it.
    with patch.object(Store, "async_save"):
        await _async_setup(hass, tmp_path)
    assert STORAGE_KEY not in hass_storage

    freezer.tick(timedelta(days=1, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _stored_dirs(hass_storage) == [str(tmp_path)]


def _write_symlinked_recordings(recording_dir: Path, external_dir: Path) -> None:
    """Link a directory and a file with recordings outside the recording directory."""
    _write_recordings(external_dir, days_old=8)
    (recording_dir / "linked").symlink_to(external_dir, target_is_directory=True)
    run_dir = recording_dir / "Home Assistant" / "5"
    run_dir.mkdir(parents=True)
    (run_dir / "00_wake-linked.wav").symlink_to(external_dir / WAKE)


@pytest.mark.parametrize(
    ("current", "previous"),
    [
        pytest.param("new", "", id="current_in_previous"),
        pytest.param("other/../new", "", id="current_in_previous_other_spelling"),
        pytest.param("", "old", id="previous_in_current"),
    ],
)
@pytest.mark.usefixtures("init_supporting_components")
async def test_nested_directories(
    hass: HomeAssistant,
    tmp_path: Path,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    current: str,
    previous: str,
) -> None:
    """Test recordings of a nested directory are not counted or deleted as another's."""
    current_dir = tmp_path / current
    previous_dir = tmp_path / previous
    await hass.async_add_executor_job(_write_recordings, previous_dir, 8)
    await hass.async_add_executor_job(_write_recordings, current_dir, 8)
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"recording_dirs": [str(previous_dir)]},
    }
    await _async_setup(hass, current_dir)

    for issue_id in (ISSUE_LEFT_OVER, ISSUE_STILL_ENABLED):
        issue = issue_registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.translation_placeholders["count"] == "5"

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_LEFT_OVER)
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"

    for recording in RECORDINGS:
        assert not await hass.async_add_executor_job((previous_dir / recording).exists)
        assert await hass.async_add_executor_job((current_dir / recording).exists)


@pytest.mark.usefixtures("init_supporting_components")
async def test_symlinks_not_followed(
    hass: HomeAssistant,
    tmp_path_factory: pytest.TempPathFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test recordings outside the directory are not counted or deleted."""
    recording_dir = tmp_path_factory.mktemp("recordings")
    external_dir = tmp_path_factory.mktemp("external")
    await hass.async_add_executor_job(
        _write_symlinked_recordings, recording_dir, external_dir
    )
    await hass.async_add_executor_job(_write_recordings, recording_dir, 8)
    await _async_setup(hass, recording_dir)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED)
    assert issue is not None
    assert issue.translation_placeholders["count"] == "5"

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_STILL_ENABLED)
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"

    for recording in RECORDINGS:
        assert await hass.async_add_executor_job((external_dir / recording).exists)
        assert not await hass.async_add_executor_job((recording_dir / recording).exists)


@pytest.mark.usefixtures("init_supporting_components")
async def test_active_run_kept(
    hass: HomeAssistant,
    tmp_path: Path,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the recordings of a run that is still recording are kept."""
    await hass.async_add_executor_job(_write_recordings, tmp_path, 8)
    active = tmp_path / "Home Assistant" / "9" / WAKE.name
    await hass.async_add_executor_job(active.parent.mkdir)
    await hass.async_add_executor_job(active.write_bytes, b"\0")
    await _async_setup(hass, tmp_path)

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED)
    assert issue is not None
    assert issue.translation_placeholders["count"] == "5"

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_STILL_ENABLED)
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"

    assert await hass.async_add_executor_job(active.exists)


@pytest.mark.usefixtures("init_supporting_components")
async def test_unreadable_recordings_skipped(
    hass: HomeAssistant, tmp_path: Path, issue_registry: ir.IssueRegistry
) -> None:
    """Test recordings that can't be read are skipped instead of failing the check."""
    await hass.async_add_executor_job(_write_recordings, tmp_path, 8)
    with patch.object(Path, "lstat", side_effect=PermissionError):
        await _async_setup(hass, tmp_path)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is None


@pytest.mark.usefixtures("init_supporting_components")
async def test_no_debug_recordings(
    hass: HomeAssistant, tmp_path: Path, issue_registry: ir.IssueRegistry
) -> None:
    """Test no issue is created for WAV files that aren't debug recordings."""
    path = tmp_path / "01_doorbell.wav"
    await hass.async_add_executor_job(path.write_bytes, b"")
    modified = time.time() - 30 * 86400
    await hass.async_add_executor_job(os.utime, path, (modified, modified))
    await _async_setup(hass, tmp_path)

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED) is None
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_LEFT_OVER) is None


@pytest.mark.usefixtures("init_supporting_components")
async def test_never_configured(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test nothing is stored when debug recording was never configured."""
    await _async_setup(hass, None)

    assert STORAGE_KEY not in hass_storage


@pytest.mark.usefixtures("init_supporting_components")
async def test_pipeline_recordings_deleted(
    hass: HomeAssistant,
    tmp_path: Path,
    freezer: FrozenDateTimeFactory,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the recordings of a pipeline run, with satellite wake word audio, are deleted."""
    started = dt_util.utcnow()
    await _async_setup(hass, tmp_path)
    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=lambda event: None,
        stt_metadata=stt.SpeechMetadata(
            language="",
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        stt_stream=_audio_stream(make_10ms_chunk(b"wake"), make_10ms_chunk(b"command")),
        wake_word_phrase="okay nabu",
        wake_word_audio_ms=MS_PER_CHUNK,
        audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        start_stage=assist_pipeline.PipelineStage.STT,
        end_stage=assist_pipeline.PipelineStage.STT,
    )
    await hass.async_block_till_done()
    recordings = await hass.async_add_executor_job(
        lambda: sorted(path.name for path in tmp_path.rglob("*.wav"))
    )
    assert recordings == ["00_wake-okay_nabu.wav", "01_stt-stt.mock_stt.wav"]

    freezer.tick(timedelta(days=8))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_STILL_ENABLED)
    assert issue is not None
    assert issue.translation_placeholders["count"] == "2"

    # Back to just after the run, so the access token for the fix flow is valid
    freezer.move_to(started + timedelta(minutes=2))
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, ISSUE_STILL_ENABLED)
    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"
    assert await hass.async_add_executor_job(_list_files, tmp_path) == []
