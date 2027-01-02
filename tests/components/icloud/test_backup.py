"""Test the backup platform of the iCloud integration."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable
import io
import threading
from typing import Any
from unittest.mock import patch

from pyicloud.base import PCS_ACCESS_ERROR
from pyicloud.exceptions import (
    PyiCloud2FARequiredException,
    PyiCloudAPIResponseException,
    PyiCloudUploadSizeException,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MagicMock,
    WebSocketGenerator,
)
from requests import Response
from requests.exceptions import ConnectionError as RequestsConnectionError

from homeassistant.components.backup import DOMAIN as BACKUP_DOMAIN, AgentBackup
from homeassistant.components.icloud.backup import (
    BACKUP_FOLDER,
    async_register_backup_agents_listener,
)
from homeassistant.components.icloud.const import DATA_BACKUP_AGENT_LISTENERS, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.helpers.json import json_bytes
from homeassistant.setup import async_setup_component

from tests.components.backup.common import collect_upload_events, upload_backup_via_http

BACKUP_DATA = b"backup data"
BACKUP_METADATA: dict[str, Any] = {
    "addons": [],
    "backup_id": "23e64aec",
    "date": "2025-02-10T17:47:22.727189+01:00",
    "database_included": True,
    "extra_metadata": {},
    "folders": [],
    "homeassistant_included": True,
    "homeassistant_version": "2025.2.1",
    "name": "Automatic backup 2025.2.1",
    "protected": False,
    "size": len(BACKUP_DATA),
}
BACKUP_BASE_NAME = "Automatic_backup_2025.2.1_2025-02-10_17.47_22727189"
ARCHIVE_NAME = f"{BACKUP_BASE_NAME}.tar"
METADATA_NAME = f"{BACKUP_BASE_NAME}.metadata.json"
UPLOAD_TOKEN = "0a1b2c3d"
UPLOADED_ARCHIVE_NAME = f"{BACKUP_BASE_NAME}_{UPLOAD_TOKEN}.tar"
UPLOADED_METADATA_NAME = f"{BACKUP_BASE_NAME}_{UPLOAD_TOKEN}.metadata.json"


class MockDriveNode:
    """In-memory stand-in for a node of pyicloud's Drive service."""

    def __init__(
        self,
        name: str,
        *,
        content: bytes | None = None,
        parent: MockDriveNode | None = None,
    ) -> None:
        """Initialize a file if it has content, a folder otherwise."""
        self.name = name
        self.type = "folder" if content is None else "file"
        self.content = content
        self.parent = parent
        self.children: list[MockDriveNode] = []
        self.listings = 0
        self.error: Exception | None = None
        self.progress: tuple[int, ...] = ()
        self.status_code = 200
        self.failing_upload = 0
        self.failing_listing = 0
        self.uploads = 0
        self.listing_started = threading.Event()
        self.listing_released = threading.Event()
        self.listing_released.set()
        self.upload_read = threading.Event()
        self.upload_released = threading.Event()
        self.upload_released.set()
        self.response: Response | None = None

    def _raise_error(self) -> None:
        """Fail like a request to iCloud."""
        if self.error is not None:
            raise self.error

    def add(self, name: str, content: bytes | None = None) -> MockDriveNode:
        """Add a child."""
        node = MockDriveNode(name, content=content, parent=self)
        self.children.append(node)
        return node

    def names(self) -> list[str]:
        """Return the names of the children."""
        return sorted(node.name for node in self.children)

    def get_children(self, force: bool = False) -> list[MockDriveNode]:
        """List the children."""
        self._raise_error()
        self.listings += 1
        if self.listings == self.failing_listing:
            raise RequestsConnectionError
        children = list(self.children)
        self.listing_started.set()
        self.listing_released.wait()
        return children

    def mkdir(self, folder: str) -> None:
        """Create a folder."""
        self.add(folder)

    def open(self, **kwargs: Any) -> Response:
        """Download a file."""
        self._raise_error()
        self.response = response = Response()
        response.status_code = self.status_code
        response.raw = io.BytesIO(self.content)
        return response

    def delete(self) -> None:
        """Delete a file."""
        self._raise_error()
        assert self.parent is not None
        self.parent.children.remove(self)

    def upload_stream(
        self,
        stream: Any,
        name: str,
        size: int,
        *,
        on_progress: Callable[[int], None] | None = None,
        timeout: Any = None,
    ) -> None:
        """Upload a file, as pyicloud does only if the source has the given size."""
        self._raise_error()
        content = bytearray()
        while chunk := stream.read(4):
            content += chunk
        self.uploads += 1
        self.upload_read.set()
        self.upload_released.wait()
        if len(content) != size:
            raise PyiCloudUploadSizeException("Size differs")
        if self.uploads == self.failing_upload:
            # The file can exist although the request failed
            self.add(name, bytes(content))
            raise RequestsConnectionError
        if on_progress is not None:
            for progress in self.progress:
                on_progress(progress)
        self.add(name, bytes(content))


@pytest.fixture
def drive_root(icloud_service: MagicMock) -> MockDriveNode:
    """Mock an iCloud Drive that does not have a backup folder yet."""
    root = MockDriveNode("root")
    root.add("Documents")
    root.add(BACKUP_FOLDER, b"a file with the name of the folder")
    icloud_service.drive.root = root
    return root


@pytest.fixture
def backup_folder(drive_root: MockDriveNode) -> MockDriveNode:
    """Mock a backup folder with one backup."""
    folder = drive_root.add(BACKUP_FOLDER)
    folder.add(ARCHIVE_NAME, BACKUP_DATA)
    folder.add(METADATA_NAME, json_bytes(BACKUP_METADATA))
    return folder


@pytest.fixture
def agent_id(devices_config_entry: MockConfigEntry) -> str:
    """Return the ID of the backup agent of the account."""
    return f"{DOMAIN}.{devices_config_entry.entry_id}"


@pytest.fixture(autouse=True)
async def setup_backup_integration(
    hass: HomeAssistant,
    devices_config_entry: MockConfigEntry,
    drive_root: MockDriveNode,
) -> AsyncGenerator[None]:
    """Set up the backup integration and an iCloud account without entities."""
    with (
        patch("homeassistant.components.backup.is_hassio", return_value=False),
        patch("homeassistant.components.backup.store.STORE_DELAY_SAVE", 0),
        patch("homeassistant.components.icloud.PLATFORMS", []),
        patch(
            "homeassistant.components.icloud.backup.secrets.token_hex",
            return_value=UPLOAD_TOKEN,
        ),
    ):
        assert await async_setup_component(hass, BACKUP_DOMAIN, {})
        devices_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(devices_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        yield


async def _async_backup_info(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> dict[str, Any]:
    """Return the backups and agent errors the backup manager reports."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "backup/info"})
    response = await client.receive_json()
    assert response["success"]
    return response["result"]


async def _async_delete_backup(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> dict[str, Any]:
    """Delete the backup and return the agent errors."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "backup/delete", "backup_id": BACKUP_METADATA["backup_id"]}
    )
    response = await client.receive_json()
    assert response["success"]
    return response["result"]["agent_errors"]


async def test_agents_info(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    devices_config_entry: MockConfigEntry,
    agent_id: str,
) -> None:
    """Test backup agent info, following config entry unload and setup."""
    client = await hass_ws_client(hass)
    local_agent = {"agent_id": "backup.local", "name": "local"}
    icloud_agent = {"agent_id": agent_id, "name": devices_config_entry.title}

    await client.send_json_auto_id({"type": "backup/agents/info"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"agents": [local_agent, icloud_agent]}

    await hass.config_entries.async_unload(devices_config_entry.entry_id)
    await hass.async_block_till_done()

    await client.send_json_auto_id({"type": "backup/agents/info"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"agents": [local_agent]}


async def test_listeners_get_cleaned_up(hass: HomeAssistant) -> None:
    """Test the last listener removes the list of listeners."""
    listener = MagicMock()
    remove_listener = async_register_backup_agents_listener(hass, listener=listener)

    hass.data[DATA_BACKUP_AGENT_LISTENERS] = [listener]
    remove_listener()

    assert DATA_BACKUP_AGENT_LISTENERS not in hass.data


async def test_agents_list_backups(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
) -> None:
    """Test only complete backups with valid metadata are listed."""
    backup_folder.add("unfinished.tar", b"upload that did not finish")
    backup_folder.add("deleted.metadata.json", json_bytes(BACKUP_METADATA | {"x": 1}))
    backup_folder.add("invalid.tar", b"")
    backup_folder.add("invalid.metadata.json", b"{}")
    backup_folder.add("notes.txt", b"")
    backup_folder.add("folder.metadata.json")

    result = await _async_backup_info(hass, hass_ws_client)

    assert result["agent_errors"] == {}
    assert result["backups"] == [
        {
            "addons": [],
            "agents": {agent_id: {"protected": False, "size": len(BACKUP_DATA)}},
            "backup_id": "23e64aec",
            "database_included": True,
            "date": "2025-02-10T17:47:22.727189+01:00",
            "extra_metadata": {},
            "failed_addons": [],
            "failed_agent_ids": [],
            "failed_folders": [],
            "folders": [],
            "homeassistant_included": True,
            "homeassistant_version": "2025.2.1",
            "name": "Automatic backup 2025.2.1",
            "with_automatic_settings": None,
        }
    ]


async def test_agents_list_backups_without_folder(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, drive_root: MockDriveNode
) -> None:
    """Test listing does not create the folder."""
    result = await _async_backup_info(hass, hass_ws_client)

    assert result["agent_errors"] == {}
    assert result["backups"] == []
    assert [node.type for node in drive_root.children] == ["folder", "file"]


async def test_agents_list_backups_is_cached(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
) -> None:
    """Test the folder is not read for every request, nor after a delete."""
    client = await hass_ws_client(hass)
    for _ in range(2):
        await client.send_json_auto_id(
            {"type": "backup/details", "backup_id": BACKUP_METADATA["backup_id"]}
        )
        response = await client.receive_json()
        assert response["result"]["backup"]["backup_id"] == "23e64aec"
    assert backup_folder.listings == 1

    assert await _async_delete_backup(hass, hass_ws_client) == {}
    listings = backup_folder.listings

    await client.send_json_auto_id(
        {"type": "backup/details", "backup_id": BACKUP_METADATA["backup_id"]}
    )
    response = await client.receive_json()
    assert response["result"]["backup"] is None
    assert backup_folder.listings == listings == 1


async def test_agents_upload(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    drive_root: MockDriveNode,
    agent_id: str,
) -> None:
    """Test the first upload creates the folder and both files."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA)

    resp = await upload_backup_via_http(
        await hass_client(), agent_id, test_backup, (b"backup ", b"data")
    )

    assert resp.status == 201
    folder = drive_root.children[-1]
    assert (folder.name, folder.type) == (BACKUP_FOLDER, "folder")
    assert {node.name: node.content for node in folder.children} == {
        UPLOADED_ARCHIVE_NAME: BACKUP_DATA,
        UPLOADED_METADATA_NAME: json_bytes(BACKUP_METADATA),
    }
    result = await _async_backup_info(hass, hass_ws_client)
    assert [backup["backup_id"] for backup in result["backups"]] == ["23e64aec"]


async def test_agents_upload_replaces_existing_backup(
    hass_client: ClientSessionGenerator, backup_folder: MockDriveNode, agent_id: str
) -> None:
    """Test the files of an earlier upload are deleted once the new one is complete."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA)

    resp = await upload_backup_via_http(
        await hass_client(), agent_id, test_backup, (BACKUP_DATA,)
    )

    assert resp.status == 201
    assert backup_folder.names() == [UPLOADED_METADATA_NAME, UPLOADED_ARCHIVE_NAME]


@pytest.mark.parametrize(
    ("failing_upload", "chunks"),
    [
        pytest.param(0, (b"short",), id="archive"),
        pytest.param(2, (BACKUP_DATA,), id="metadata"),
    ],
)
async def test_agents_failed_upload_keeps_existing_backup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
    caplog: pytest.LogCaptureFixture,
    failing_upload: int,
    chunks: tuple[bytes, ...],
) -> None:
    """Test a failed upload leaves no file behind and keeps the earlier upload."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA)
    backup_folder.failing_upload = failing_upload

    resp = await upload_backup_via_http(
        await hass_client(), agent_id, test_backup, chunks
    )

    assert resp.status == 201
    assert "Backup operation failed" in caplog.text
    await hass.async_block_till_done(wait_background_tasks=True)
    assert backup_folder.names() == [METADATA_NAME, ARCHIVE_NAME]
    result = await _async_backup_info(hass, hass_ws_client)
    assert [backup["backup_id"] for backup in result["backups"]] == ["23e64aec"]


async def test_agents_failed_upload_that_cannot_be_removed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the upload error is reported if the cleanup fails as well."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA)
    backup_folder.failing_upload = 2
    backup_folder.failing_listing = 2

    resp = await upload_backup_via_http(
        await hass_client(), agent_id, test_backup, (BACKUP_DATA,)
    )

    assert resp.status == 201
    assert "Backup operation failed" in caplog.text
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Could not remove the incomplete upload" in caplog.text
    assert UPLOADED_ARCHIVE_NAME in backup_folder.names()


async def test_agents_cancelled_upload_is_removed_after_it_ended(
    hass: HomeAssistant,
    devices_config_entry: MockConfigEntry,
    backup_folder: MockDriveNode,
) -> None:
    """Test the files of a cancelled upload are removed once it can add no more."""

    async def open_stream() -> AsyncIterator[bytes]:
        async def stream() -> AsyncIterator[bytes]:
            yield BACKUP_DATA

        return stream()

    agent = devices_config_entry.runtime_data.backup_agent
    backup_folder.upload_released.clear()
    task = hass.async_create_task(
        agent.async_upload_backup(
            open_stream=open_stream,
            backup=AgentBackup.from_dict(BACKUP_METADATA),
            on_progress=lambda **kwargs: None,
        )
    )
    await hass.async_add_executor_job(backup_folder.upload_read.wait)
    listings = backup_folder.listings

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)
    cleanup_listings = backup_folder.listings - listings

    backup_folder.upload_released.set()
    assert cleanup_listings == 0
    await hass.async_block_till_done(wait_background_tasks=True)
    assert backup_folder.names() == [METADATA_NAME, ARCHIVE_NAME]


async def test_agents_upload_ending_during_a_listing(
    hass: HomeAssistant,
    devices_config_entry: MockConfigEntry,
    backup_folder: MockDriveNode,
) -> None:
    """Test a listing that an upload overtook is not kept in the cache."""

    async def open_stream() -> AsyncIterator[bytes]:
        async def stream() -> AsyncIterator[bytes]:
            yield BACKUP_DATA

        return stream()

    agent = devices_config_entry.runtime_data.backup_agent
    now = 0.0
    with patch("homeassistant.components.icloud.backup.monotonic", lambda: now):
        backup_folder.upload_released.clear()
        upload = hass.async_create_task(
            agent.async_upload_backup(
                open_stream=open_stream,
                backup=AgentBackup.from_dict(BACKUP_METADATA | {"backup_id": "new"}),
                on_progress=lambda **kwargs: None,
            )
        )
        await hass.async_add_executor_job(backup_folder.upload_read.wait)

        # The listing of the upload's preparation has expired
        now = 1000.0
        backup_folder.listing_started.clear()
        backup_folder.listing_released.clear()
        listing = hass.async_create_task(agent.async_list_backups())
        await hass.async_add_executor_job(backup_folder.listing_started.wait)

        backup_folder.upload_released.set()
        await upload
        backup_folder.listing_released.set()
        assert [backup.backup_id for backup in await listing] == ["23e64aec"]

        backups = await agent.async_list_backups()
    assert sorted(backup.backup_id for backup in backups) == ["23e64aec", "new"]


async def test_agents_upload_does_not_share_file_names(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
) -> None:
    """Test backups whose names only differ in replaced characters are both kept."""
    backup_folder.children.clear()
    client = await hass_client()
    backups = [
        AgentBackup.from_dict(BACKUP_METADATA | {"backup_id": backup_id, "name": name})
        for backup_id, name in (
            ("first", "Office:Nightly"),
            ("second", "Office_Nightly"),
        )
    ]

    with patch(
        "homeassistant.components.icloud.backup.secrets.token_hex",
        side_effect=["00000001", "00000002"],
    ):
        resp = await upload_backup_via_http(
            client, agent_id, backups[0], (BACKUP_DATA,)
        )
        assert resp.status == 201
        resp = await upload_backup_via_http(
            client, agent_id, backups[1], (BACKUP_DATA,)
        )
        assert resp.status == 201

    assert len(backup_folder.children) == 4
    result = await _async_backup_info(hass, hass_ws_client)
    assert {backup["backup_id"] for backup in result["backups"]} == {"first", "second"}


async def test_agents_upload_sanitizes_file_names(
    hass_client: ClientSessionGenerator, backup_folder: MockDriveNode, agent_id: str
) -> None:
    """Test characters iCloud Drive does not keep in a name are replaced."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA | {"name": "Before 1/2: now"})

    resp = await upload_backup_via_http(
        await hass_client(), agent_id, test_backup, (BACKUP_DATA,)
    )

    assert resp.status == 201
    assert (
        f"Before_1_2__now_2025-02-10_17.47_22727189_{UPLOAD_TOKEN}.tar"
        in backup_folder.names()
    )


@pytest.mark.usefixtures("freezer")
async def test_agents_upload_emits_progress_events(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
) -> None:
    """Test the progress pyicloud reports in the executor reaches the manager."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA)
    backup_folder.progress = (4,)

    with collect_upload_events(hass, agent_id) as events:
        resp = await upload_backup_via_http(
            await hass_client(), agent_id, test_backup, (BACKUP_DATA,)
        )

    assert resp.status == 201
    assert [event.uploaded_bytes for event in events] == [0, 4, test_backup.size]


async def test_agents_download(
    hass_client: ClientSessionGenerator, backup_folder: MockDriveNode, agent_id: str
) -> None:
    """Test agent download backup."""
    client = await hass_client()

    resp = await client.get(
        f"/api/backup/download/{BACKUP_METADATA['backup_id']}?agent_id={agent_id}"
    )

    assert resp.status == 200
    assert await resp.content.read() == BACKUP_DATA


async def test_agents_download_not_found(
    hass_client: ClientSessionGenerator, backup_folder: MockDriveNode, agent_id: str
) -> None:
    """Test downloading a backup that does not exist."""
    client = await hass_client()

    resp = await client.get(f"/api/backup/download/missing?agent_id={agent_id}")

    assert resp.status == 404


async def test_agents_download_rejected(
    hass_client: ClientSessionGenerator, backup_folder: MockDriveNode, agent_id: str
) -> None:
    """Test a download iCloud answers with an error is not streamed."""
    client = await hass_client()
    archive = backup_folder.children[0]
    archive.status_code = 503

    resp = await client.get(
        f"/api/backup/download/{BACKUP_METADATA['backup_id']}?agent_id={agent_id}"
    )

    assert resp.status != 200
    assert archive.response is not None
    assert archive.response.raw.closed


async def test_agents_delete(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
) -> None:
    """Test agent delete backup."""
    backup_folder.add("other.tar", b"")

    assert await _async_delete_backup(hass, hass_ws_client) == {}
    assert backup_folder.names() == ["other.tar"]


async def test_agents_delete_removes_every_copy(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
) -> None:
    """Test a backup whose replaced upload was left behind is deleted entirely."""
    backup_folder.add(UPLOADED_ARCHIVE_NAME, BACKUP_DATA)
    backup_folder.add(UPLOADED_METADATA_NAME, json_bytes(BACKUP_METADATA))

    result = await _async_backup_info(hass, hass_ws_client)
    assert [backup["backup_id"] for backup in result["backups"]] == ["23e64aec"]

    assert await _async_delete_backup(hass, hass_ws_client) == {}
    assert backup_folder.names() == []


async def test_agents_delete_not_found(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, drive_root: MockDriveNode
) -> None:
    """Test deleting a backup that is not in iCloud Drive is not an error."""
    assert await _async_delete_backup(hass, hass_ws_client) == {}


@pytest.mark.parametrize(
    ("error", "message", "reauth_flows", "has_session", "requires_code"),
    [
        (
            PyiCloudAPIResponseException("Gone", 503),
            "Backup operation failed",
            0,
            True,
            False,
        ),
        (RequestsConnectionError(), "Backup operation failed", 0, True, False),
        (KeyError("items"), "Backup operation failed", 0, True, False),
        (
            PyiCloudAPIResponseException("Expired", 421),
            "Authentication with the backup location failed",
            1,
            False,
            False,
        ),
        (
            PyiCloud2FARequiredException("user", Response()),
            "Authentication with the backup location failed",
            1,
            True,
            True,
        ),
    ],
)
async def test_agents_errors(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    devices_config_entry: MockConfigEntry,
    backup_folder: MockDriveNode,
    agent_id: str,
    error: Exception,
    message: str,
    reauth_flows: int,
    has_session: bool,
    requires_code: bool,
) -> None:
    """Test errors of iCloud are reported, and a rejected session starts a reauth."""
    backup_folder.error = error

    result = await _async_backup_info(hass, hass_ws_client)
    assert result["backups"] == []
    assert message in result["agent_errors"][agent_id]

    assert message in (await _async_delete_backup(hass, hass_ws_client))[agent_id]
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [
        SOURCE_REAUTH
    ] * reauth_flows
    account = devices_config_entry.runtime_data
    assert (account.api is not None) is has_session
    assert account.requires_verification_code is requires_code


async def test_agents_denied_consent_is_not_requested_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
) -> None:
    """Test iCloud Drive is left alone once access to it was denied."""
    backup_folder.error = PyiCloudAPIResponseException(PCS_ACCESS_ERROR)
    result = await _async_backup_info(hass, hass_ws_client)
    assert result["agent_errors"] == {agent_id: "Backup operation failed"}

    # The backup manager asks for the agents again when any account changes
    for listener in hass.data[DATA_BACKUP_AGENT_LISTENERS]:
        listener()
    await hass.async_block_till_done()

    backup_folder.error = None
    result = await _async_backup_info(hass, hass_ws_client)
    assert result["agent_errors"] == {agent_id: "Backup operation failed"}
    assert backup_folder.listings == 0


async def test_agents_delete_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
) -> None:
    """Test the folder is read again after a delete that failed."""
    backup_folder.children[0].error = RequestsConnectionError()

    assert await _async_delete_backup(hass, hass_ws_client) == {
        agent_id: "Backup operation failed"
    }
    assert backup_folder.listings == 1
    assert backup_folder.names() == [METADATA_NAME, ARCHIVE_NAME]

    result = await _async_backup_info(hass, hass_ws_client)
    assert [backup["backup_id"] for backup in result["backups"]] == ["23e64aec"]
    assert backup_folder.listings == 2


async def test_agents_timeout(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    backup_folder: MockDriveNode,
    agent_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test operations pyicloud has no timeout for do not block forever."""
    release = threading.Event()

    def _hang(force: bool = False) -> list[MockDriveNode]:
        release.wait(5)
        return []

    test_backup = AgentBackup.from_dict(BACKUP_METADATA)
    with (
        patch.object(backup_folder, "get_children", _hang),
        patch("homeassistant.components.icloud.backup.OPERATION_TIMEOUT", 0.01),
    ):
        result = await _async_backup_info(hass, hass_ws_client)
        assert result["agent_errors"] == {agent_id: "Backup operation timed out"}
        assert await _async_delete_backup(hass, hass_ws_client) == {
            agent_id: "Backup operation timed out"
        }
        resp = await upload_backup_via_http(
            await hass_client(), agent_id, test_backup, (BACKUP_DATA,)
        )
        assert resp.status == 201
        assert "Backup operation timed out" in caplog.text
    release.set()
    assert len(backup_folder.children) == 2


async def test_agents_error_without_session(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    devices_config_entry: MockConfigEntry,
    agent_id: str,
) -> None:
    """Test an account waiting for a new login fails with an authentication error."""
    devices_config_entry.runtime_data.api = None

    result = await _async_backup_info(hass, hass_ws_client)

    assert (
        "Authentication with the backup location failed"
        in result["agent_errors"][agent_id]
    )


async def test_agents_upload_fails_if_folder_is_not_created(
    hass_client: ClientSessionGenerator,
    drive_root: MockDriveNode,
    agent_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an upload fails if iCloud does not list the folder it created."""
    test_backup = AgentBackup.from_dict(BACKUP_METADATA)

    with patch.object(MockDriveNode, "mkdir"):
        resp = await upload_backup_via_http(
            await hass_client(), agent_id, test_backup, (BACKUP_DATA,)
        )

    assert resp.status == 201
    assert "Backup operation failed" in caplog.text
    assert len(drive_root.children) == 2
