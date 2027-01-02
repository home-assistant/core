"""Tests for the Backup integration."""

import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Coroutine,
    Generator,
)
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import inspect
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
import sqlite3
import sys
import tarfile
from typing import Any
from unittest.mock import (
    ANY,
    DEFAULT,
    AsyncMock,
    MagicMock,
    Mock,
    call,
    mock_open,
    patch,
)

from aiohttp import FormData
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from securetar import SecureTarFile

from homeassistant.components.backup import (
    DOMAIN,
    AgentBackup,
    BackupReaderWriterError,
    Folder,
    LocalBackupAgent,
    async_get_manager,
    store,
)
from homeassistant.components.backup.agent import BackupAgentError
from homeassistant.components.backup.const import BUF_SIZE, DATA_MANAGER
from homeassistant.components.backup.manager import (
    AddonErrorData,
    AddonInfo,
    BackupManagerError,
    BackupManagerExceptionGroup,
    BackupManagerState,
    BlockedEvent,
    CreateBackupEvent,
    CreateBackupStage,
    CreateBackupState,
    ExternalBackup,
    ManagerStateEvent,
    NewBackup,
    ReceiveBackupStage,
    ReceiveBackupState,
    RestoreBackupState,
    UploadBackupEvent,
    WrittenBackup,
)
from homeassistant.components.backup.services import BackupService
from homeassistant.components.backup.util import async_write_archive
from homeassistant.components.http.server import MAX_CLIENT_SIZE
from homeassistant.const import EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .common import (
    LOCAL_AGENT_ID,
    TEST_BACKUP_ABC123,
    TEST_BACKUP_DEF456,
    TEST_BACKUP_PATH_ABC123,
    TEST_BACKUP_PATH_DEF456,
    mock_backup_agent,
    setup_backup_integration,
    setup_backup_platform,
)

_EXPECTED_FILES = [
    "test.txt",
    ".storage",
    ".storage/hacs.hacs",
    "another_subdir",
    "another_subdir/backups",
    "another_subdir/backups/backup.tar",
    "another_subdir/backups/ha_backup_1.partial",
    "another_subdir/backups/not_backup",
    "another_subdir/tts",
    "another_subdir/tts/voice.mp3",
    "backups",
    "backups/not_backup",
    "db",
    "tmp_backups",
    "tmp_backups/not_backup",
    "tts",
]
_EXPECTED_FILES_WITH_DATABASE = {
    True: [
        *_EXPECTED_FILES,
        "home-assistant_v2.db",
        "home-assistant_v2.db-wal",
        "db/home-assistant_v2.db",
        "db/home-assistant_v2.db-wal",
    ],
    False: _EXPECTED_FILES,
}


# Fails if another process holds a lock on the file.
_LOCK_FILE_SCRIPT = """
import fcntl, sys
with open(sys.argv[1], "r+b") as file:
    fcntl.lockf(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
"""


@pytest.fixture(autouse=True)
def mock_delay_save() -> Generator[None]:
    """Mock the delay save constant."""
    with patch("homeassistant.components.backup.store.STORE_DELAY_SAVE", 0):
        yield


@pytest.fixture(name="generate_backup_id")
def generate_backup_id_fixture() -> Generator[MagicMock]:
    """Mock generate backup id."""
    with patch("homeassistant.components.backup.manager._generate_backup_id") as mock:
        mock.return_value = "abc123"
        yield mock


def mock_read_backup(backup_path: Path) -> AgentBackup:
    """Mock read backup."""
    mock_backups = {
        "abc123": TEST_BACKUP_ABC123,
        "custom_def456": TEST_BACKUP_DEF456,
    }
    return mock_backups[backup_path.stem]


@pytest.mark.usefixtures("mock_ha_version")
async def test_create_backup_service(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test create backup service."""
    await setup_backup_integration(hass)

    new_backup = NewBackup(backup_job_id="time-123")
    backup_task = AsyncMock(
        return_value=WrittenBackup(
            addon_errors={},
            backup=TEST_BACKUP_ABC123,
            folder_errors={},
            open_stream=AsyncMock(),
            release_stream=AsyncMock(),
        ),
    )()  # call it so that it can be awaited

    with patch(
        "homeassistant.components.backup.manager.CoreBackupReaderWriter.async_create_backup",
        return_value=(new_backup, backup_task),
    ) as create_backup:
        await hass.services.async_call(
            DOMAIN,
            BackupService.CREATE,
            blocking=True,
        )

    assert create_backup.called
    assert create_backup.call_args == call(
        agent_ids=["backup.local"],
        backup_name="Custom backup 2025.1.0",
        extra_metadata={
            "instance_id": "our_uuid",
            "with_automatic_settings": False,
        },
        include_addons=None,
        include_all_addons=False,
        include_database=True,
        include_folders=None,
        include_homeassistant=True,
        on_progress=ANY,
        password=None,
    )


@pytest.mark.usefixtures("mock_ha_version")
@pytest.mark.parametrize(
    ("manager_kwargs", "expected_writer_kwargs"),
    [
        (
            {
                "agent_ids": ["backup.local"],
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "name": None,
                "password": None,
            },
            {
                "agent_ids": ["backup.local"],
                "backup_name": "Custom backup 2025.1.0",
                "extra_metadata": {
                    "instance_id": ANY,
                    "with_automatic_settings": False,
                },
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "on_progress": ANY,
                "password": None,
            },
        ),
        (
            {
                "agent_ids": ["backup.local"],
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "name": None,
                "password": None,
                "with_automatic_settings": True,
            },
            {
                "agent_ids": ["backup.local"],
                "backup_name": "Automatic backup 2025.1.0",
                "extra_metadata": {
                    "instance_id": ANY,
                    "with_automatic_settings": True,
                },
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "on_progress": ANY,
                "password": None,
            },
        ),
        (
            {
                "agent_ids": ["backup.local"],
                "extra_metadata": {"custom": "data"},
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "name": None,
                "password": None,
            },
            {
                "agent_ids": ["backup.local"],
                "backup_name": "Custom backup 2025.1.0",
                "extra_metadata": {
                    "custom": "data",
                    "instance_id": ANY,
                    "with_automatic_settings": False,
                },
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "on_progress": ANY,
                "password": None,
            },
        ),
        (
            {
                "agent_ids": ["backup.local"],
                "extra_metadata": {"custom": "data"},
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "name": "user defined name",
                "password": None,
            },
            {
                "agent_ids": ["backup.local"],
                "backup_name": "user defined name",
                "extra_metadata": {
                    "custom": "data",
                    "instance_id": ANY,
                    "with_automatic_settings": False,
                },
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "on_progress": ANY,
                "password": None,
            },
        ),
        (
            {
                "agent_ids": ["backup.local"],
                "extra_metadata": {"custom": "data"},
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "name": "  ",  # Name which is just whitespace
                "password": None,
            },
            {
                "agent_ids": ["backup.local"],
                "backup_name": "Custom backup 2025.1.0",
                "extra_metadata": {
                    "custom": "data",
                    "instance_id": ANY,
                    "with_automatic_settings": False,
                },
                "include_addons": None,
                "include_all_addons": False,
                "include_database": True,
                "include_folders": None,
                "include_homeassistant": True,
                "on_progress": ANY,
                "password": None,
            },
        ),
    ],
)
async def test_async_create_backup(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    manager_kwargs: dict[str, Any],
    expected_writer_kwargs: dict[str, Any],
) -> None:
    """Test create backup."""
    await setup_backup_integration(hass)
    manager = hass.data[DATA_MANAGER]

    new_backup = NewBackup(backup_job_id="time-123")
    backup_task = AsyncMock(
        return_value=WrittenBackup(
            addon_errors={},
            backup=TEST_BACKUP_ABC123,
            folder_errors={},
            open_stream=AsyncMock(),
            release_stream=AsyncMock(),
        ),
    )()  # call it so that it can be awaited

    with patch(
        "homeassistant.components.backup.manager.CoreBackupReaderWriter.async_create_backup",
        return_value=(new_backup, backup_task),
    ) as create_backup:
        await manager.async_create_backup(**manager_kwargs)

    assert create_backup.called
    assert create_backup.call_args == call(**expected_writer_kwargs)


@pytest.mark.usefixtures("mock_ha_version")
@pytest.mark.parametrize(
    (
        "include_homeassistant",
        "with_automatic_settings",
        "expected_time",
        "expected_size",
    ),
    [
        pytest.param(
            True,
            False,
            "2025-01-30T05:42:12-08:00",
            1024,
            id="manual_with_homeassistant",
        ),
        pytest.param(False, False, None, None, id="manual_without_homeassistant"),
        pytest.param(True, True, None, None, id="automatic"),
    ],
)
async def test_create_backup_last_manual_backup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    include_homeassistant: bool,
    with_automatic_settings: bool,
    expected_time: str | None,
    expected_size: int | None,
) -> None:
    """Test a manual backup that holds Home Assistant is stored as the last one."""
    await setup_backup_integration(hass)
    manager = hass.data[DATA_MANAGER]
    freezer.move_to("2025-01-30 13:42:12+00:00")

    backup_task = AsyncMock(
        return_value=WrittenBackup(
            addon_errors={},
            backup=replace(
                TEST_BACKUP_ABC123,
                homeassistant_included=include_homeassistant,
                size=1024,
            ),
            folder_errors={},
            open_stream=AsyncMock(),
            release_stream=AsyncMock(),
        ),
    )()  # call it so that it can be awaited

    with patch(
        "homeassistant.components.backup.manager.CoreBackupReaderWriter.async_create_backup",
        return_value=(NewBackup(backup_job_id="time-123"), backup_task),
    ):
        await manager.async_create_backup(
            agent_ids=[LOCAL_AGENT_ID],
            include_addons=None,
            include_all_addons=False,
            include_database=True,
            include_folders=None,
            include_homeassistant=include_homeassistant,
            name=None,
            password=None,
            with_automatic_settings=with_automatic_settings,
        )

    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    config = hass_storage[DOMAIN]["data"]["config"]
    assert config["last_attempted_manual_backup"] == expected_time
    assert config["last_completed_manual_backup"] == expected_time
    assert config["last_completed_manual_backup_size"] == expected_size


@pytest.mark.parametrize(
    ("include_homeassistant", "expected_time", "expected_size"),
    [
        pytest.param(
            True,
            datetime(2025, 1, 30, 13, 42, 12, tzinfo=UTC),
            1024,
            id="with_homeassistant",
        ),
        pytest.param(False, None, None, id="without_homeassistant"),
    ],
)
async def test_track_external_backup(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    include_homeassistant: bool,
    expected_time: datetime | None,
    expected_size: int | None,
) -> None:
    """Test a backup that another integration creates is stored without events."""
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)
    ws_client = await hass_ws_client(hass)
    freezer.move_to("2025-01-30 13:42:12+00:00")

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})
    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}
    result = await ws_client.receive_json()
    assert result["success"] is True

    external_backup = ExternalBackup(backup_id="abc123", size=1024)
    result = await manager.async_track_external_backup(
        AsyncMock(return_value=external_backup),
        include_homeassistant=include_homeassistant,
    )
    assert result == external_backup
    # The pong is the next message, so the backup sent no events
    await ws_client.send_json_auto_id({"type": "ping"})
    result = await ws_client.receive_json()
    assert result["type"] == "pong"

    config = manager.config.data
    assert config.last_attempted_manual_backup == expected_time
    assert config.last_completed_manual_backup == expected_time
    assert config.last_completed_manual_backup_size == expected_size


async def test_track_external_backup_failure(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed backup that another integration creates is stored."""
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)
    ws_client = await hass_ws_client(hass)
    freezer.move_to("2025-01-30 13:42:12+00:00")

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})
    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}
    result = await ws_client.receive_json()
    assert result["success"] is True

    with pytest.raises(HomeAssistantError, match="Boom"):
        await manager.async_track_external_backup(
            AsyncMock(side_effect=HomeAssistantError("Boom")),
            include_homeassistant=True,
        )
    await ws_client.send_json_auto_id({"type": "ping"})
    result = await ws_client.receive_json()
    assert result["type"] == "pong"

    config = manager.config.data
    assert config.last_attempted_manual_backup == datetime(
        2025, 1, 30, 13, 42, 12, tzinfo=UTC
    )
    assert config.last_completed_manual_backup is None
    assert config.last_completed_manual_backup_size is None


@pytest.mark.parametrize(
    "busy_event",
    [
        pytest.param(
            CreateBackupEvent(
                reason=None, stage=None, state=CreateBackupState.IN_PROGRESS
            ),
            id="create_backup",
        ),
        pytest.param(BlockedEvent(), id="blocked"),
    ],
)
async def test_track_external_backup_when_busy(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    busy_event: ManagerStateEvent,
) -> None:
    """Test a backup that another integration creates while the manager is busy."""
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)
    ws_client = await hass_ws_client(hass)
    manager.async_on_backup_event(busy_event)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})
    await ws_client.receive_json()
    result = await ws_client.receive_json()
    assert result["success"] is True

    create_backup = AsyncMock(
        return_value=ExternalBackup(backup_id="abc123", size=1024)
    )
    await manager.async_track_external_backup(create_backup, include_homeassistant=True)

    create_backup.assert_awaited_once()
    # The pong is the next message, so the backup sent no events
    await ws_client.send_json_auto_id({"type": "ping"})
    result = await ws_client.receive_json()
    assert result["type"] == "pong"

    config = manager.config.data
    assert config.last_attempted_manual_backup is None
    assert config.last_completed_manual_backup is None
    assert config.last_completed_manual_backup_size is None


async def test_track_external_backup_caller_cancelled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an external backup is still stored when its caller is cancelled."""
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)
    freezer.move_to("2025-01-30 13:42:12+00:00")
    backup_done = asyncio.Event()

    async def create_backup() -> ExternalBackup:
        await backup_done.wait()
        return ExternalBackup(backup_id="abc123", size=1024)

    caller = hass.async_create_background_task(
        manager.async_track_external_backup(create_backup, include_homeassistant=True),
        "caller",
    )
    await hass.async_block_till_done(wait_background_tasks=False)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    backup_done.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    config = manager.config.data
    assert config.last_completed_manual_backup == datetime(
        2025, 1, 30, 13, 42, 12, tzinfo=UTC
    )
    assert config.last_completed_manual_backup_size == 1024


async def test_track_external_backup_caller_cancelled_failure(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an external backup that fails after its caller is cancelled."""
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)
    backup_done = asyncio.Event()

    async def create_backup() -> ExternalBackup:
        await backup_done.wait()
        raise HomeAssistantError("Boom")

    caller = hass.async_create_background_task(
        manager.async_track_external_backup(create_backup, include_homeassistant=True),
        "caller",
    )
    await hass.async_block_till_done(wait_background_tasks=False)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller

    backup_done.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert manager.config.data.last_completed_manual_backup is None
    assert "Boom" not in caplog.text


async def test_create_backup_when_busy(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test generate backup with busy manager."""
    await setup_backup_integration(hass)
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id(
        {"type": "backup/generate", "agent_ids": [LOCAL_AGENT_ID]}
    )
    result = await ws_client.receive_json()

    assert result["success"] is True

    await ws_client.send_json_auto_id(
        {"type": "backup/generate", "agent_ids": [LOCAL_AGENT_ID]}
    )
    result = await ws_client.receive_json()

    assert result["success"] is False
    assert result["error"]["code"] == "home_assistant_error"
    assert result["error"]["message"] == "Backup manager busy: create_backup"


@pytest.mark.parametrize(
    ("parameters", "expected_error"),
    [
        (
            {"agent_ids": []},
            "At least one available backup agent must be selected, got []",
        ),
        (
            {"agent_ids": ["non_existing"]},
            "At least one available backup agent must be"
            " selected, got ['non_existing']",
        ),
        (
            {"include_addons": ["ssl"], "include_all_addons": True},
            "Cannot include all addons and specify specific addons",
        ),
        (
            {"include_homeassistant": False},
            "Home Assistant must be included in backup",
        ),
    ],
)
async def test_create_backup_wrong_parameters(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    parameters: dict[str, Any],
    expected_error: str,
) -> None:
    """Test create backup with wrong parameters."""
    await setup_backup_integration(hass)

    ws_client = await hass_ws_client(hass)

    default_parameters = {
        "agent_ids": [LOCAL_AGENT_ID],
        "include_addons": [],
        "include_all_addons": False,
        "include_database": True,
        "include_folders": [],
        "include_homeassistant": True,
    }

    await ws_client.send_json_auto_id(
        {"type": "backup/generate"} | default_parameters | parameters
    )
    result = await ws_client.receive_json()

    assert result["success"] is False
    assert result["error"]["code"] == "home_assistant_error"
    assert result["error"]["message"] == expected_error


@pytest.mark.usefixtures("mock_ha_version")
@pytest.mark.parametrize(
    (
        "agent_ids",
        "backup_directory",
        "name",
        "expected_name",
        "expected_filename",
        "expected_agent_ids",
        "expected_failed_agent_ids",
        "temp_file_unlink_call_count",
    ),
    [
        (
            [LOCAL_AGENT_ID],
            "backups",
            None,
            "Custom backup 2025.1.0",
            "Custom_backup_2025.1.0_2025-01-30_05.42_12345678.tar",
            [LOCAL_AGENT_ID],
            [],
            0,
        ),
        (
            ["test.remote"],
            "tmp_backups",
            None,
            "Custom backup 2025.1.0",
            "abc123.tar",  # We don't use friendly name for temporary backups
            ["test.remote"],
            [],
            1,
        ),
        (
            [LOCAL_AGENT_ID, "test.remote"],
            "backups",
            None,
            "Custom backup 2025.1.0",
            "Custom_backup_2025.1.0_2025-01-30_05.42_12345678.tar",
            [LOCAL_AGENT_ID, "test.remote"],
            [],
            0,
        ),
        (
            [LOCAL_AGENT_ID],
            "backups",
            "custom_name",
            "custom_name",
            "custom_name_2025-01-30_05.42_12345678.tar",
            [LOCAL_AGENT_ID],
            [],
            0,
        ),
        (
            ["test.remote"],
            "tmp_backups",
            "custom_name",
            "custom_name",
            "abc123.tar",  # We don't use friendly name for temporary backups
            ["test.remote"],
            [],
            1,
        ),
        (
            [LOCAL_AGENT_ID, "test.remote"],
            "backups",
            "custom_name",
            "custom_name",
            "custom_name_2025-01-30_05.42_12345678.tar",
            [LOCAL_AGENT_ID, "test.remote"],
            [],
            0,
        ),
        (
            # Test we create a backup when at least one agent is available
            [LOCAL_AGENT_ID, "test.unavailable"],
            "backups",
            "custom_name",
            "custom_name",
            "custom_name_2025-01-30_05.42_12345678.tar",
            [LOCAL_AGENT_ID],
            ["test.unavailable"],
            0,
        ),
    ],
)
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"include_database": True},
        {"include_database": False},
        {"password": "pass123"},
    ],
)
async def test_initiate_backup(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
    mocked_json_bytes: Mock,
    generate_backup_id: MagicMock,
    params: dict[str, Any],
    agent_ids: list[str],
    backup_directory: str,
    name: str | None,
    expected_name: str,
    expected_filename: str,
    expected_agent_ids: list[str],
    expected_failed_agent_ids: list[str],
    temp_file_unlink_call_count: int,
) -> None:
    """Test generate backup."""
    # These are never part of a backup, and stay here because unlink is patched.
    tmp_backups = Path(hass.config.path("tmp_backups"))
    (tmp_backups / "ha_backup_1.partial").touch()
    (tmp_backups / "ha_backup_1.partial.marker").touch()
    await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)
    freezer.move_to("2025-01-30 13:42:12.345678")

    include_database = params.get("include_database", True)
    password = params.get("password")

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with (
        patch("pathlib.Path.open", mock_open(read_data=b"test")),
        patch("pathlib.Path.unlink", autospec=True) as unlink_mock,
    ):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids, "name": name} | params
        )
        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.CREATE_BACKUP,
            "reason": None,
            "stage": None,
            "state": CreateBackupState.IN_PROGRESS,
        }
        result = await ws_client.receive_json()
        assert result["success"] is True

        backup_id = result["result"]["backup_job_id"]
        assert backup_id == generate_backup_id.return_value

        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.HOME_ASSISTANT,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.UPLOAD_TO_AGENTS,
        "state": CreateBackupState.IN_PROGRESS,
    }

    # Consume any upload progress events before the final state event
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.CLEANING_UP,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": None,
        "state": CreateBackupState.COMPLETED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    unlinked = [call.args[0].suffix for call in unlink_mock.mock_calls]
    assert unlinked.count(".tar") == temp_file_unlink_call_count

    assert mocked_json_bytes.call_count == 1
    backup_json_dict = mocked_json_bytes.call_args[0][0]
    assert isinstance(backup_json_dict, dict)
    assert backup_json_dict == {
        "compressed": True,
        "date": ANY,
        "extra": {
            "instance_id": "our_uuid",
            "with_automatic_settings": False,
        },
        "homeassistant": {
            "exclude_database": not include_database,
            "version": "2025.1.0",
        },
        "name": expected_name,
        "protected": bool(password),
        "slug": backup_id,
        "type": "partial",
        "version": 2,
    }

    await ws_client.send_json_auto_id(
        {"type": "backup/details", "backup_id": backup_id}
    )
    result = await ws_client.receive_json()

    backup_data = result["result"]["backup"]

    assert backup_data == {
        "addons": [],
        "agents": {
            agent_id: {"protected": bool(password), "size": ANY}
            for agent_id in expected_agent_ids
        },
        "backup_id": backup_id,
        "database_included": include_database,
        "date": ANY,
        "extra_metadata": {"instance_id": "our_uuid", "with_automatic_settings": False},
        "failed_addons": [],
        "failed_agent_ids": expected_failed_agent_ids,
        "failed_folders": [],
        "folders": [],
        "homeassistant_included": True,
        "homeassistant_version": "2025.1.0",
        "name": expected_name,
        "with_automatic_settings": False,
    }

    expected_files = {
        f"data/{file}" for file in _EXPECTED_FILES_WITH_DATABASE[include_database]
    }
    expected_files.add("data")

    with tarfile.TarFile(
        hass.config.path(f"{backup_directory}/{expected_filename}"), mode="r"
    ) as outer_tar:
        core_tar_io = outer_tar.extractfile("homeassistant.tar.gz")
        assert core_tar_io is not None
        with SecureTarFile(
            fileobj=core_tar_io,
            gzip=True,
            password=password,
        ) as core_tar:
            assert set(core_tar.getnames()) == expected_files


@pytest.mark.usefixtures("mock_ha_version")
@pytest.mark.parametrize("exception", [BackupAgentError("Boom!"), Exception("Boom!")])
async def test_initiate_backup_with_agent_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
    hass_storage: dict[str, Any],
    exception: Exception,
) -> None:
    """Test agent upload error during backup generation."""
    agent_ids = [LOCAL_AGENT_ID, "test.remote"]
    backup_1 = replace(TEST_BACKUP_ABC123, backup_id="backup1")  # matching instance id
    backup_2 = replace(TEST_BACKUP_DEF456, backup_id="backup2")  # other instance id
    backup_3 = replace(TEST_BACKUP_ABC123, backup_id="backup3")  # matching instance id
    backups_info: list[dict[str, Any]] = [
        {
            "addons": [
                {
                    "name": "Test",
                    "slug": "test",
                    "version": "1.0.0",
                },
            ],
            "agents": {"test.remote": {"protected": False, "size": 0}},
            "backup_id": "backup1",
            "database_included": True,
            "date": "1970-01-01T00:00:00.000Z",
            "extra_metadata": {
                "instance_id": "our_uuid",
                "with_automatic_settings": True,
            },
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [
                "media",
                "share",
            ],
            "homeassistant_included": True,
            "homeassistant_version": "2024.12.0",
            "name": "Test",
            "with_automatic_settings": True,
        },
        {
            "addons": [],
            "agents": {"test.remote": {"protected": False, "size": 1}},
            "backup_id": "backup2",
            "database_included": False,
            "date": "1980-01-01T00:00:00.000Z",
            "extra_metadata": {
                "instance_id": "unknown_uuid",
                "with_automatic_settings": True,
            },
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [
                "media",
                "share",
            ],
            "homeassistant_included": True,
            "homeassistant_version": "2024.12.0",
            "name": "Test 2",
            "with_automatic_settings": None,
        },
        {
            "addons": [
                {
                    "name": "Test",
                    "slug": "test",
                    "version": "1.0.0",
                },
            ],
            "agents": {"test.remote": {"protected": False, "size": 0}},
            "backup_id": "backup3",
            "database_included": True,
            "date": "1970-01-01T00:00:00.000Z",
            "extra_metadata": {
                "instance_id": "our_uuid",
                "with_automatic_settings": True,
            },
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [
                "media",
                "share",
            ],
            "homeassistant_included": True,
            "homeassistant_version": "2024.12.0",
            "name": "Test",
            "with_automatic_settings": True,
        },
    ]

    mock_agents = await setup_backup_integration(
        hass,
        remote_agents=["test.remote"],
        backups={"test.remote": [backup_1, backup_2, backup_3]},
    )

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": backups_info,
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id(
        {
            "type": "backup/config/update",
            "create_backup": {"agent_ids": agent_ids},
            "retention": {"copies": 1, "days": None},
        }
    )
    result = await ws_client.receive_json()
    assert result["success"]

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    mock_agents["test.remote"].async_upload_backup.side_effect = exception
    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids}
        )
        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.CREATE_BACKUP,
            "stage": None,
            "reason": None,
            "state": CreateBackupState.IN_PROGRESS,
        }
        result = await ws_client.receive_json()
        assert result["success"] is True

        backup_id = result["result"]["backup_job_id"]
        assert backup_id == generate_backup_id.return_value

        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.HOME_ASSISTANT,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.UPLOAD_TO_AGENTS,
        "state": CreateBackupState.IN_PROGRESS,
    }

    # Consume any upload progress events before the final state event
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.CLEANING_UP,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": "upload_failed",
        "stage": None,
        "state": CreateBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    new_expected_backup_data = {
        "addons": [],
        "agents": {"backup.local": {"protected": False, "size": 10240}},
        "backup_id": "abc123",
        "database_included": True,
        "date": ANY,
        "extra_metadata": {"instance_id": "our_uuid", "with_automatic_settings": False},
        "failed_addons": [],
        "failed_agent_ids": ["test.remote"],
        "failed_folders": [],
        "folders": [],
        "homeassistant_included": True,
        "homeassistant_version": "2025.1.0",
        "name": "Custom backup 2025.1.0",
        "with_automatic_settings": False,
    }

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()
    backups_response = result["result"].pop("backups")

    assert len(backups_response) == 4
    assert new_expected_backup_data in backups_response
    assert result["result"] == {
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": {
            "manager_state": "create_backup",
            "reason": "upload_failed",
            "stage": None,
            "state": "failed",
        },
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await hass.async_block_till_done()
    assert hass_storage[DOMAIN]["data"]["backups"] == [
        {
            "backup_id": "abc123",
            "failed_addons": [],
            "failed_agent_ids": ["test.remote"],
            "failed_folders": [],
        }
    ]

    # one of the two matching backups with the remote agent should have been deleted
    assert mock_agents["test.remote"].async_delete_backup.call_count == 1


@pytest.mark.parametrize(
    ("create_backup_command", "issues_after_create_backup"),
    [
        (
            {"type": "backup/generate", "agent_ids": [LOCAL_AGENT_ID]},
            {(DOMAIN, "automatic_backup_failed")},
        ),
        (
            {"type": "backup/generate_with_automatic_settings"},
            set(),
        ),
    ],
)
async def test_create_backup_success_clears_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    hass_ws_client: WebSocketGenerator,
    create_backup_command: dict[str, Any],
    issues_after_create_backup: set[tuple[str, str]],
) -> None:
    """Test backup issue is cleared after backup is created."""
    await setup_backup_integration(hass)

    # Create a backup issue
    ir.async_create_issue(
        hass,
        DOMAIN,
        "automatic_backup_failed",
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="automatic_backup_failed_create",
    )

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id(
        {
            "type": "backup/config/update",
            "create_backup": {"agent_ids": [LOCAL_AGENT_ID]},
        }
    )
    result = await ws_client.receive_json()
    assert result["success"] is True

    await ws_client.send_json_auto_id(create_backup_command)
    result = await ws_client.receive_json()
    assert result["success"] is True

    await hass.async_block_till_done()

    assert set(issue_registry.issues) == issues_after_create_backup


async def delayed_boom(*args, **kwargs) -> tuple[NewBackup, Any]:
    """Raise an exception after a delay."""

    async def delayed_boom() -> None:
        await asyncio.sleep(0)
        raise Exception("Boom!")  # noqa: TRY002

    return (NewBackup(backup_job_id="abc123"), delayed_boom())


@pytest.mark.parametrize(
    (
        "automatic_agents",
        "create_backup_command",
        "create_backup_addon_errors",
        "create_backup_folder_errors",
        "create_backup_side_effect",
        "upload_side_effect",
        "create_backup_result",
        "issues_after_create_backup",
    ),
    [
        # No error
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {},
            {},
            None,
            None,
            True,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {},
            {},
            None,
            None,
            True,
            {},
        ),
        # One agent unavailable
        (
            ["test.remote", "test.unknown"],
            {"type": "backup/generate", "agent_ids": ["test.remote", "test.unknown"]},
            {},
            {},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_agents_unavailable_test.unknown"): {
                    "translation_key": "automatic_backup_agents_unavailable",
                    "translation_placeholders": {
                        "agent_id": "test.unknown",
                        "backup_settings": "/config/backup/settings",
                    },
                },
            },
        ),
        (
            ["test.remote", "test.unknown"],
            {"type": "backup/generate_with_automatic_settings"},
            {},
            {},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_upload_agents",
                    "translation_placeholders": {"failed_agents": "test.unknown"},
                },
                (DOMAIN, "automatic_backup_agents_unavailable_test.unknown"): {
                    "translation_key": "automatic_backup_agents_unavailable",
                    "translation_placeholders": {
                        "agent_id": "test.unknown",
                        "backup_settings": "/config/backup/settings",
                    },
                },
            },
        ),
        # Error raised in async_initiate_backup
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {},
            {},
            Exception("Boom!"),
            None,
            False,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {},
            {},
            Exception("Boom!"),
            None,
            False,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_create",
                    "translation_placeholders": None,
                }
            },
        ),
        # Error raised when awaiting the backup task
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {},
            {},
            delayed_boom,
            None,
            True,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {},
            {},
            delayed_boom,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_create",
                    "translation_placeholders": None,
                }
            },
        ),
        # Error raised in async_upload_backup
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {},
            {},
            None,
            Exception("Boom!"),
            True,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {},
            {},
            None,
            Exception("Boom!"),
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_upload_agents",
                    "translation_placeholders": {"failed_agents": "remote"},
                }
            },
        ),
        # Add-ons can't be backed up
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {
                "test_addon": AddonErrorData(
                    addon=AddonInfo(name="Test Add-on", slug="test", version="0.0"),
                    errors=[("test_error", "Boom!")],
                )
            },
            {},
            None,
            None,
            True,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {
                "test_addon": AddonErrorData(
                    addon=AddonInfo(name="Test Add-on", slug="test", version="0.0"),
                    errors=[("test_error", "Boom!")],
                )
            },
            {},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_addons",
                    "translation_placeholders": {"failed_addons": "Test Add-on"},
                }
            },
        ),
        # Folders can't be backed up
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {},
            {Folder.MEDIA: [("test_error", "Boom!")]},
            None,
            None,
            True,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {},
            {Folder.MEDIA: [("test_error", "Boom!")]},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_folders",
                    "translation_placeholders": {"failed_folders": "media"},
                }
            },
        ),
        # Add-ons and folders can't be backed up
        (
            ["test.remote"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {
                "test_addon": AddonErrorData(
                    addon=AddonInfo(name="Test Add-on", slug="test", version="0.0"),
                    errors=[("test_error", "Boom!")],
                )
            },
            {Folder.MEDIA: [("test_error", "Boom!")]},
            None,
            None,
            True,
            {},
        ),
        (
            ["test.remote"],
            {"type": "backup/generate_with_automatic_settings"},
            {
                "test_addon": AddonErrorData(
                    addon=AddonInfo(name="Test Add-on", slug="test", version="0.0"),
                    errors=[("test_error", "Boom!")],
                )
            },
            {Folder.MEDIA: [("test_error", "Boom!")]},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_agents_addons_folders",
                    "translation_placeholders": {
                        "failed_addons": "Test Add-on",
                        "failed_agents": "-",
                        "failed_folders": "media",
                    },
                },
            },
        ),
        # Add-ons and folders can't be backed up, one agent unavailable
        (
            ["test.remote", "test.unknown"],
            {"type": "backup/generate", "agent_ids": ["test.remote"]},
            {
                "test_addon": AddonErrorData(
                    addon=AddonInfo(name="Test Add-on", slug="test", version="0.0"),
                    errors=[("test_error", "Boom!")],
                )
            },
            {Folder.MEDIA: [("test_error", "Boom!")]},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_agents_unavailable_test.unknown"): {
                    "translation_key": "automatic_backup_agents_unavailable",
                    "translation_placeholders": {
                        "agent_id": "test.unknown",
                        "backup_settings": "/config/backup/settings",
                    },
                },
            },
        ),
        (
            ["test.remote", "test.unknown"],
            {"type": "backup/generate_with_automatic_settings"},
            {
                "test_addon": AddonErrorData(
                    addon=AddonInfo(name="Test Add-on", slug="test", version="0.0"),
                    errors=[("test_error", "Boom!")],
                )
            },
            {Folder.MEDIA: [("test_error", "Boom!")]},
            None,
            None,
            True,
            {
                (DOMAIN, "automatic_backup_failed"): {
                    "translation_key": "automatic_backup_failed_agents_addons_folders",
                    "translation_placeholders": {
                        "failed_addons": "Test Add-on",
                        "failed_agents": "test.unknown",
                        "failed_folders": "media",
                    },
                },
                (DOMAIN, "automatic_backup_agents_unavailable_test.unknown"): {
                    "translation_key": "automatic_backup_agents_unavailable",
                    "translation_placeholders": {
                        "agent_id": "test.unknown",
                        "backup_settings": "/config/backup/settings",
                    },
                },
            },
        ),
    ],
)
async def test_create_backup_failure_raises_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    hass_ws_client: WebSocketGenerator,
    create_backup: AsyncMock,
    automatic_agents: list[str],
    create_backup_command: dict[str, Any],
    create_backup_addon_errors: dict[str, str],
    create_backup_folder_errors: dict[Folder, str],
    create_backup_side_effect: Exception | None,
    upload_side_effect: Exception | None,
    create_backup_result: bool,
    issues_after_create_backup: dict[tuple[str, str], dict[str, Any]],
) -> None:
    """Test issue is created when create backup has error."""
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)

    create_backup.return_value[1].result().addon_errors = create_backup_addon_errors
    create_backup.return_value[1].result().folder_errors = create_backup_folder_errors
    create_backup.side_effect = create_backup_side_effect

    await ws_client.send_json_auto_id(
        {
            "type": "backup/config/update",
            "create_backup": {"agent_ids": automatic_agents},
        }
    )
    result = await ws_client.receive_json()
    assert result["success"] is True

    mock_agents["test.remote"].async_upload_backup.side_effect = upload_side_effect
    await ws_client.send_json_auto_id(create_backup_command)
    result = await ws_client.receive_json()
    assert result["success"] == create_backup_result
    await hass.async_block_till_done()

    assert set(issue_registry.issues) == set(issues_after_create_backup)
    for issue_id, issue_data in issues_after_create_backup.items():
        issue = issue_registry.issues[issue_id]
        assert issue.translation_key == issue_data["translation_key"]
        assert issue.translation_placeholders == issue_data["translation_placeholders"]


@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize(
    "exception", [BackupReaderWriterError("Boom!"), BaseException("Boom!")]
)
async def test_initiate_backup_non_agent_upload_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
    hass_storage: dict[str, Any],
    exception: Exception,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unknown or writer upload error during backup generation."""
    agent_ids = [LOCAL_AGENT_ID, "test.remote"]
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    mock_agents["test.remote"].async_upload_backup.side_effect = exception
    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids}
        )
        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.CREATE_BACKUP,
            "reason": None,
            "stage": None,
            "state": CreateBackupState.IN_PROGRESS,
        }
        result = await ws_client.receive_json()
        assert result["success"] is True

        backup_id = result["result"]["backup_job_id"]
        assert backup_id == generate_backup_id.return_value

        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.HOME_ASSISTANT,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.UPLOAD_TO_AGENTS,
        "state": CreateBackupState.IN_PROGRESS,
    }

    # Consume any upload progress events before the final state event
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": "upload_failed",
        "stage": None,
        "state": CreateBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    # The attempt is stored, but the failed backup is not completed
    attempted = dt_util.now().isoformat()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    config = hass_storage[DOMAIN]["data"]["config"]
    assert config["last_attempted_manual_backup"] == attempted
    assert config["last_completed_manual_backup"] is None
    assert config["last_completed_manual_backup_size"] is None


@pytest.mark.parametrize(
    "exception", [BackupReaderWriterError("Boom!"), Exception("Boom!")]
)
async def test_initiate_backup_with_task_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
    create_backup: AsyncMock,
    exception: Exception,
) -> None:
    """Test backup task error during backup generation."""
    backup_task: asyncio.Future[Any] = asyncio.Future()
    backup_task.set_exception(exception)
    create_backup.return_value = (NewBackup(backup_job_id="abc123"), backup_task)
    agent_ids = [LOCAL_AGENT_ID, "test.remote"]

    await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    await ws_client.send_json_auto_id(
        {"type": "backup/generate", "agent_ids": agent_ids}
    )
    await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": None,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": "upload_failed",
        "stage": None,
        "state": CreateBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    backup_id = result["result"]["backup_job_id"]
    assert backup_id == generate_backup_id.return_value


@pytest.mark.parametrize(
    (
        "open_call_count",
        "open_exception",
        "read_call_count",
        "read_exception",
        "close_call_count",
        "close_exception",
        "unlink_call_count",
        "unlink_exception",
    ),
    [
        (1, OSError("Boom!"), 0, None, 0, None, 1, None),
        (1, None, 1, OSError("Boom!"), 1, None, 1, None),
        (1, None, 1, None, 1, OSError("Boom!"), 1, None),
        (1, None, 1, None, 1, None, 1, OSError("Boom!")),
    ],
)
async def test_initiate_backup_file_error_upload_to_agents(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
    open_call_count: int,
    open_exception: Exception | None,
    read_call_count: int,
    read_exception: Exception | None,
    close_call_count: int,
    close_exception: Exception | None,
    unlink_call_count: int,
    unlink_exception: Exception | None,
) -> None:
    """Test file error during generate backup, while uploading to agents."""
    agent_ids = ["test.remote"]

    await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    open_mock = mock_open(read_data=b"test")
    open_mock.side_effect = open_exception
    open_mock.return_value.read.side_effect = read_exception
    open_mock.return_value.close.side_effect = close_exception

    with (
        patch("pathlib.Path.open", open_mock),
        patch("pathlib.Path.unlink", side_effect=unlink_exception) as unlink_mock,
    ):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids}
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.CREATE_BACKUP,
            "reason": None,
            "stage": None,
            "state": CreateBackupState.IN_PROGRESS,
        }
        result = await ws_client.receive_json()
        assert result["success"] is True

        backup_id = result["result"]["backup_job_id"]
        assert backup_id == generate_backup_id.return_value

        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.HOME_ASSISTANT,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.UPLOAD_TO_AGENTS,
        "state": CreateBackupState.IN_PROGRESS,
    }

    # Consume any upload progress events before the final state event
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": "upload_failed",
        "stage": None,
        "state": CreateBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    assert open_mock.call_count == open_call_count
    assert open_mock.return_value.read.call_count == read_call_count
    assert open_mock.return_value.close.call_count == close_call_count
    assert unlink_mock.call_count == unlink_call_count


@pytest.mark.parametrize(
    (
        "mkdir_call_count",
        "mkdir_exception",
        "write_archive_call_count",
        "write_archive_exception",
        "stat_call_count",
        "stat_exception",
        "error_message",
    ),
    [
        (1, OSError("Boom!"), 0, None, 0, None, "Failed to create dir"),
        (1, None, 1, OSError("Boom!"), 0, None, "Boom!"),
        (1, None, 1, None, 1, OSError("Boom!"), "Error getting size"),
    ],
)
async def test_initiate_backup_file_error_create_backup(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
    caplog: pytest.LogCaptureFixture,
    mkdir_call_count: int,
    mkdir_exception: Exception | None,
    write_archive_call_count: int,
    write_archive_exception: Exception | None,
    stat_call_count: int,
    stat_exception: Exception | None,
    error_message: str,
) -> None:
    """Test file error during generate backup, while creating backup."""
    agent_ids = ["test.remote"]

    await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with (
        patch(
            "homeassistant.components.backup.manager.async_write_archive",
            side_effect=write_archive_exception,
        ) as write_archive_mock,
        patch("pathlib.Path.mkdir", side_effect=mkdir_exception) as mkdir_mock,
        patch("pathlib.Path.stat", side_effect=stat_exception) as stat_mock,
    ):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids}
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.CREATE_BACKUP,
            "reason": None,
            "stage": None,
            "state": CreateBackupState.IN_PROGRESS,
        }
        result = await ws_client.receive_json()
        assert result["success"] is True

        backup_id = result["result"]["backup_job_id"]
        assert backup_id == generate_backup_id.return_value

        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.HOME_ASSISTANT,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": "upload_failed",
        "stage": None,
        "state": CreateBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    assert write_archive_mock.call_count == write_archive_call_count
    assert mkdir_mock.call_count == mkdir_call_count
    assert stat_mock.call_count == stat_call_count

    assert error_message in caplog.text


@pytest.mark.parametrize(
    ("database", "journal_mode", "locked_file"),
    [
        ("home-assistant_v2.db", "WAL", "home-assistant_v2.db"),
        ("history.sqlite", "WAL", "history.sqlite-shm"),
        ("history.sqlite", "DELETE", "history.sqlite"),
    ],
)
async def test_initiate_backup_open_database(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    tmp_path: Path,
    database: str,
    journal_mode: str,
    locked_file: str,
) -> None:
    """Test an open SQLite database keeps its locks and can be read from its backup."""
    await setup_backup_integration(hass)
    ws_client = await hass_ws_client(hass)

    connection = sqlite3.connect(hass.config.path(database))
    connection.execute(f"PRAGMA journal_mode={journal_mode}")
    connection.execute("CREATE TABLE test (value TEXT)")
    connection.execute("INSERT INTO test VALUES ('committed')")
    connection.commit()
    connection.execute("INSERT INTO test VALUES ('not committed')")

    await ws_client.send_json_auto_id(
        {"type": "backup/generate", "agent_ids": ["backup.local"]}
    )
    result = await ws_client.receive_json()
    assert result["success"] is True
    await hass.async_block_till_done()

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()
    assert len(result["result"]["backups"]) == 1

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _LOCK_FILE_SCRIPT,
        hass.config.path(locked_file),
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    assert b"BlockingIOError" in stderr
    connection.close()

    [backup_path] = Path(hass.config.path("backups")).glob("*.tar")
    with tarfile.open(backup_path) as outer_tar:
        core_tar_io = outer_tar.extractfile("homeassistant.tar.gz")
        with SecureTarFile(fileobj=core_tar_io, gzip=True) as core_tar:
            core_tar.extractall(tmp_path / "restored", filter="data")
    connection = sqlite3.connect(tmp_path / "restored/data" / database)
    assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert connection.execute("SELECT * FROM test").fetchall() == [("committed",)]
    connection.close()


def _mock_local_backup_agent(name: str) -> Mock:
    local_agent = mock_backup_agent(name)
    # This makes the local_agent pass isinstance checks for LocalBackupAgent
    local_agent.mock_add_spec(LocalBackupAgent)
    return local_agent


@pytest.mark.parametrize(
    ("agent_creator", "num_local_agents"),
    [(_mock_local_backup_agent, 2), (mock_backup_agent, 1)],
)
async def test_loading_platform_with_listener(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    agent_creator: Callable[[str], Mock],
    num_local_agents: int,
) -> None:
    """Test loading a backup agent platform which can be listened to."""
    ws_client = await hass_ws_client(hass)
    await setup_backup_integration(hass)
    manager = hass.data[DATA_MANAGER]

    get_agents_mock = AsyncMock(return_value=[agent_creator("remote1")])
    register_listener_mock = Mock()

    await setup_backup_platform(
        hass,
        domain="test",
        platform=Mock(
            async_get_backup_agents=get_agents_mock,
            async_register_backup_agents_listener=register_listener_mock,
        ),
    )
    await hass.async_block_till_done()

    await ws_client.send_json_auto_id({"type": "backup/agents/info"})
    resp = await ws_client.receive_json()
    assert resp["result"]["agents"] == [
        {"agent_id": "backup.local", "name": "local"},
        {"agent_id": "test.remote1", "name": "remote1"},
    ]
    assert len(manager.local_backup_agents) == num_local_agents

    get_agents_mock.assert_called_once_with(hass)
    register_listener_mock.assert_called_once_with(hass, listener=ANY)

    get_agents_mock.reset_mock()
    get_agents_mock.return_value = [agent_creator("remote2")]
    listener = register_listener_mock.call_args[1]["listener"]
    listener()

    get_agents_mock.assert_called_once_with(hass)
    await ws_client.send_json_auto_id({"type": "backup/agents/info"})
    resp = await ws_client.receive_json()
    assert resp["result"]["agents"] == [
        {"agent_id": "backup.local", "name": "local"},
        {"agent_id": "test.remote2", "name": "remote2"},
    ]
    assert len(manager.local_backup_agents) == num_local_agents


@pytest.mark.parametrize(
    "platform_mock",
    [
        Mock(async_pre_backup=AsyncMock(), spec=["async_pre_backup"]),
        Mock(async_post_backup=AsyncMock(), spec=["async_post_backup"]),
        Mock(spec=[]),
    ],
)
async def test_not_loading_bad_platforms(
    hass: HomeAssistant,
    platform_mock: Mock,
) -> None:
    """Test not loading bad backup platforms."""
    await setup_backup_platform(
        hass,
        domain="test",
        platform=platform_mock,
    )
    await setup_backup_integration(hass)

    assert platform_mock.mock_calls == []


async def test_exception_platform_pre(hass: HomeAssistant) -> None:
    """Test exception in pre step."""

    async def _mock_step(hass: HomeAssistant) -> None:
        raise HomeAssistantError("Test exception")

    remote_agent = mock_backup_agent("remote")
    await setup_backup_platform(
        hass,
        domain="test",
        platform=Mock(
            async_pre_backup=_mock_step,
            async_post_backup=AsyncMock(),
            async_get_backup_agents=AsyncMock(return_value=[remote_agent]),
        ),
    )
    await setup_backup_integration(hass)

    with pytest.raises(BackupManagerError) as err:
        await hass.services.async_call(
            DOMAIN,
            BackupService.CREATE,
            blocking=True,
        )

    assert str(err.value) == "Error during pre-backup: Test exception"


@pytest.mark.parametrize(
    ("unhandled_error", "expected_exception", "expected_msg"),
    [
        (None, BackupManagerError, "Error during post-backup: Test exception"),
        (
            HomeAssistantError("Boom"),
            BackupManagerExceptionGroup,
            (
                "Multiple errors when creating backup: Error during pre-backup: Boom, "
                "Error during post-backup: Test exception"
            ),
        ),
        (
            Exception("Boom"),
            BackupManagerExceptionGroup,
            (
                "Multiple errors when creating backup: Error during pre-backup: Boom, "
                "Error during post-backup: Test exception"
            ),
        ),
    ],
)
async def test_exception_platform_post(
    hass: HomeAssistant,
    unhandled_error: Exception | None,
    expected_exception: type[Exception],
    expected_msg: str,
) -> None:
    """Test exception in post step."""

    remote_agent = mock_backup_agent("remote")
    await setup_backup_platform(
        hass,
        domain="test",
        platform=Mock(
            # We let the pre_backup fail to test that unhandled errors are not discarded
            # when post backup fails
            async_pre_backup=AsyncMock(side_effect=unhandled_error),
            async_post_backup=AsyncMock(
                side_effect=HomeAssistantError("Test exception")
            ),
            async_get_backup_agents=AsyncMock(return_value=[remote_agent]),
        ),
    )
    await setup_backup_integration(hass)

    with pytest.raises(expected_exception, match=re.escape(expected_msg)):
        await hass.services.async_call(
            DOMAIN,
            BackupService.CREATE,
            blocking=True,
        )


@pytest.mark.parametrize(
    (
        "agent_id_params",
        "open_call_count",
        "move_call_count",
        "move_path_names",
        "remote_agent_backups",
        "remote_agent_backup_data",
        "temp_file_unlink_call_count",
    ),
    [
        (
            "agent_id=backup.local&agent_id=test.remote",
            2,
            1,
            ["Test_1970-01-01_00.00_00000000.tar"],
            {TEST_BACKUP_ABC123.backup_id: (TEST_BACKUP_ABC123, b"test")},
            b"test",
            0,
        ),
        (
            "agent_id=backup.local",
            1,
            1,
            ["Test_1970-01-01_00.00_00000000.tar"],
            {},
            None,
            0,
        ),
        (
            "agent_id=test.remote",
            2,
            0,
            [],
            {TEST_BACKUP_ABC123.backup_id: (TEST_BACKUP_ABC123, b"test")},
            b"test",
            1,
        ),
    ],
)
async def test_receive_backup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    agent_id_params: str,
    open_call_count: int,
    move_call_count: int,
    move_path_names: list[str],
    remote_agent_backups: dict[str, AgentBackup],
    remote_agent_backup_data: bytes | None,
    temp_file_unlink_call_count: int,
) -> None:
    """Test receive backup and upload to the local and a remote agent."""
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])
    # Make sure we wait for Platform.EVENT and Platform.SENSOR to be fully processed,
    # to avoid interference with the Path.open patching below which is used to verify
    # that the file is written to the expected location.
    await hass.async_block_till_done(True)
    client = await hass_client()

    upload_data = "test"
    open_mock = mock_open(read_data=upload_data.encode(encoding="utf-8"))

    with (
        patch("pathlib.Path.open", open_mock),
        patch(
            "homeassistant.components.backup.manager.make_backup_dir"
        ) as make_backup_dir_mock,
        patch("shutil.move") as move_mock,
        patch(
            "homeassistant.components.backup.manager.read_backup",
            return_value=TEST_BACKUP_ABC123,
        ),
        patch("pathlib.Path.unlink") as unlink_mock,
    ):
        resp = await client.post(
            f"/api/backup/upload?{agent_id_params}",
            data={"file": StringIO(upload_data)},
        )
        await hass.async_block_till_done()

    assert resp.status == 201
    assert open_mock.call_count == open_call_count
    assert make_backup_dir_mock.call_count == move_call_count + 1
    assert move_mock.call_count == move_call_count
    for index, name in enumerate(move_path_names):
        assert move_mock.call_args_list[index].args[1].name == name
    remote_agent = mock_agents["test.remote"]
    for backup_id, (backup, expected_backup_data) in remote_agent_backups.items():
        assert await remote_agent.async_get_backup(backup_id) == backup
        backup_data = bytearray()
        async for chunk in await remote_agent.async_download_backup(backup_id):
            backup_data += chunk
        assert backup_data == expected_backup_data
    assert unlink_mock.call_count == temp_file_unlink_call_count


@pytest.mark.parametrize(
    ("upload_size", "min_chunk_count"),
    [
        pytest.param(1024, 1, id="small"),
        pytest.param(MAX_CLIENT_SIZE + 1024, 2, id="above_max_client_size"),
    ],
)
async def test_receive_large_backup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    upload_size: int,
    min_chunk_count: int,
) -> None:
    """Test receiving a backup larger than the max request body size."""
    await setup_backup_integration(hass)
    # Make sure we wait for Platform.EVENT and Platform.SENSOR to be fully processed,
    # to avoid interference with the Path.open patching below which is used to verify
    # that the file is written to the expected location.
    await hass.async_block_till_done(True)
    client = await hass_client()
    open_mock = mock_open()

    with (
        patch("pathlib.Path.open", open_mock),
        patch("homeassistant.components.backup.manager.make_backup_dir"),
        patch("shutil.move"),
        patch(
            "homeassistant.components.backup.manager.read_backup",
            return_value=TEST_BACKUP_ABC123,
        ),
    ):
        data = FormData(quote_fields=False)
        data.add_field(
            "file",
            BytesIO(b"\0" * upload_size),
            filename="backup.tar",
            content_type="application/octet-stream",
        )
        resp = await client.post("/api/backup/upload?agent_id=backup.local", data=data)
        await hass.async_block_till_done()

    assert resp.status == 201
    assert await resp.json() == {"backup_id": TEST_BACKUP_ABC123.backup_id}
    written_chunks = [
        call.args[0] for call in open_mock.return_value.write.call_args_list
    ]
    assert sum(len(chunk) for chunk in written_chunks) == upload_size
    # The file must be written in bounded chunks, not buffered into memory whole
    assert len(written_chunks) >= min_chunk_count
    assert max(len(chunk) for chunk in written_chunks) <= BUF_SIZE


class _DisconnectingBodyPartReader:
    """Minimal BodyPartReader whose read_chunk raises after the first chunk.

    Models a client disconnect mid-upload: aiohttp sets a ConnectionResetError on
    the request payload and cancels the handler when the connection is lost.
    """

    filename = "backup.tar"

    def __init__(self, chunk: bytes, error: Exception) -> None:
        """Initialize the reader."""
        self._chunk = chunk
        self._error = error
        self._sent = False

    async def read_chunk(self, size: int) -> bytes:
        """Return one chunk, then raise on the next read."""
        if self._sent:
            raise self._error
        self._sent = True
        return self._chunk


async def test_receive_backup_stream_error_resets_state(hass: HomeAssistant) -> None:
    """Test the backup manager returns to IDLE when the upload stream fails.

    A client disconnect (or other stream error) mid-upload must not wedge the
    manager in a busy state; this drives the manager with a stream that raises
    rather than a real socket disconnect, which the test client can't produce.
    """
    await setup_backup_integration(hass)
    await hass.async_block_till_done(True)
    manager = hass.data[DATA_MANAGER]
    contents = _DisconnectingBodyPartReader(
        b"\0" * 1024, ConnectionResetError("Connection lost")
    )

    with (
        patch("pathlib.Path.open", mock_open()),
        patch("homeassistant.components.backup.manager.make_backup_dir"),
        patch("pathlib.Path.unlink") as unlink_mock,
    ):
        # Bound the await so a reintroduced deadlock fails fast instead of hanging.
        async with asyncio.timeout(10):
            with pytest.raises(ConnectionResetError):
                await manager.async_receive_backup(
                    agent_ids=["backup.local"], contents=contents
                )

    assert manager.state is BackupManagerState.IDLE
    # The partially written temp file is removed on the failed upload.
    assert unlink_mock.call_count == 1


async def test_receive_backup_unparsable_file_removed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test the temp file is removed when the uploaded backup can't be parsed."""
    await setup_backup_integration(hass)
    await hass.async_block_till_done(True)
    client = await hass_client()

    with (
        patch("pathlib.Path.open", mock_open(read_data=b"test")),
        patch("homeassistant.components.backup.manager.make_backup_dir"),
        patch(
            "homeassistant.components.backup.manager.read_backup",
            side_effect=OSError("Boom"),
        ),
        patch("pathlib.Path.unlink") as unlink_mock,
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=backup.local",
            data={"file": StringIO("test")},
        )
        await hass.async_block_till_done()

    assert resp.status == 500
    # The unparsable temp file is removed exactly once.
    assert unlink_mock.call_count == 1


async def test_receive_backup_valid_filename(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test receive backup with a valid filename."""
    await setup_backup_integration(hass)
    client = await hass_client()

    expected_path = Path(hass.config.path("tmp_backups"), "backup.tar")

    with (
        patch("shutil.move"),
        patch(
            "homeassistant.components.backup.manager.read_backup",
            return_value=TEST_BACKUP_ABC123,
        ) as read_backup_mock,
    ):
        data = FormData(quote_fields=False)
        data.add_field(
            "file",
            "test",
            filename="backup.tar",
            content_type="application/octet-stream",
        )
        resp = await client.post(
            "/api/backup/upload?agent_id=backup.local",
            data=data,
        )
        await hass.async_block_till_done()

    assert resp.status == 201
    read_backup_mock.assert_called_once_with(expected_path)


@pytest.mark.parametrize(
    "suggested_filename",
    [
        "../traversal.tar",
        "../../etc/passwd",
        "subdir/backup.tar",
        ".",
        "..",
        "../..",
        "..\\traversal.tar",
        "C:\\fakepath\\backup.tar",
    ],
)
async def test_receive_backup_path_traversal(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    suggested_filename: str,
) -> None:
    """Test receive backup rejects filenames with path traversal."""
    await setup_backup_integration(hass)
    client = await hass_client()

    data = FormData(quote_fields=False)
    data.add_field(
        "file",
        "test",
        filename=suggested_filename,
        content_type="application/octet-stream",
    )
    resp = await client.post(
        "/api/backup/upload?agent_id=backup.local",
        data=data,
    )

    assert resp.status == 400


@pytest.mark.parametrize(
    "name",
    [
        "/absolute/path",
        "../parent",
        "with/slash",
    ],
)
async def test_receive_backup_rejects_unsafe_inner_name(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    name: str,
) -> None:
    """Test receive backup rejects an inner name that would escape the backup dir."""
    await setup_backup_integration(hass)
    client = await hass_client()

    backup = replace(TEST_BACKUP_ABC123, name=name)
    with patch(
        "homeassistant.components.backup.manager.read_backup",
        return_value=backup,
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=backup.local",
            data={"file": StringIO("test")},
        )

    assert resp.status == 400


async def test_receive_backup_busy_manager(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    create_backup: AsyncMock,
) -> None:
    """Test receive backup with a busy manager."""
    new_backup = NewBackup(backup_job_id="time-123")
    backup_task: asyncio.Future[WrittenBackup] = asyncio.Future()
    create_backup.return_value = (new_backup, backup_task)
    await setup_backup_integration(hass)
    client = await hass_client()
    ws_client = await hass_ws_client(hass)

    upload_data = "test"

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})
    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": "idle"}

    result = await ws_client.receive_json()
    assert result["success"] is True

    await ws_client.send_json_auto_id(
        {"type": "backup/generate", "agent_ids": ["backup.local"]}
    )
    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": "create_backup",
        "reason": None,
        "stage": None,
        "state": "in_progress",
    }
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {"backup_job_id": "time-123"}

    assert create_backup.call_count == 1

    resp = await client.post(
        "/api/backup/upload?agent_id=backup.local",
        data={"file": StringIO(upload_data)},
    )

    assert resp.status == 500
    assert (
        await resp.text()
        == "Can't upload backup file: Backup manager busy: create_backup"
    )

    # finish the backup
    backup_task.set_result(
        WrittenBackup(
            addon_errors={},
            backup=TEST_BACKUP_ABC123,
            folder_errors={},
            open_stream=AsyncMock(),
            release_stream=AsyncMock(),
        )
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize("exception", [BackupAgentError("Boom!"), Exception("Boom!")])
async def test_receive_backup_agent_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    exception: Exception,
) -> None:
    """Test upload error during backup receive."""
    backup_1 = replace(TEST_BACKUP_ABC123, backup_id="backup1")  # matching instance id
    backup_2 = replace(TEST_BACKUP_DEF456, backup_id="backup2")  # other instance id
    backup_3 = replace(TEST_BACKUP_ABC123, backup_id="backup3")  # matching instance id
    backups_info: list[dict[str, Any]] = [
        {
            "addons": [
                {
                    "name": "Test",
                    "slug": "test",
                    "version": "1.0.0",
                },
            ],
            "agents": {"test.remote": {"protected": False, "size": 0}},
            "backup_id": "backup1",
            "database_included": True,
            "date": "1970-01-01T00:00:00.000Z",
            "extra_metadata": {
                "instance_id": "our_uuid",
                "with_automatic_settings": True,
            },
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [
                "media",
                "share",
            ],
            "homeassistant_included": True,
            "homeassistant_version": "2024.12.0",
            "name": "Test",
            "with_automatic_settings": True,
        },
        {
            "addons": [],
            "agents": {"test.remote": {"protected": False, "size": 1}},
            "backup_id": "backup2",
            "database_included": False,
            "date": "1980-01-01T00:00:00.000Z",
            "extra_metadata": {
                "instance_id": "unknown_uuid",
                "with_automatic_settings": True,
            },
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [
                "media",
                "share",
            ],
            "homeassistant_included": True,
            "homeassistant_version": "2024.12.0",
            "name": "Test 2",
            "with_automatic_settings": None,
        },
        {
            "addons": [
                {
                    "name": "Test",
                    "slug": "test",
                    "version": "1.0.0",
                },
            ],
            "agents": {"test.remote": {"protected": False, "size": 0}},
            "backup_id": "backup3",
            "database_included": True,
            "date": "1970-01-01T00:00:00.000Z",
            "extra_metadata": {
                "instance_id": "our_uuid",
                "with_automatic_settings": True,
            },
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [
                "media",
                "share",
            ],
            "homeassistant_included": True,
            "homeassistant_version": "2024.12.0",
            "name": "Test",
            "with_automatic_settings": True,
        },
    ]

    mock_agents = await setup_backup_integration(
        hass,
        remote_agents=["test.remote"],
        backups={"test.remote": [backup_1, backup_2, backup_3]},
    )

    client = await hass_client()
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": backups_info,
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id(
        {"type": "backup/config/update", "retention": {"copies": 1, "days": None}}
    )
    result = await ws_client.receive_json()
    assert result["success"]

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    upload_data = "test"
    open_mock = mock_open(read_data=upload_data.encode(encoding="utf-8"))

    mock_agents["test.remote"].async_upload_backup.side_effect = exception
    with (
        patch("pathlib.Path.open", open_mock),
        patch("shutil.move") as move_mock,
        patch(
            "homeassistant.components.backup.manager.read_backup",
            return_value=TEST_BACKUP_ABC123,
        ),
        patch("pathlib.Path.unlink") as unlink_mock,
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=test.remote",
            data={"file": StringIO(upload_data)},
        )
        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": None,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.RECEIVE_FILE,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.UPLOAD_TO_AGENTS,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "agent_id": "test.remote",
        "uploaded_bytes": 0,
        "total_bytes": 0,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": None,
        "state": ReceiveBackupState.COMPLETED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": backups_info,
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": {
            "manager_state": "receive_backup",
            "reason": None,
            "stage": None,
            "state": "completed",
        },
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await hass.async_block_till_done()
    assert hass_storage[DOMAIN]["data"]["backups"] == [
        {
            "backup_id": "abc123",
            "failed_addons": [],
            "failed_agent_ids": ["test.remote"],
            "failed_folders": [],
        }
    ]

    assert resp.status == 201
    assert open_mock.call_count == 1
    assert move_mock.call_count == 0
    assert unlink_mock.call_count == 1
    assert mock_agents["test.remote"].async_delete_backup.call_count == 0


@pytest.mark.parametrize("exception", [asyncio.CancelledError("Boom!")])
async def test_receive_backup_non_agent_upload_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    exception: Exception,
) -> None:
    """Test non agent upload error during backup receive."""
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])

    client = await hass_client()
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    upload_data = "test"
    open_mock = mock_open(read_data=upload_data.encode(encoding="utf-8"))

    mock_agents["test.remote"].async_upload_backup.side_effect = exception
    with (
        patch("pathlib.Path.open", open_mock),
        patch("shutil.move") as move_mock,
        patch(
            "homeassistant.components.backup.manager.read_backup",
            return_value=TEST_BACKUP_ABC123,
        ),
        patch("pathlib.Path.unlink") as unlink_mock,
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=test.remote",
            data={"file": StringIO(upload_data)},
        )
        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": None,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.RECEIVE_FILE,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.UPLOAD_TO_AGENTS,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "agent_id": "test.remote",
        "uploaded_bytes": 0,
        "total_bytes": 0,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    assert DOMAIN not in hass_storage
    assert resp.status == 500
    assert open_mock.call_count == 1
    assert move_mock.call_count == 0
    assert unlink_mock.call_count == 0


@pytest.mark.parametrize(
    (
        "open_call_count",
        "open_exception",
        "write_call_count",
        "write_exception",
        "close_call_count",
        "close_exception",
    ),
    [
        (1, OSError("Boom!"), 0, None, 0, None),
        (1, None, 1, OSError("Boom!"), 1, None),
        (1, None, 1, None, 1, OSError("Boom!")),
    ],
)
async def test_receive_backup_file_write_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    open_call_count: int,
    open_exception: Exception | None,
    write_call_count: int,
    write_exception: Exception | None,
    close_call_count: int,
    close_exception: Exception | None,
) -> None:
    """Test file write error during backup receive."""
    await setup_backup_integration(hass, remote_agents=["test.remote"])

    client = await hass_client()
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    upload_data = "test"
    open_mock = mock_open(read_data=upload_data.encode(encoding="utf-8"))
    open_mock.side_effect = open_exception
    open_mock.return_value.write.side_effect = write_exception
    open_mock.return_value.close.side_effect = close_exception

    with (
        patch("pathlib.Path.open", open_mock),
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=test.remote",
            data={"file": StringIO(upload_data)},
        )
        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": None,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.RECEIVE_FILE,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": "unknown_error",
        "stage": None,
        "state": ReceiveBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    assert resp.status == 500
    assert open_mock.call_count == open_call_count
    assert open_mock.return_value.write.call_count == write_call_count
    assert open_mock.return_value.close.call_count == close_call_count


@pytest.mark.parametrize(
    "exception",
    [
        OSError("Boom!"),
        tarfile.TarError("Boom!"),
        json.JSONDecodeError("Boom!", "test", 1),
        KeyError("Boom!"),
    ],
)
async def test_receive_backup_read_tar_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    exception: Exception,
) -> None:
    """Test read tar error during backup receive."""
    await setup_backup_integration(hass, remote_agents=["test.remote"])

    client = await hass_client()
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    upload_data = "test"
    open_mock = mock_open(read_data=upload_data.encode(encoding="utf-8"))

    with (
        patch("pathlib.Path.open", open_mock),
        patch(
            "homeassistant.components.backup.manager.read_backup",
            side_effect=exception,
        ) as read_backup,
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=test.remote",
            data={"file": StringIO(upload_data)},
        )
        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": None,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.RECEIVE_FILE,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": "unknown_error",
        "stage": None,
        "state": ReceiveBackupState.FAILED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    assert resp.status == 500
    assert read_backup.call_count == 1


@pytest.mark.parametrize(
    (
        "open_call_count",
        "open_exception",
        "read_call_count",
        "read_exception",
        "close_call_count",
        "close_exception",
        "unlink_call_count",
        "unlink_exception",
        "final_state",
        "final_state_reason",
        "response_status",
    ),
    [
        (
            2,
            [DEFAULT, OSError("Boom!")],
            0,
            None,
            1,
            [DEFAULT, DEFAULT],
            1,
            None,
            ReceiveBackupState.COMPLETED,
            None,
            201,
        ),
        (
            2,
            [DEFAULT, DEFAULT],
            1,
            OSError("Boom!"),
            2,
            [DEFAULT, DEFAULT],
            1,
            None,
            ReceiveBackupState.COMPLETED,
            None,
            201,
        ),
        (
            2,
            [DEFAULT, DEFAULT],
            1,
            None,
            2,
            [DEFAULT, OSError("Boom!")],
            1,
            None,
            ReceiveBackupState.COMPLETED,
            None,
            201,
        ),
        (
            2,
            [DEFAULT, DEFAULT],
            1,
            None,
            2,
            [DEFAULT, DEFAULT],
            1,
            OSError("Boom!"),
            ReceiveBackupState.FAILED,
            "unknown_error",
            500,
        ),
    ],
)
async def test_receive_backup_file_read_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    open_call_count: int,
    open_exception: list[Exception | None],
    read_call_count: int,
    read_exception: Exception | None,
    close_call_count: int,
    close_exception: list[Exception | None],
    unlink_call_count: int,
    unlink_exception: Exception | None,
    final_state: ReceiveBackupState,
    final_state_reason: str | None,
    response_status: int,
) -> None:
    """Test file read error during backup receive."""
    await setup_backup_integration(hass, remote_agents=["test.remote"])

    client = await hass_client()
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()

    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    upload_data = "test"
    open_mock = mock_open(read_data=upload_data.encode(encoding="utf-8"))

    open_mock.side_effect = open_exception
    open_mock.return_value.read.side_effect = read_exception
    open_mock.return_value.close.side_effect = close_exception

    with (
        patch("pathlib.Path.open", open_mock),
        patch("pathlib.Path.unlink", side_effect=unlink_exception) as unlink_mock,
        patch(
            "homeassistant.components.backup.manager.read_backup",
            return_value=TEST_BACKUP_ABC123,
        ),
    ):
        resp = await client.post(
            "/api/backup/upload?agent_id=test.remote",
            data={"file": StringIO(upload_data)},
        )
        await hass.async_block_till_done()

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": None,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.RECEIVE_FILE,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": None,
        "stage": ReceiveBackupStage.UPLOAD_TO_AGENTS,
        "state": ReceiveBackupState.IN_PROGRESS,
    }

    # Consume any upload progress events before the final state event
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.RECEIVE_BACKUP,
        "reason": final_state_reason,
        "stage": None,
        "state": final_state,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    assert resp.status == response_status
    assert open_mock.call_count == open_call_count
    assert open_mock.return_value.read.call_count == read_call_count
    assert open_mock.return_value.close.call_count == close_call_count
    assert unlink_mock.call_count == unlink_call_count


@pytest.mark.parametrize(
    "available_backups", [[TEST_BACKUP_PATH_ABC123, TEST_BACKUP_PATH_DEF456]]
)
@pytest.mark.parametrize(
    (
        "agent_id",
        "backup_id",
        "password_param",
        "backup_path",
        "restore_database",
        "restore_homeassistant",
        "dir",
    ),
    [
        (
            LOCAL_AGENT_ID,
            TEST_BACKUP_ABC123.backup_id,
            {},
            TEST_BACKUP_PATH_ABC123,
            True,
            False,
            "backups",
        ),
        (
            LOCAL_AGENT_ID,
            TEST_BACKUP_DEF456.backup_id,
            {},
            TEST_BACKUP_PATH_DEF456,
            True,
            False,
            "backups",
        ),
        (
            LOCAL_AGENT_ID,
            TEST_BACKUP_ABC123.backup_id,
            {"password": "abc123"},
            TEST_BACKUP_PATH_ABC123,
            False,
            True,
            "backups",
        ),
        (
            "test.remote",
            TEST_BACKUP_ABC123.backup_id,
            {},
            TEST_BACKUP_PATH_ABC123,
            True,
            True,
            "tmp_backups",
        ),
    ],
)
async def test_restore_backup(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    agent_id: str,
    backup_id: str,
    password_param: dict[str, str],
    backup_path: Path,
    restore_database: bool,
    restore_homeassistant: bool,
    dir: str,
) -> None:
    """Test restore backup."""
    password = password_param.get("password")
    config_dir = Path(hass.config.path())
    (config_dir / "backups/ha_backup_1.partial").touch()
    (config_dir / "tmp_backups/ha_backup_1.partial.marker").touch()
    await setup_backup_integration(
        hass,
        remote_agents=["test.remote"],
        backups={"test.remote": [TEST_BACKUP_ABC123]},
    )

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with (
        patch("pathlib.Path.exists", return_value=True),
        patch("pathlib.Path.open"),
        patch("pathlib.Path.write_text") as mocked_write_text,
        patch("homeassistant.core.ServiceRegistry.async_call") as mocked_service_call,
        patch(
            "homeassistant.components.backup.manager.validate_password"
        ) as validate_password_mock,
        patch(
            "homeassistant.components.backup.backup.read_backup",
            side_effect=mock_read_backup,
        ),
    ):
        await ws_client.send_json_auto_id(
            {
                "type": "backup/restore",
                "backup_id": backup_id,
                "agent_id": agent_id,
                "restore_database": restore_database,
                "restore_homeassistant": restore_homeassistant,
            }
            | password_param
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.IN_PROGRESS,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.CORE_RESTART,
        }

        # Note: The core restart is not tested here, in reality the following events
        # are not sent because the core restart closes the WS connection.
        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.COMPLETED,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {"manager_state": BackupManagerState.IDLE}

        result = await ws_client.receive_json()
        assert result["success"] is True

    full_backup_path = f"{hass.config.path()}/{dir}/{backup_path.name}"
    expected_restore_file = json.dumps(
        {
            "path": full_backup_path,
            "password": password,
            "remove_after_restore": agent_id != LOCAL_AGENT_ID,
            "restore_database": restore_database,
            "restore_homeassistant": restore_homeassistant,
        }
    )
    validate_password_mock.assert_called_once_with(Path(full_backup_path), password)
    assert mocked_write_text.call_args[0][0] == expected_restore_file
    assert mocked_service_call.called
    # An incomplete archive which was left behind isn't kept by the restore.
    assert not list(config_dir.glob("*backups/*.partial*"))


@pytest.mark.parametrize("available_backups", [[TEST_BACKUP_PATH_ABC123]])
@pytest.mark.parametrize(
    ("agent_id", "dir"), [(LOCAL_AGENT_ID, "backups"), ("test.remote", "tmp_backups")]
)
async def test_restore_backup_wrong_password(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    agent_id: str,
    dir: str,
) -> None:
    """Test restore backup wrong password."""
    password = "hunter2"
    await setup_backup_integration(
        hass,
        remote_agents=["test.remote"],
        backups={"test.remote": [TEST_BACKUP_ABC123]},
    )

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with (
        patch("pathlib.Path.exists", return_value=True),
        patch("pathlib.Path.open"),
        patch("pathlib.Path.write_text") as mocked_write_text,
        patch("homeassistant.core.ServiceRegistry.async_call") as mocked_service_call,
        patch(
            "homeassistant.components.backup.manager.validate_password"
        ) as validate_password_mock,
        patch(
            "homeassistant.components.backup.backup.read_backup",
            side_effect=mock_read_backup,
        ),
    ):
        validate_password_mock.return_value = False
        await ws_client.send_json_auto_id(
            {
                "type": "backup/restore",
                "backup_id": TEST_BACKUP_ABC123.backup_id,
                "agent_id": agent_id,
                "password": password,
            }
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.IN_PROGRESS,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": "password_incorrect",
            "stage": None,
            "state": RestoreBackupState.FAILED,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {"manager_state": BackupManagerState.IDLE}

        result = await ws_client.receive_json()
        assert not result["success"]
        assert result["error"]["code"] == "password_incorrect"

    backup_path = f"{hass.config.path()}/{dir}/abc123.tar"
    validate_password_mock.assert_called_once_with(Path(backup_path), password)
    mocked_write_text.assert_not_called()
    mocked_service_call.assert_not_called()


@pytest.mark.parametrize("available_backups", [[TEST_BACKUP_PATH_ABC123]])
@pytest.mark.parametrize(
    ("parameters", "expected_error", "expected_reason"),
    [
        (
            {"backup_id": "no_such_backup"},
            f"Backup no_such_backup not found in agent {LOCAL_AGENT_ID}",
            "backup_manager_error",
        ),
        (
            {"restore_addons": ["blah"]},
            "Addons and folders are not supported in core restore",
            "backup_reader_writer_error",
        ),
        (
            {"restore_folders": [Folder.ADDONS]},
            "Addons and folders are not supported in core restore",
            "backup_reader_writer_error",
        ),
        (
            {"restore_database": False, "restore_homeassistant": False},
            "Home Assistant or database must be included in restore",
            "backup_reader_writer_error",
        ),
    ],
)
async def test_restore_backup_wrong_parameters(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    parameters: dict[str, Any],
    expected_error: str,
    expected_reason: str,
) -> None:
    """Test restore backup wrong parameters."""
    await setup_backup_integration(hass)

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with (
        patch("pathlib.Path.exists", return_value=True),
        patch("pathlib.Path.write_text") as mocked_write_text,
        patch("homeassistant.core.ServiceRegistry.async_call") as mocked_service_call,
        patch(
            "homeassistant.components.backup.backup.read_backup",
            side_effect=mock_read_backup,
        ),
    ):
        await ws_client.send_json_auto_id(
            {
                "type": "backup/restore",
                "backup_id": TEST_BACKUP_ABC123.backup_id,
                "agent_id": LOCAL_AGENT_ID,
            }
            | parameters
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.IN_PROGRESS,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": expected_reason,
            "stage": None,
            "state": RestoreBackupState.FAILED,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {"manager_state": BackupManagerState.IDLE}

        result = await ws_client.receive_json()
        assert not result["success"]
        assert result["error"]["code"] == "home_assistant_error"
        assert result["error"]["message"] == expected_error

    mocked_write_text.assert_not_called()
    mocked_service_call.assert_not_called()


async def test_restore_backup_when_busy(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test restore backup with busy manager."""
    await setup_backup_integration(hass)
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id(
        {"type": "backup/generate", "agent_ids": [LOCAL_AGENT_ID]}
    )
    result = await ws_client.receive_json()

    assert result["success"] is True

    await ws_client.send_json_auto_id(
        {
            "type": "backup/restore",
            "backup_id": TEST_BACKUP_ABC123.backup_id,
            "agent_id": LOCAL_AGENT_ID,
        }
    )
    result = await ws_client.receive_json()

    assert result["success"] is False
    assert result["error"]["code"] == "home_assistant_error"
    assert result["error"]["message"] == "Backup manager busy: create_backup"


@pytest.mark.parametrize(
    ("exception", "error_code", "error_message", "expected_reason"),
    [
        (
            BackupAgentError("Boom!"),
            "home_assistant_error",
            "Boom!",
            "backup_agent_error",
        ),
        (
            Exception("Boom!"),
            "unknown_error",
            "Unknown error",
            "unknown_error",
        ),
    ],
)
async def test_restore_backup_agent_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    exception: Exception,
    error_code: str,
    error_message: str,
    expected_reason: str,
) -> None:
    """Test restore backup with agent error."""
    mock_agents = await setup_backup_integration(
        hass,
        remote_agents=["test.remote"],
        backups={"test.remote": [TEST_BACKUP_ABC123]},
    )
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    mock_agents["test.remote"].async_download_backup.side_effect = exception
    with (
        patch("pathlib.Path.open"),
        patch("pathlib.Path.write_text") as mocked_write_text,
        patch("homeassistant.core.ServiceRegistry.async_call") as mocked_service_call,
    ):
        await ws_client.send_json_auto_id(
            {
                "type": "backup/restore",
                "backup_id": TEST_BACKUP_ABC123.backup_id,
                "agent_id": "test.remote",
            }
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.IN_PROGRESS,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": expected_reason,
            "stage": None,
            "state": RestoreBackupState.FAILED,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {"manager_state": BackupManagerState.IDLE}

        result = await ws_client.receive_json()
        assert not result["success"]
        assert result["error"]["code"] == error_code
        assert result["error"]["message"] == error_message

    assert mock_agents["test.remote"].async_download_backup.call_count == 1
    assert mocked_write_text.call_count == 0
    assert mocked_service_call.call_count == 0


@pytest.mark.parametrize(
    (
        "download_call_count",
        "open_call_count",
        "open_exception",
        "write_call_count",
        "write_exception",
        "close_call_count",
        "close_exception",
        "write_text_call_count",
        "write_text_exception",
        "validate_password_call_count",
    ),
    [
        (
            0,
            1,
            OSError("Boom!"),
            0,
            None,
            0,
            None,
            0,
            None,
            0,
        ),
        (
            1,
            1,
            None,
            1,
            OSError("Boom!"),
            1,
            None,
            0,
            None,
            0,
        ),
        (
            1,
            1,
            None,
            1,
            None,
            1,
            OSError("Boom!"),
            0,
            None,
            0,
        ),
        (
            1,
            1,
            None,
            1,
            None,
            1,
            None,
            1,
            OSError("Boom!"),
            1,
        ),
    ],
)
async def test_restore_backup_file_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    download_call_count: int,
    open_call_count: int,
    open_exception: list[Exception | None],
    write_call_count: int,
    write_exception: Exception | None,
    close_call_count: int,
    close_exception: list[Exception | None],
    write_text_call_count: int,
    write_text_exception: Exception | None,
    validate_password_call_count: int,
) -> None:
    """Test restore backup with file error."""
    mock_agents = await setup_backup_integration(
        hass,
        remote_agents=["test.remote"],
        backups={"test.remote": [TEST_BACKUP_ABC123]},
    )
    download_backup = mock_agents["test.remote"].async_download_backup.side_effect
    streams: list[AsyncGenerator[bytes]] = []

    async def download_and_track(backup_id: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Download a backup and keep track of the stream."""
        stream = await download_backup(backup_id, **kwargs)
        streams.append(stream)
        return stream

    mock_agents["test.remote"].async_download_backup.side_effect = download_and_track
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    open_mock = mock_open()
    open_mock.side_effect = open_exception
    open_mock.return_value.write.side_effect = write_exception
    open_mock.return_value.close.side_effect = close_exception

    with (
        patch("pathlib.Path.open", open_mock),
        patch(
            "pathlib.Path.write_text", side_effect=write_text_exception
        ) as mocked_write_text,
        patch("homeassistant.core.ServiceRegistry.async_call") as mocked_service_call,
        patch(
            "homeassistant.components.backup.manager.validate_password"
        ) as validate_password_mock,
    ):
        await ws_client.send_json_auto_id(
            {
                "type": "backup/restore",
                "backup_id": TEST_BACKUP_ABC123.backup_id,
                "agent_id": "test.remote",
            }
        )

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": None,
            "stage": None,
            "state": RestoreBackupState.IN_PROGRESS,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.RESTORE_BACKUP,
            "reason": "unknown_error",
            "stage": None,
            "state": RestoreBackupState.FAILED,
        }

        result = await ws_client.receive_json()
        assert result["event"] == {"manager_state": BackupManagerState.IDLE}

        result = await ws_client.receive_json()
        assert not result["success"]
        assert result["error"]["code"] == "unknown_error"
        assert result["error"]["message"] == "Unknown error"

    assert (
        mock_agents["test.remote"].async_download_backup.call_count
        == download_call_count
    )
    assert all(
        inspect.getasyncgenstate(stream) == inspect.AGEN_CLOSED for stream in streams
    )
    assert validate_password_mock.call_count == validate_password_call_count
    assert open_mock.call_count == open_call_count
    assert open_mock.return_value.write.call_count == write_call_count
    assert open_mock.return_value.close.call_count == close_call_count
    assert mocked_write_text.call_count == write_text_call_count
    assert mocked_service_call.call_count == 0


@pytest.mark.usefixtures("mock_ha_version")
@pytest.mark.parametrize(
    ("commands", "agent_ids", "password", "protected_backup", "inner_tar_password"),
    [
        (
            [],
            ["backup.local", "test.remote"],
            None,
            {"backup.local": False, "test.remote": False},
            None,
        ),
        (
            [],
            ["backup.local", "test.remote"],
            "hunter2",
            {"backup.local": True, "test.remote": True},
            "hunter2",
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": False},
                        "test.remote": {"protected": False},
                    },
                }
            ],
            ["backup.local", "test.remote"],
            "hunter2",
            {"backup.local": False, "test.remote": False},
            None,  # None of the agents are protected
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": False},
                        "test.remote": {"protected": True},
                    },
                }
            ],
            ["backup.local", "test.remote"],
            "hunter2",
            {"backup.local": False, "test.remote": True},
            None,  # Local agent is not protected
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": True},
                        "test.remote": {"protected": False},
                    },
                }
            ],
            ["backup.local", "test.remote"],
            "hunter2",
            {"backup.local": True, "test.remote": False},
            "hunter2",  # Local agent is protected
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": True},
                        "test.remote": {"protected": True},
                    },
                }
            ],
            ["backup.local", "test.remote"],
            "hunter2",
            {"backup.local": True, "test.remote": True},
            "hunter2",
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": False},
                        "test.remote": {"protected": True},
                    },
                }
            ],
            ["backup.local", "test.remote"],
            None,
            {"backup.local": False, "test.remote": False},
            None,  # No password supplied
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": False},
                        "test.remote": {"protected": True},
                    },
                }
            ],
            ["test.remote"],
            "hunter2",
            {"test.remote": True},
            "hunter2",
        ),
        (
            [
                {
                    "type": "backup/config/update",
                    "agents": {
                        "backup.local": {"protected": False},
                        "test.remote": {"protected": False},
                    },
                }
            ],
            ["test.remote"],
            "hunter2",
            {"test.remote": False},
            "hunter2",  # Temporary backup protected when password set
        ),
    ],
)
async def test_initiate_backup_per_agent_encryption(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
    commands: dict[str, Any],
    agent_ids: list[str],
    password: str | None,
    protected_backup: dict[str, bool],
    inner_tar_password: str | None,
) -> None:
    """Test generate backup where encryption is selectively set on agents."""
    await setup_backup_integration(hass, remote_agents=["test.remote"])

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {
        "backups": [],
        "agent_error_translations": {},
        "agent_errors": {},
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    for command in commands:
        await ws_client.send_json_auto_id(command)
        result = await ws_client.receive_json()
        assert result["success"] is True

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with (
        patch("pathlib.Path.open", mock_open(read_data=b"test")),
        patch(
            "homeassistant.components.backup.manager.async_write_archive",
            wraps=async_write_archive,
        ) as write_archive_mock,
    ):
        await ws_client.send_json_auto_id(
            {
                "type": "backup/generate",
                "agent_ids": agent_ids,
                "password": password,
                "name": "test",
            }
        )
        result = await ws_client.receive_json()
        assert result["event"] == {
            "manager_state": BackupManagerState.CREATE_BACKUP,
            "reason": None,
            "stage": None,
            "state": CreateBackupState.IN_PROGRESS,
        }
        result = await ws_client.receive_json()
        assert result["success"] is True

        backup_id = result["result"]["backup_job_id"]
        assert backup_id == generate_backup_id.return_value

        await hass.async_block_till_done()

    assert write_archive_mock.mock_calls[0] == call(
        hass,
        ANY,
        backup_json=ANY,
        excludes=ANY,
        password=inner_tar_password,
    )

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.HOME_ASSISTANT,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.UPLOAD_TO_AGENTS,
        "state": CreateBackupState.IN_PROGRESS,
    }

    # Consume any upload progress events before the final state event
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.CLEANING_UP,
        "state": CreateBackupState.IN_PROGRESS,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": None,
        "state": CreateBackupState.COMPLETED,
    }

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    await ws_client.send_json_auto_id(
        {"type": "backup/details", "backup_id": backup_id}
    )
    result = await ws_client.receive_json()

    backup_data = result["result"]["backup"]

    assert backup_data == {
        "addons": [],
        "agents": {
            agent_id: {"protected": protected_backup[agent_id], "size": ANY}
            for agent_id in agent_ids
        },
        "backup_id": backup_id,
        "database_included": True,
        "date": ANY,
        "extra_metadata": {"instance_id": "our_uuid", "with_automatic_settings": False},
        "failed_addons": [],
        "failed_agent_ids": [],
        "failed_folders": [],
        "folders": [],
        "homeassistant_included": True,
        "homeassistant_version": "2025.1.0",
        "name": "test",
        "with_automatic_settings": False,
    }


@pytest.mark.parametrize(
    ("restore_result", "last_action_event"),
    [
        (
            {"error": None, "error_type": None, "success": True},
            {
                "manager_state": "restore_backup",
                "reason": None,
                "stage": None,
                "state": "completed",
            },
        ),
        (
            {"error": "Boom!", "error_type": "ValueError", "success": False},
            {
                "manager_state": "restore_backup",
                "reason": "Boom!",
                "stage": None,
                "state": "failed",
            },
        ),
    ],
)
async def test_restore_progress_after_restart(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    restore_result: dict[str, Any],
    last_action_event: dict[str, Any],
) -> None:
    """Test restore backup progress after restart."""

    with patch(
        "pathlib.Path.read_bytes", return_value=json.dumps(restore_result).encode()
    ):
        await setup_backup_integration(hass)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {
        "agent_error_translations": {},
        "agent_errors": {},
        "backups": [],
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": last_action_event,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }


async def test_restore_progress_after_restart_fail_to_remove(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test restore backup progress after restart when failing to remove result file."""

    with patch("pathlib.Path.unlink", side_effect=OSError("Boom!")):
        await setup_backup_integration(hass)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {
        "agent_error_translations": {},
        "agent_errors": {},
        "backups": [],
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": None,
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }

    assert (
        "Unexpected error deleting backup restore result file: <class 'OSError'> Boom!"
        in caplog.text
    )


async def test_manager_blocked_until_home_assistant_started(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test backup manager's state is blocked until Home Assistant has started."""

    hass.set_state(CoreState.not_running)

    await setup_backup_integration(hass)
    manager = hass.data[DATA_MANAGER]

    assert manager.state == BackupManagerState.BLOCKED
    assert manager.last_action_event is None

    # Fired when Home Assistant changes to starting state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert manager.state == BackupManagerState.BLOCKED
    assert manager.last_action_event is None

    # Fired when Home Assistant changes to running state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert manager.state == BackupManagerState.IDLE
    assert manager.last_action_event is None


async def test_manager_not_blocked_after_restore(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test restore backup progress after restart."""
    restore_result = {"error": None, "error_type": None, "success": True}

    hass.set_state(CoreState.not_running)
    with patch(
        "pathlib.Path.read_bytes", return_value=json.dumps(restore_result).encode()
    ):
        await setup_backup_integration(hass)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id({"type": "backup/info"})
    result = await ws_client.receive_json()
    assert result["success"] is True
    assert result["result"] == {
        "agent_error_translations": {},
        "agent_errors": {},
        "backups": [],
        "last_attempted_automatic_backup": None,
        "last_completed_automatic_backup": None,
        "last_action_event": {
            "manager_state": "restore_backup",
            "reason": None,
            "stage": None,
            "state": "completed",
        },
        "next_automatic_backup": None,
        "next_automatic_backup_additional": False,
        "state": "idle",
    }


async def test_upload_progress_event(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
) -> None:
    """Test that upload progress events are fired when an agent reports progress."""
    agent_ids = [LOCAL_AGENT_ID, "test.remote"]
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])

    remote_agent = mock_agents["test.remote"]
    original_side_effect = remote_agent.async_upload_backup.side_effect

    async def upload_with_progress(**kwargs: Any) -> None:
        """Upload and report progress."""
        on_progress = kwargs["on_progress"]
        on_progress(bytes_uploaded=500)
        on_progress(bytes_uploaded=1000)
        await original_side_effect(**kwargs)

    remote_agent.async_upload_backup.side_effect = upload_with_progress

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "backup/subscribe_events"})

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}

    result = await ws_client.receive_json()
    assert result["success"] is True

    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids}
        )
        result = await ws_client.receive_json()
        assert result["event"]["manager_state"] == BackupManagerState.CREATE_BACKUP

        result = await ws_client.receive_json()
        assert result["success"] is True

        await hass.async_block_till_done()

    # Consume intermediate stage events (home_assistant, upload_to_agents)
    result = await ws_client.receive_json()
    assert result["event"]["stage"] == CreateBackupStage.HOME_ASSISTANT

    result = await ws_client.receive_json()
    assert result["event"]["stage"] == CreateBackupStage.UPLOAD_TO_AGENTS

    # Collect all upload progress events until the finishing backup stage event
    progress_events = []
    result = await ws_client.receive_json()
    while "uploaded_bytes" in result["event"]:
        progress_events.append(result["event"])
        result = await ws_client.receive_json()

    # Verify progress events from the remote agent
    # (start and final from manager, 500 from agent)
    remote_progress = [e for e in progress_events if e["agent_id"] == "test.remote"]
    assert len(remote_progress) == 3
    assert remote_progress[0]["uploaded_bytes"] == 0
    assert remote_progress[1]["uploaded_bytes"] == 500
    assert remote_progress[2]["uploaded_bytes"] == remote_progress[2]["total_bytes"]

    # Verify progress events from the local agent (start and final from manager)
    local_progress = [e for e in progress_events if e["agent_id"] == LOCAL_AGENT_ID]
    assert len(local_progress) == 2
    assert local_progress[0]["uploaded_bytes"] == 0
    assert local_progress[1]["uploaded_bytes"] == local_progress[1]["total_bytes"]

    assert result["event"]["stage"] == CreateBackupStage.CLEANING_UP

    result = await ws_client.receive_json()
    assert result["event"]["state"] == CreateBackupState.COMPLETED

    result = await ws_client.receive_json()
    assert result["event"] == {"manager_state": BackupManagerState.IDLE}


async def test_upload_progress_debounced(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    generate_backup_id: MagicMock,
) -> None:
    """Test that rapid upload progress events are debounced.

    Verify that when the on_progress callback is called multiple times during
    the debounce cooldown period, only the latest event is fired.
    """
    agent_ids = ["test.remote"]
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])
    manager = hass.data[DATA_MANAGER]

    remote_agent = mock_agents["test.remote"]

    progress_done = asyncio.Event()
    upload_done = asyncio.Event()

    async def upload_with_progress(**kwargs: Any) -> None:
        """Upload and report progress."""
        on_progress = kwargs["on_progress"]
        # First call fires immediately
        on_progress(bytes_uploaded=100)
        # These two are buffered during cooldown; 1000 should replace 500
        on_progress(bytes_uploaded=500)
        on_progress(bytes_uploaded=1000)
        progress_done.set()
        await upload_done.wait()

    remote_agent.async_upload_backup.side_effect = upload_with_progress

    # Subscribe directly to collect all events
    events: list[Any] = []
    manager.async_subscribe_events(events.append)

    ws_client = await hass_ws_client(hass)

    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": agent_ids}
        )
        result = await ws_client.receive_json()
        assert result["success"] is True

        # Wait for upload to reach the sync point (progress reported, upload paused)
        await progress_done.wait()

        # At this point the debouncer's cooldown timer is pending.
        # The start event (0 bytes) and the first report (100 bytes) fired
        # immediately, 500 and 1000 are buffered.
        remote_events = [
            e
            for e in events
            if isinstance(e, UploadBackupEvent) and e.agent_id == "test.remote"
        ]
        assert len(remote_events) == 2
        assert remote_events[0].uploaded_bytes == 0
        assert remote_events[1].uploaded_bytes == 100

        # Advance time past the cooldown to trigger the debouncer timer.
        # This fires the coalesced event: 500 was replaced by 1000.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))

        remote_events = [
            e
            for e in events
            if isinstance(e, UploadBackupEvent) and e.agent_id == "test.remote"
        ]
        assert len(remote_events) == 3
        assert remote_events[1].uploaded_bytes == 100
        assert remote_events[2].uploaded_bytes == 1000

        # Let the upload finish
        upload_done.set()
        # Fire pending timers so the backup task can complete
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=10), fire_all=True
        )
        await hass.async_block_till_done()

    # Check the final 100% progress event is sent, that is sent for every agent
    remote_events = [
        e
        for e in events
        if isinstance(e, UploadBackupEvent) and e.agent_id == "test.remote"
    ]
    assert len(remote_events) == 4
    assert remote_events[3].uploaded_bytes == remote_events[3].total_bytes


@pytest.mark.usefixtures("generate_backup_id")
async def test_upload_progress_replayed_on_subscribe(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that a new subscriber gets the latest upload progress of each agent."""
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])
    manager = hass.data[DATA_MANAGER]

    progress_done = asyncio.Event()
    upload_done = asyncio.Event()

    async def upload_with_progress(**kwargs: Any) -> None:
        """Report progress and wait until the test lets the upload finish."""
        kwargs["on_progress"](bytes_uploaded=100)
        progress_done.set()
        await upload_done.wait()

    mock_agents["test.remote"].async_upload_backup.side_effect = upload_with_progress

    ws_client = await hass_ws_client(hass)

    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": [LOCAL_AGENT_ID, "test.remote"]}
        )
        result = await ws_client.receive_json()
        assert result["success"] is True
        await progress_done.wait()

        # A client that subscribes during the upload, e.g. after a page reload
        subscriber = await hass_ws_client(hass)
        await subscriber.send_json_auto_id({"type": "backup/subscribe_events"})
        events = []
        while (result := await subscriber.receive_json())["type"] == "event":
            events.append(result["event"])
        assert result["success"] is True

        upload_done.set()
        await hass.async_block_till_done()

    assert events[0] == {
        "manager_state": BackupManagerState.CREATE_BACKUP,
        "reason": None,
        "stage": CreateBackupStage.UPLOAD_TO_AGENTS,
        "state": CreateBackupState.IN_PROGRESS,
    }
    replayed = {event["agent_id"]: event for event in events[1:]}
    assert replayed.keys() == {LOCAL_AGENT_ID, "test.remote"}
    assert replayed["test.remote"]["uploaded_bytes"] == 100
    local_event = replayed[LOCAL_AGENT_ID]
    assert local_event["uploaded_bytes"] == local_event["total_bytes"]

    assert manager.state == BackupManagerState.IDLE
    assert manager.last_upload_events == {}


@pytest.mark.usefixtures("generate_backup_id")
async def test_upload_progress_dropped_after_failed_upload(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that buffered progress of a failed upload is not sent later."""
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])
    manager = hass.data[DATA_MANAGER]

    async def upload_and_fail(**kwargs: Any) -> None:
        """Report progress, buffering the second report, and then fail."""
        on_progress = kwargs["on_progress"]
        on_progress(bytes_uploaded=100)
        on_progress(bytes_uploaded=500)
        raise BackupAgentError("Boom!")

    mock_agents["test.remote"].async_upload_backup.side_effect = upload_and_fail

    ws_client = await hass_ws_client(hass)

    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": ["test.remote"]}
        )
        result = await ws_client.receive_json()
        assert result["success"] is True
        await hass.async_block_till_done()

    assert manager.state == BackupManagerState.IDLE

    events: list[Any] = []
    manager.async_subscribe_events(events.append)
    # Let the debounce cooldown pass
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()

    assert events == []
    assert manager.last_upload_events == {}


@pytest.mark.usefixtures("generate_backup_id")
async def test_failed_upload_closes_stream(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the stream opened by an agent is closed when the upload fails."""
    mock_agents = await setup_backup_integration(hass, remote_agents=["test.remote"])
    streams: list[AsyncIterator[bytes]] = []

    async def upload_and_fail(
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        **kwargs: Any,
    ) -> None:
        """Read the first chunk, then fail."""
        stream = await open_stream()
        streams.append(stream)
        await anext(stream)
        raise BackupAgentError("Boom!")

    mock_agents["test.remote"].async_upload_backup.side_effect = upload_and_fail

    ws_client = await hass_ws_client(hass)

    with patch("pathlib.Path.open", mock_open(read_data=b"test")):
        await ws_client.send_json_auto_id(
            {"type": "backup/generate", "agent_ids": ["test.remote"]}
        )
        result = await ws_client.receive_json()
        assert result["success"] is True
        await hass.async_block_till_done()

    assert len(streams) == 1
    assert inspect.getasyncgenstate(streams[0]) == inspect.AGEN_CLOSED


def _rename_agent_storage(
    agents: dict[str, Any],
    agent_ids: list[str],
    failed_agent_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Return backup storage with a known backup that failed for test.old."""
    return {
        "data": {
            "backups": [
                {
                    "backup_id": "abc123",
                    "failed_addons": [],
                    "failed_agent_ids": failed_agent_ids or ["test.old"],
                    "failed_folders": [],
                }
            ],
            "config": {
                "agents": agents,
                "automatic_backups_configured": True,
                "create_backup": {
                    "agent_ids": agent_ids,
                    "include_addons": None,
                    "include_all_addons": False,
                    "include_database": True,
                    "include_folders": None,
                    "name": None,
                    "password": None,
                },
                "last_attempted_automatic_backup": None,
                "last_completed_automatic_backup": None,
                "last_completed_automatic_backup_size": None,
                "last_attempted_manual_backup": None,
                "last_completed_manual_backup": None,
                "last_completed_manual_backup_size": None,
                "retention": {"copies": None, "days": None},
                "schedule": {
                    "days": [],
                    "recurrence": "never",
                    "state": "never",
                    "time": None,
                },
            },
        },
        "key": DOMAIN,
        "version": store.STORAGE_VERSION,
        "minor_version": store.STORAGE_VERSION_MINOR,
    }


@pytest.mark.parametrize(
    (
        "stored_agents",
        "stored_agent_ids",
        "overwrite_orphaned_settings",
        "expected_agents",
        "expected_agent_ids",
    ),
    [
        pytest.param(
            {
                "test.old": {
                    "protected": False,
                    "retention": {"copies": 3, "days": None},
                }
            },
            ["backup.local", "test.old"],
            False,
            {
                "test.new": {
                    "protected": False,
                    "retention": {"copies": 3, "days": None},
                }
            },
            ["backup.local", "test.new"],
            id="rename",
        ),
        pytest.param(
            {"test.other": {"protected": False, "retention": None}},
            ["test.other"],
            False,
            {"test.other": {"protected": False, "retention": None}},
            ["test.other"],
            id="old_agent_not_configured",
        ),
        pytest.param(
            {"test.new": {"protected": False, "retention": None}},
            ["test.new"],
            False,
            {"test.new": {"protected": False, "retention": None}},
            ["test.new"],
            id="old_agent_not_configured_new_agent_configured",
        ),
        pytest.param(
            {
                "test.old": {
                    "protected": False,
                    "retention": {"copies": 3, "days": None},
                },
                "test.new": {"protected": True, "retention": None},
            },
            ["test.old", "test.new"],
            True,
            {
                "test.new": {
                    "protected": False,
                    "retention": {"copies": 3, "days": None},
                }
            },
            ["test.new"],
            id="overwrite_orphaned_settings",
        ),
        pytest.param(
            {"test.new": {"protected": True, "retention": None}},
            ["test.old"],
            True,
            {},
            ["test.new"],
            id="overwrite_orphaned_settings_old_agent_has_no_settings",
        ),
        pytest.param(
            {
                "test.old": {"protected": False, "retention": None},
                "test.new": {"protected": True, "retention": None},
            },
            ["backup.local", "test.new"],
            True,
            {"test.new": {"protected": False, "retention": None}},
            ["backup.local"],
            id="overwrite_orphaned_settings_old_agent_not_selected",
        ),
        pytest.param(
            {"test.new": {"protected": True, "retention": None}},
            ["test.new"],
            True,
            {},
            [],
            id="overwrite_orphaned_settings_old_agent_not_configured",
        ),
    ],
)
async def test_rename_agent(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    stored_agents: dict[str, Any],
    stored_agent_ids: list[str],
    overwrite_orphaned_settings: bool,
    expected_agents: dict[str, Any],
    expected_agent_ids: list[str],
) -> None:
    """Test renaming an agent updates the backup config and known backups."""
    hass_storage[DOMAIN] = _rename_agent_storage(stored_agents, stored_agent_ids)
    await setup_backup_integration(hass)

    async_get_manager(hass).async_rename_agent(
        "test.old", "test.new", overwrite_orphaned_settings=overwrite_orphaned_settings
    )
    freezer.tick()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    stored_data = hass_storage[DOMAIN]["data"]
    assert stored_data["config"]["agents"] == expected_agents
    assert stored_data["config"]["create_backup"]["agent_ids"] == expected_agent_ids
    assert stored_data["backups"][0]["failed_agent_ids"] == ["test.new"]


@pytest.mark.parametrize(
    ("overwrite_orphaned_settings", "expected_failed_agent_ids"),
    [
        pytest.param(False, ["test.new", "test.other"], id="keep"),
        pytest.param(True, ["test.other"], id="overwrite_orphaned_settings"),
    ],
)
async def test_rename_agent_failed_uploads_of_new_agent(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    overwrite_orphaned_settings: bool,
    expected_failed_agent_ids: list[str],
) -> None:
    """Test failed uploads of the new agent ID are removed when replacing it."""
    hass_storage[DOMAIN] = _rename_agent_storage(
        {}, [], failed_agent_ids=["test.new", "test.other"]
    )
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)

    manager.async_rename_agent(
        "test.old", "test.new", overwrite_orphaned_settings=overwrite_orphaned_settings
    )

    assert (
        manager.known_backups.get("abc123").failed_agent_ids
        == expected_failed_agent_ids
    )


async def test_rename_agent_same_id(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test renaming an agent to its own ID keeps its settings."""
    agents = {"test.old": {"protected": False, "retention": None}}
    hass_storage[DOMAIN] = _rename_agent_storage(agents, ["test.old"])
    await setup_backup_integration(hass)

    async_get_manager(hass).async_rename_agent("test.old", "test.old")
    freezer.tick()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    stored_data = hass_storage[DOMAIN]["data"]
    assert stored_data["config"]["agents"] == agents
    assert stored_data["config"]["create_backup"]["agent_ids"] == ["test.old"]


@pytest.mark.parametrize(
    (
        "stored_agents",
        "stored_agent_ids",
        "remote_agents",
        "overwrite_orphaned_settings",
    ),
    [
        pytest.param(
            {"test.new": {"protected": True, "retention": None}},
            ["test.old"],
            [],
            False,
            id="new_agent_has_settings",
        ),
        pytest.param(
            {},
            ["test.old", "test.new"],
            [],
            False,
            id="new_agent_used_for_automatic_backups",
        ),
        pytest.param({}, ["test.old"], ["test.new"], False, id="new_agent_loaded"),
        pytest.param(
            {},
            ["test.old"],
            ["test.new"],
            True,
            id="new_agent_loaded_overwrite_orphaned_settings",
        ),
        pytest.param(
            {"test.new": {"protected": True, "retention": None}},
            ["test.new"],
            ["test.new"],
            False,
            id="old_agent_not_configured_new_agent_loaded",
        ),
        pytest.param(
            {"test.new": {"protected": True, "retention": None}},
            ["test.new"],
            ["test.new"],
            True,
            id="old_agent_not_configured_new_agent_loaded_overwrite_orphaned_settings",
        ),
    ],
)
async def test_rename_agent_already_exists(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    stored_agents: dict[str, Any],
    stored_agent_ids: list[str],
    remote_agents: list[str],
    overwrite_orphaned_settings: bool,
) -> None:
    """Test renaming an agent to an agent ID that already exists fails."""
    hass_storage[DOMAIN] = _rename_agent_storage(stored_agents, stored_agent_ids)
    await setup_backup_integration(hass, remote_agents=remote_agents)
    manager = async_get_manager(hass)

    with pytest.raises(ValueError, match="Backup agent test.new already exists"):
        manager.async_rename_agent(
            "test.old",
            "test.new",
            overwrite_orphaned_settings=overwrite_orphaned_settings,
        )

    assert manager.config.data.agents.keys() == stored_agents.keys()
    assert manager.config.data.create_backup.agent_ids == stored_agent_ids
    assert manager.known_backups.get("abc123").failed_agent_ids == ["test.old"]


async def test_rename_agent_other_integration(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test renaming an agent to an agent ID of another integration fails."""
    agents = {"test.old": {"protected": False, "retention": None}}
    hass_storage[DOMAIN] = _rename_agent_storage(agents, ["test.old"])
    await setup_backup_integration(hass)
    manager = async_get_manager(hass)

    with pytest.raises(
        ValueError,
        match="Can't rename backup agent test.old to other.old of another integration",
    ):
        manager.async_rename_agent("test.old", "other.old")

    assert manager.config.data.agents.keys() == agents.keys()
    assert manager.config.data.create_backup.agent_ids == ["test.old"]
    assert manager.known_backups.get("abc123").failed_agent_ids == ["test.old"]
