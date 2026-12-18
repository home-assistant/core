"""Tests for the Backup integration's utility functions."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
import dataclasses
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import tarfile
import threading
from typing import Any
from unittest.mock import Mock, patch

import nacl.bindings.crypto_secretstream as nss
import pytest
from pytest_homeassistant.common import get_fixture_path
import securetar

from homeassistant.components.backup import DOMAIN, AddonInfo, AgentBackup, Folder
from homeassistant.components.backup.const import SECURETAR_CREATE_VERSION
from homeassistant.components.backup.models import InvalidBackupFilename
from homeassistant.components.backup.util import (
    DecryptedBackupStreamer,
    EncryptedBackupStreamer,
    decrypt_backup,
    encrypt_backup,
    read_backup,
    receive_file,
    suggested_filename,
    validate_password,
)
from homeassistant.core import HomeAssistant


def _deterministic_init_push(
    state: nss.crypto_secretstream_xchacha20poly1305_state, key: bytes
) -> bytes:
    """Replace init_push with init_pull + deterministic header from os.urandom.

    libsodium's init_push generates random bytes internally, bypassing os.urandom.
    This replacement generates the header via os.urandom (which can be patched for
    deterministic tests) and uses init_pull to correctly initialize the state.
    """
    header = os.urandom(nss.crypto_secretstream_xchacha20poly1305_HEADERBYTES)
    nss.crypto_secretstream_xchacha20poly1305_init_pull(state, header, key)
    return header


def _make_deterministic_urandom() -> callable:
    """Create a deterministic os.urandom replacement."""
    call_idx = 0

    def deterministic_urandom(n: int) -> bytes:
        nonlocal call_idx
        call_idx += 1
        return hashlib.sha256(f"deterministic-{call_idx}".encode()).digest()[:n]

    return deterministic_urandom


@pytest.mark.parametrize(
    ("backup_json_content", "expected_backup"),
    [
        (
            b'{"compressed":true,"date":"2024-12-02T07:23:58.261875-05:00","homeassistant":'
            b'{"exclude_database":true,"version":"2024.12.0.dev0"},"name":"test",'
            b'"protected":true,"slug":"455645fe","type":"partial","version":2}',
            AgentBackup(
                addons=[],
                backup_id="455645fe",
                date="2024-12-02T07:23:58.261875-05:00",
                database_included=False,
                extra_metadata={},
                folders=[],
                homeassistant_included=True,
                homeassistant_version="2024.12.0.dev0",
                name="test",
                protected=True,
                size=1234,
            ),
        ),
        (
            b'{"slug":"d4b8fdc6","version":2,"name":"Core 2025.1.0.dev0",'
            b'"date":"2024-12-20T11:27:51.119062+00:00","type":"partial",'
            b'"supervisor_version":"2024.12.1.dev1803",'
            b'"extra":{"instance_id":"6b453733d2d74d2a9ae432ff2fbaaa64",'
            b'"with_automatic_settings":false},"homeassistant":'
            b'{"version":"2025.1.0.dev202412200230","exclude_database":false,"size":0.0},'
            b'"compressed":true,"protected":true,"repositories":['
            b'"https://github.com/home-assistant/hassio-addons-development","local",'
            b'"https://github.com/esphome/home-assistant-addon","core",'
            b'"https://github.com/music-assistant/home-assistant-addon",'
            b'"https://github.com/hassio-addons/repository"],"crypto":"aes128",'
            b'"folders":["share","media"],"addons":[{"slug":"core_configurator",'
            b'"name":"File editor","version":"5.5.0","size":0.0},'
            b'{"slug":"ae6e943c_remote_api","name":"Remote API proxy",'
            b'"version":"1.3.0","size":0.0}],"docker":{"registries":{}}}',
            AgentBackup(
                addons=[
                    AddonInfo(
                        name="File editor",
                        slug="core_configurator",
                        version="5.5.0",
                    ),
                    AddonInfo(
                        name="Remote API proxy",
                        slug="ae6e943c_remote_api",
                        version="1.3.0",
                    ),
                ],
                backup_id="d4b8fdc6",
                date="2024-12-20T11:27:51.119062+00:00",
                database_included=True,
                extra_metadata={
                    "instance_id": "6b453733d2d74d2a9ae432ff2fbaaa64",
                    "with_automatic_settings": False,
                },
                folders=[Folder.SHARE, Folder.MEDIA],
                homeassistant_included=True,
                homeassistant_version="2025.1.0.dev202412200230",
                name="Core 2025.1.0.dev0",
                protected=True,
                size=1234,
            ),
        ),
        # Check the backup_request_date is used as date if present
        (
            b'{"compressed":true,"date":"2024-12-01T00:00:00.000000-00:00","homeassistant":'
            b'{"exclude_database":true,"version":"2024.12.0.dev0"},"name":"test",'
            b'"extra":{"supervisor.backup_request_date":"2025-12-01T00:00:00.000000-00:00"},'
            b'"protected":true,"slug":"455645fe","type":"partial","version":2}',
            AgentBackup(
                addons=[],
                backup_id="455645fe",
                date="2025-12-01T00:00:00.000000-00:00",
                database_included=False,
                extra_metadata={
                    "supervisor.backup_request_date": "2025-12-01T00:00:00.000000-00:00"
                },
                folders=[],
                homeassistant_included=True,
                homeassistant_version="2024.12.0.dev0",
                name="test",
                protected=True,
                size=1234,
            ),
        ),
        (
            b'{"compressed":true,"date":"2024-12-02T07:23:58.261875-05:00","homeassistant":'
            b'{"exclude_database":true,"version":"2024.12.0.dev0"},"name":"test",'
            b'"folders":["share","addons/local","ssl"],'
            b'"protected":true,"slug":"455645fe","type":"partial","version":2}',
            AgentBackup(
                addons=[],
                backup_id="455645fe",
                date="2024-12-02T07:23:58.261875-05:00",
                database_included=False,
                extra_metadata={},
                folders=[Folder.SHARE, Folder.ADDONS, Folder.SSL],
                homeassistant_included=True,
                homeassistant_version="2024.12.0.dev0",
                name="test",
                protected=True,
                size=1234,
            ),
        ),
        (
            b'{"compressed":true,"date":"2024-12-02T07:23:58.261875-05:00","homeassistant":'
            b'{"exclude_database":true,"version":"2024.12.0.dev0"},"name":"test",'
            b'"folders":["share","apps/local","ssl"],'
            b'"protected":true,"slug":"455645fe","type":"partial","version":2}',
            AgentBackup(
                addons=[],
                backup_id="455645fe",
                date="2024-12-02T07:23:58.261875-05:00",
                database_included=False,
                extra_metadata={},
                folders=[Folder.SHARE, Folder.ADDONS, Folder.SSL],
                homeassistant_included=True,
                homeassistant_version="2024.12.0.dev0",
                name="test",
                protected=True,
                size=1234,
            ),
        ),
    ],
    ids=[
        "no addons and no metadata",
        "with addons and metadata",
        "only metadata",
        "local add-ons folder, old name",
        "local add-ons folder, new name",
    ],
)
def test_read_backup(backup_json_content: bytes, expected_backup: AgentBackup) -> None:
    """Test reading a backup."""
    mock_path = Mock()
    mock_path.stat.return_value.st_size = 1234

    with patch("homeassistant.components.backup.util.tarfile.open") as mock_open_tar:
        tar_ctx = mock_open_tar.return_value.__enter__.return_value
        tar_ctx.extractfile.return_value.read.return_value = backup_json_content
        backup = read_backup(mock_path)
        assert backup == expected_backup


@pytest.mark.parametrize(
    "name",
    [
        "/absolute/path",
        "../parent",
        "with/slash",
        "with\\backslash",
        "C:\\drive\\path",
        "",
        ".",
        "..",
    ],
)
def test_read_backup_rejects_unsafe_name(name: str) -> None:
    """Test that read_backup rejects names that could escape the backup directory."""
    backup_json_content = (
        b'{"compressed":true,"date":"2024-12-02T07:23:58.261875-05:00","homeassistant":'
        b'{"exclude_database":true,"version":"2024.12.0.dev0"},"name":"'
        + name.encode().replace(b"\\", b"\\\\")
        + b'","protected":true,"slug":"455645fe","type":"partial","version":2}'
    )
    mock_path = Mock()
    mock_path.stat.return_value.st_size = 1234

    with patch("homeassistant.components.backup.util.tarfile.open") as mock_open_tar:
        tar_ctx = mock_open_tar.return_value.__enter__.return_value
        tar_ctx.extractfile.return_value.read.return_value = backup_json_content
        with pytest.raises(InvalidBackupFilename):
            read_backup(mock_path)


@pytest.mark.parametrize(
    ("backup", "password", "validation_result", "expected_messages"),
    [
        # Backup not protected, no password provided -> validation passes
        (Path("backup_compressed.tar"), None, True, []),
        (Path("backup_uncompressed.tar"), None, True, []),
        # Backup not protected, password provided -> validation fails
        (Path("backup_compressed.tar"), "hunter2", False, ["Invalid password"]),
        (Path("backup_uncompressed.tar"), "hunter2", False, ["Invalid password"]),
        # Backup protected, correct password provided -> validation passes
        (Path("backup_compressed_protected_v2.tar"), "hunter2", True, []),
        (Path("backup_uncompressed_protected_v2.tar"), "hunter2", True, []),
        (Path("backup_compressed_protected_v3.tar"), "hunter2", True, []),
        (Path("backup_uncompressed_protected_v3.tar"), "hunter2", True, []),
        # Backup protected, no password provided -> validation fails
        (Path("backup_compressed_protected_v2.tar"), None, False, ["Invalid password"]),
        (
            Path("backup_uncompressed_protected_v2.tar"),
            None,
            False,
            ["Invalid password"],
        ),
        (Path("backup_compressed_protected_v3.tar"), None, False, ["Invalid password"]),
        (
            Path("backup_uncompressed_protected_v3.tar"),
            None,
            False,
            ["Invalid password"],
        ),
        # Backup protected, wrong password provided -> validation fails
        (
            Path("backup_compressed_protected_v2.tar"),
            "wrong_password",
            False,
            ["Invalid password"],
        ),
        (
            Path("backup_uncompressed_protected_v2.tar"),
            "wrong_password",
            False,
            ["Invalid password"],
        ),
        (
            Path("backup_compressed_protected_v3.tar"),
            "wrong_password",
            False,
            ["Invalid password"],
        ),
        (
            Path("backup_uncompressed_protected_v3.tar"),
            "wrong_password",
            False,
            ["Invalid password"],
        ),
    ],
)
def test_validate_password(
    password: str | None,
    backup: Path,
    validation_result: bool,
    expected_messages: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test validating a password."""
    test_backups = get_fixture_path("test_backups", DOMAIN)

    assert validate_password(test_backups / backup, password) == validation_result
    for message in expected_messages:
        assert message in caplog.text
    assert "Unexpected error validating password" not in caplog.text


@pytest.mark.parametrize("password", [None, "hunter2"])
@pytest.mark.parametrize(
    ("secure_tar_side_effect", "expected_message"),
    [
        (tarfile.ReadError, "Invalid password"),
        (securetar.SecureTarReadError, "Invalid password"),
        (Exception, "Unexpected error validating password"),
    ],
)
def test_validate_password_with_error(
    password: str | None,
    secure_tar_side_effect: type[Exception],
    expected_message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test validating a password."""
    mock_path = Mock()

    with (
        patch("securetar.tarfile.open"),
        patch(
            "homeassistant.components.backup.util.SecureTarFile",
        ) as mock_secure_tar,
    ):
        mock_secure_tar.return_value.__enter__.side_effect = secure_tar_side_effect
        assert validate_password(mock_path, password) is False

    assert expected_message in caplog.text


def test_validate_password_no_homeassistant(caplog: pytest.LogCaptureFixture) -> None:
    """Test validating a password."""
    mock_path = Mock()

    with (
        patch("securetar.tarfile.open") as mock_open_tar,
    ):
        mock_open_tar.return_value.extractfile.side_effect = KeyError
        assert validate_password(mock_path, "hunter2") is False

    assert "No homeassistant.tar or homeassistant.tar.gz found" in caplog.text


@pytest.fixture
def local_addons_backup() -> AgentBackup:
    """Return metadata for a backup of local add-ons and the share folder."""
    return AgentBackup(
        addons=[],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[Folder.ADDONS, Folder.SHARE],
        homeassistant_included=False,
        homeassistant_version=None,
        name="test",
        protected=False,
        size=0,
    )


@pytest.fixture(params=["addons_local.tar", "apps_local.tar", "apps_local.tar.gz"])
def local_addons_name(request: pytest.FixtureRequest) -> str:
    """Return the inner archive name of the local add-ons folder."""
    return request.param


@pytest.fixture
def local_addons_members(local_addons_name: str) -> dict[str, bytes]:
    """Create two inner tar archives with distinct contents."""
    members = {}
    for name, content in (
        (local_addons_name, b"local add-on"),
        ("share.tar", b"share"),
    ):
        with io.BytesIO() as stream:
            with tarfile.open(
                fileobj=stream, mode="w:gz" if name.endswith(".gz") else "w"
            ) as archive:
                member = tarfile.TarInfo("example.txt")
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            members[name] = stream.getvalue()
    return members


def test_encrypt_backup_preserves_local_addons(
    local_addons_backup: AgentBackup,
    local_addons_name: str,
    local_addons_members: dict[str, bytes],
) -> None:
    """Encrypt both folders and mark the backup as protected."""
    source = io.BytesIO()
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name, data in {
            "backup.json": b'{"protected":false}',
            **local_addons_members,
        }.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    source.seek(0)

    destination = io.BytesIO()
    errors: list[Exception | None] = []
    encrypt_backup(
        local_addons_backup,
        source,
        destination,
        "hunter2",
        errors.append,
        0,
        securetar.SecureTarRootKeyContext("hunter2"),
    )
    assert errors == [None]

    destination.seek(0)
    with securetar.SecureTarArchive(
        fileobj=destination, mode="r", password="hunter2"
    ) as archive:
        metadata = archive.tar.extractfile("backup.json")
        assert metadata is not None
        assert json.load(metadata)["protected"] is True
        for name in ("share.tar", local_addons_name):
            assert name in archive.tar.getnames()
            expected = local_addons_members[name]
            with archive.extract_tar(archive.tar.getmember(name)) as member:
                assert member.plaintext_size == len(expected)
                assert member.read(len(expected)) == expected


def test_decrypt_backup_restores_local_addons(
    local_addons_backup: AgentBackup,
    local_addons_name: str,
    local_addons_members: dict[str, bytes],
) -> None:
    """Decrypt both folders and mark the backup as unprotected."""
    source = io.BytesIO()
    with securetar.SecureTarArchive(
        fileobj=source,
        mode="w",
        root_key_context=securetar.SecureTarRootKeyContext("hunter2"),
        create_version=SECURETAR_CREATE_VERSION,
    ) as archive:
        metadata = b'{"protected":true}'
        member = tarfile.TarInfo("backup.json")
        member.size = len(metadata)
        archive.tar.addfile(member, io.BytesIO(metadata))
        for key_id, (name, data) in enumerate(local_addons_members.items()):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.import_tar(io.BytesIO(data), member, derived_key_id=key_id)
    source.seek(0)

    destination = io.BytesIO()
    errors: list[Exception | None] = []
    decrypt_backup(
        dataclasses.replace(local_addons_backup, protected=True),
        source,
        destination,
        "hunter2",
        errors.append,
        0,
        securetar.SecureTarRootKeyContext("hunter2"),
    )
    assert errors == [None]

    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        metadata_file = archive.extractfile("backup.json")
        assert metadata_file is not None
        assert json.load(metadata_file)["protected"] is False
        share = archive.extractfile("share.tar")
        assert share is not None
        assert share.read() == local_addons_members["share.tar"]
        local_addons = archive.extractfile(local_addons_name)
        assert local_addons is not None
        assert local_addons.read() == local_addons_members[local_addons_name]


def _add_pax_size_records(source: io.BytesIO) -> io.BytesIO:
    """Rewrite a tar so every member carries a PAX size record.

    Tar writers store the size of members larger than 8 GiB in a PAX size
    record, this mimics that without needing such a large fixture.
    """
    destination = io.BytesIO()
    with (
        tarfile.open(fileobj=source, mode="r") as input_tar,
        tarfile.open(
            fileobj=destination, mode="w", format=tarfile.PAX_FORMAT
        ) as output_tar,
    ):
        for member in input_tar:
            member.pax_headers["size"] = str(member.size)
            output_tar.addfile(member, input_tar.extractfile(member))
    destination.seek(0)
    with tarfile.open(fileobj=destination, mode="r") as check_tar:
        assert all("size" in member.pax_headers for member in check_tar)
    destination.seek(0)
    return destination


def test_encrypt_backup_pax_size_record(
    local_addons_backup: AgentBackup,
    local_addons_name: str,
    local_addons_members: dict[str, bytes],
) -> None:
    """Test encrypting a backup whose members have a PAX size record."""
    source = io.BytesIO()
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name, data in {
            "backup.json": b'{"protected":false,"name":"test"}',
            **local_addons_members,
        }.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    source.seek(0)

    destination = io.BytesIO()
    errors: list[Exception | None] = []
    encrypt_backup(
        local_addons_backup,
        _add_pax_size_records(source),
        destination,
        "hunter2",
        errors.append,
        0,
        securetar.SecureTarRootKeyContext("hunter2"),
    )
    assert errors == [None]

    destination.seek(0)
    with securetar.SecureTarArchive(
        fileobj=destination, mode="r", password="hunter2"
    ) as archive:
        metadata = archive.tar.extractfile("backup.json")
        assert metadata is not None
        assert json.load(metadata)["protected"] is True
        for name in ("share.tar", local_addons_name):
            expected = local_addons_members[name]
            with archive.extract_tar(archive.tar.getmember(name)) as member:
                assert member.read(len(expected)) == expected


def test_decrypt_backup_pax_size_record(
    local_addons_backup: AgentBackup,
    local_addons_name: str,
    local_addons_members: dict[str, bytes],
) -> None:
    """Test decrypting a backup whose members have a PAX size record.

    Regression test for inner archives larger than 8 GiB, where the decrypted
    member was written with the ciphertext size from the PAX size record.
    """
    source = io.BytesIO()
    with securetar.SecureTarArchive(
        fileobj=source,
        mode="w",
        root_key_context=securetar.SecureTarRootKeyContext("hunter2"),
        create_version=SECURETAR_CREATE_VERSION,
    ) as archive:
        metadata = b'{"protected":true}'
        member = tarfile.TarInfo("backup.json")
        member.size = len(metadata)
        archive.tar.addfile(member, io.BytesIO(metadata))
        for key_id, (name, data) in enumerate(local_addons_members.items()):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.import_tar(io.BytesIO(data), member, derived_key_id=key_id)
    source.seek(0)

    destination = io.BytesIO()
    errors: list[Exception | None] = []
    decrypt_backup(
        dataclasses.replace(local_addons_backup, protected=True),
        _add_pax_size_records(source),
        destination,
        "hunter2",
        errors.append,
        0,
        securetar.SecureTarRootKeyContext("hunter2"),
    )
    assert errors == [None]

    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        members = {member.name: member for member in archive}
        assert set(members) == {"backup.json", *local_addons_members}
        metadata_file = archive.extractfile(members["backup.json"])
        assert metadata_file is not None
        assert json.load(metadata_file)["protected"] is False
        for name, expected in local_addons_members.items():
            assert members[name].size == len(expected)
            inner = archive.extractfile(members[name])
            assert inner is not None
            assert inner.read() == expected


@pytest.mark.parametrize(
    ("addons", "padding_size", "encrypted_backup", "decrypted_backup"),
    [
        (
            [
                AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
                AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
            ],
            51200,  # 5 x 10240 byte of padding
            "test_backups/c0cb53bd.tar",
            "test_backups/c0cb53bd.tar.decrypted",
        ),
        (
            [
                AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            ],
            40960,  # 4 x 10240 byte of padding
            "test_backups/c0cb53bd.tar",
            "test_backups/c0cb53bd.tar.decrypted_skip_core2",
        ),
        # supervisor.tar.gz is not in the backup metadata but must be decrypted
        (
            [
                AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
                AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
            ],
            51200,  # 5 x 10240 byte of padding
            "test_backups/c0cb53bd_supervisor.tar.encrypted_v3",
            "test_backups/c0cb53bd_supervisor.tar.decrypted",
        ),
    ],
)
async def test_decrypted_backup_streamer(
    hass: HomeAssistant,
    addons: list[AddonInfo],
    padding_size: int,
    encrypted_backup: str,
    decrypted_backup: str,
) -> None:
    """Test the decrypted backup streamer."""
    decrypted_backup_path = get_fixture_path(decrypted_backup, DOMAIN)
    encrypted_backup_path = get_fixture_path(encrypted_backup, DOMAIN)
    backup = AgentBackup(
        addons=addons,
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=True,
        size=encrypted_backup_path.stat().st_size,
    )
    expected_padding = b"\0" * padding_size

    async def send_backup() -> AsyncIterator[bytes]:
        with encrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    async def open_backup() -> AsyncIterator[bytes]:
        return send_backup()

    decryptor = DecryptedBackupStreamer(hass, backup, open_backup, "hunter2")
    assert decryptor.backup() == dataclasses.replace(
        backup, protected=False, size=backup.size + len(expected_padding)
    )
    decrypted_stream = await decryptor.open_stream()
    decrypted_output = b""
    async for chunk in decrypted_stream:
        decrypted_output += chunk
    await decryptor.wait()

    # Expect the output to match the stored decrypted backup file, with additional
    # padding.
    decrypted_backup_data = decrypted_backup_path.read_bytes()
    assert decrypted_output == decrypted_backup_data + expected_padding


async def test_decrypted_backup_streamer_interrupt_stuck_reader(
    hass: HomeAssistant,
) -> None:
    """Test the decrypted backup streamer."""
    encrypted_backup_path = get_fixture_path("test_backups/c0cb53bd.tar", DOMAIN)
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=True,
        size=encrypted_backup_path.stat().st_size,
    )

    stuck = asyncio.Event()

    async def send_backup() -> AsyncIterator[bytes]:
        with encrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                await stuck.wait()
                yield chunk

    streams: list[AsyncGenerator[bytes]] = []

    async def open_backup() -> AsyncIterator[bytes]:
        stream = send_backup()
        streams.append(stream)
        return stream

    decryptor = DecryptedBackupStreamer(hass, backup, open_backup, "hunter2")
    await decryptor.open_stream()
    await decryptor.wait()
    assert inspect.getasyncgenstate(streams[0]) == inspect.AGEN_CLOSED


async def test_decrypted_backup_streamer_interrupt_stuck_writer(
    hass: HomeAssistant,
) -> None:
    """Test the decrypted backup streamer."""
    encrypted_backup_path = get_fixture_path("test_backups/c0cb53bd.tar", DOMAIN)
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=True,
        size=encrypted_backup_path.stat().st_size,
    )

    async def send_backup() -> AsyncIterator[bytes]:
        with encrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    streams: list[AsyncGenerator[bytes]] = []

    async def open_backup() -> AsyncIterator[bytes]:
        stream = send_backup()
        streams.append(stream)
        return stream

    decryptor = DecryptedBackupStreamer(hass, backup, open_backup, "hunter2")
    await decryptor.open_stream()
    await decryptor.wait()
    assert inspect.getasyncgenstate(streams[0]) == inspect.AGEN_CLOSED


@pytest.mark.parametrize(
    "streamer_class",
    [
        pytest.param(DecryptedBackupStreamer, id="decrypt"),
        pytest.param(EncryptedBackupStreamer, id="encrypt"),
    ],
)
async def test_backup_streamer_wait_joins_worker(
    hass: HomeAssistant,
    streamer_class: type[DecryptedBackupStreamer | EncryptedBackupStreamer],
) -> None:
    """Test wait does not return before a worker which reported done has exited."""
    backup = AgentBackup(
        addons=[],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=False,
        size=0,
    )
    done_reported = threading.Event()
    release_worker = threading.Event()
    join_called = threading.Event()
    worker_threads: list[threading.Thread] = []

    def cipher_func(*args: Any) -> None:
        worker_threads.append(threading.current_thread())
        on_done = args[4]
        on_done(None)
        done_reported.set()
        # The thread is still running after it has reported done; bounded so a
        # join blocking the event loop fails the test instead of hanging it
        release_worker.wait(5)

    async def send_backup() -> AsyncIterator[bytes]:
        yield b""

    async def open_backup() -> AsyncIterator[bytes]:
        return send_backup()

    with patch.object(streamer_class, "_cipher_func", staticmethod(cipher_func)):
        streamer = streamer_class(hass, backup, open_backup, "hunter2")
        await streamer.open_stream()

    try:
        assert await hass.async_add_executor_job(done_reported.wait, 5)
        worker = worker_threads[0]
        thread_join = worker.join

        def join(timeout: float | None = None) -> None:
            join_called.set()
            thread_join(timeout)

        with patch.object(worker, "join", join):
            wait_task = asyncio.create_task(streamer.wait())
            assert await hass.async_add_executor_job(join_called.wait, 5)
            assert not wait_task.done()
            release_worker.set()
            await wait_task
    finally:
        release_worker.set()

    assert not worker.is_alive()


async def test_decrypted_backup_streamer_wrong_password(hass: HomeAssistant) -> None:
    """Test the decrypted backup streamer with wrong password."""
    encrypted_backup_path = get_fixture_path("test_backups/c0cb53bd.tar", DOMAIN)
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=True,
        size=encrypted_backup_path.stat().st_size,
    )

    async def send_backup() -> AsyncIterator[bytes]:
        with encrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    async def open_backup() -> AsyncIterator[bytes]:
        return send_backup()

    decryptor = DecryptedBackupStreamer(hass, backup, open_backup, "wrong_password")
    decrypted_stream = await decryptor.open_stream()
    async for _ in decrypted_stream:
        pass

    await decryptor.wait()
    assert isinstance(decryptor._workers[0].error, securetar.SecureTarReadError)


@pytest.mark.parametrize(
    ("addons", "padding_size", "decrypted_backup", "encrypted_backup"),
    [
        (
            [
                AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
                AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
            ],
            51200,  # 5 x 10240 byte of padding
            "test_backups/c0cb53bd.tar.decrypted",
            "test_backups/c0cb53bd.tar.encrypted_v3",
        ),
        (
            [
                AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            ],
            40960,  # 4 x 10240 byte of padding
            "test_backups/c0cb53bd.tar.decrypted",
            "test_backups/c0cb53bd.tar.encrypted_v3_skip_core2",
        ),
        # supervisor.tar.gz is not in the backup metadata but must be encrypted
        (
            [
                AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
                AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
            ],
            51200,  # 5 x 10240 byte of padding
            "test_backups/c0cb53bd_supervisor.tar.decrypted",
            "test_backups/c0cb53bd_supervisor.tar.encrypted_v3",
        ),
    ],
)
async def test_encrypted_backup_streamer(
    hass: HomeAssistant,
    addons: list[AddonInfo],
    padding_size: int,
    decrypted_backup: str,
    encrypted_backup: str,
) -> None:
    """Test the encrypted backup streamer."""
    decrypted_backup_path = get_fixture_path(decrypted_backup, DOMAIN)
    encrypted_backup_path = get_fixture_path(encrypted_backup, DOMAIN)
    backup = AgentBackup(
        addons=addons,
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=False,
        size=decrypted_backup_path.stat().st_size,
    )
    expected_padding = b"\0" * padding_size

    async def send_backup() -> AsyncIterator[bytes]:
        with decrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    async def open_backup() -> AsyncIterator[bytes]:
        return send_backup()

    # Patch os.urandom for deterministic key derivation salts, and patch
    # crypto_secretstream init_push to use os.urandom for the stream header
    # instead of libsodium's internal CSPRNG.
    with (
        patch("os.urandom", side_effect=_make_deterministic_urandom()),
        patch(
            "nacl.bindings.crypto_secretstream"
            ".crypto_secretstream_xchacha20poly1305_init_push",
            side_effect=_deterministic_init_push,
        ),
    ):
        encryptor = EncryptedBackupStreamer(hass, backup, open_backup, "hunter2")

        assert encryptor.backup() == dataclasses.replace(
            backup, protected=True, size=backup.size + len(expected_padding)
        )

        encrypted_stream = await encryptor.open_stream()
        encrypted_output = b""
        async for chunk in encrypted_stream:
            encrypted_output += chunk
        await encryptor.wait()

    # Expect the output to match the stored encrypted backup file, with additional
    # padding.
    encrypted_backup_data = encrypted_backup_path.read_bytes()
    assert encrypted_output == encrypted_backup_data + expected_padding


async def test_encrypted_backup_streamer_interrupt_stuck_reader(
    hass: HomeAssistant,
) -> None:
    """Test the encrypted backup streamer."""
    decrypted_backup_path = get_fixture_path(
        "test_backups/c0cb53bd.tar.decrypted", DOMAIN
    )
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=False,
        size=decrypted_backup_path.stat().st_size,
    )

    stuck = asyncio.Event()

    async def send_backup() -> AsyncIterator[bytes]:
        with decrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                await stuck.wait()
                yield chunk

    streams: list[AsyncGenerator[bytes]] = []

    async def open_backup() -> AsyncIterator[bytes]:
        stream = send_backup()
        streams.append(stream)
        return stream

    decryptor = EncryptedBackupStreamer(hass, backup, open_backup, "hunter2")
    await decryptor.open_stream()
    await decryptor.wait()
    assert inspect.getasyncgenstate(streams[0]) == inspect.AGEN_CLOSED


async def test_encrypted_backup_streamer_interrupt_stuck_writer(
    hass: HomeAssistant,
) -> None:
    """Test the encrypted backup streamer."""
    decrypted_backup_path = get_fixture_path(
        "test_backups/c0cb53bd.tar.decrypted", DOMAIN
    )
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=True,
        size=decrypted_backup_path.stat().st_size,
    )

    async def send_backup() -> AsyncIterator[bytes]:
        with decrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    streams: list[AsyncGenerator[bytes]] = []

    async def open_backup() -> AsyncIterator[bytes]:
        stream = send_backup()
        streams.append(stream)
        return stream

    decryptor = EncryptedBackupStreamer(hass, backup, open_backup, "hunter2")
    await decryptor.open_stream()
    await decryptor.wait()
    assert inspect.getasyncgenstate(streams[0]) == inspect.AGEN_CLOSED


async def test_encrypted_backup_streamer_random_nonce(hass: HomeAssistant) -> None:
    """Test the encrypted backup streamer."""
    decrypted_backup_path = get_fixture_path(
        "test_backups/c0cb53bd.tar.decrypted", DOMAIN
    )
    encrypted_backup_path = get_fixture_path(
        "test_backups/c0cb53bd.tar.encrypted_v3", DOMAIN
    )
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=False,
        size=decrypted_backup_path.stat().st_size,
    )

    async def send_backup() -> AsyncIterator[bytes]:
        with decrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    async def open_backup() -> AsyncIterator[bytes]:
        return send_backup()

    encryptor1 = EncryptedBackupStreamer(hass, backup, open_backup, "hunter2")
    encryptor2 = EncryptedBackupStreamer(hass, backup, open_backup, "hunter2")

    async def read_stream(stream: AsyncIterator[bytes]) -> bytes:
        output = b""
        async for chunk in stream:
            output += chunk
        return output

    # When reading twice from the same streamer, the same nonce is used.
    encrypted_output1 = await read_stream(await encryptor1.open_stream())
    encrypted_output2 = await read_stream(await encryptor1.open_stream())
    assert encrypted_output1 == encrypted_output2

    encrypted_output3 = await read_stream(await encryptor2.open_stream())
    encrypted_output4 = await read_stream(await encryptor2.open_stream())
    assert encrypted_output3 == encrypted_output4

    # Wait for workers to terminate
    await encryptor1.wait()
    await encryptor2.wait()

    # Output from the two streams should differ but have the same length.
    assert encrypted_output1 != encrypted_output3
    assert len(encrypted_output1) == len(encrypted_output3)

    # Expect the output length to match the stored encrypted backup file, with
    # additional padding.
    encrypted_backup_data = encrypted_backup_path.read_bytes()
    # 5 x 10240 byte of padding
    assert len(encrypted_output1) == len(encrypted_backup_data) + 51200
    assert encrypted_output1[: len(encrypted_backup_data)] != encrypted_backup_data


async def test_encrypted_backup_streamer_error(hass: HomeAssistant) -> None:
    """Test the encrypted backup streamer."""
    decrypted_backup_path = get_fixture_path(
        "test_backups/c0cb53bd.tar.decrypted", DOMAIN
    )
    backup = AgentBackup(
        addons=[
            AddonInfo(name="Core 1", slug="core1", version="1.0.0"),
            AddonInfo(name="Core 2", slug="core2", version="1.0.0"),
        ],
        backup_id="1234",
        date="2024-12-02T07:23:58.261875-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name="test",
        protected=False,
        size=decrypted_backup_path.stat().st_size,
    )

    async def send_backup() -> AsyncIterator[bytes]:
        with decrypted_backup_path.open("rb") as f:
            while chunk := f.read(1024):
                yield chunk

    async def open_backup() -> AsyncIterator[bytes]:
        return send_backup()

    # Patch os.urandom to return values matching the nonce used in the encrypted
    # test backup. The backup has three inner tar files, but we need an extra nonce
    # for a future planned supervisor.tar.
    encryptor = EncryptedBackupStreamer(hass, backup, open_backup, "hunter2")

    with patch(
        "homeassistant.components.backup.util.tarfile.open",
        side_effect=tarfile.TarError,
    ):
        encrypted_stream = await encryptor.open_stream()
        async for _ in encrypted_stream:
            pass

    # Expect the output to match the stored encrypted backup file, with additional
    # padding.
    await encryptor.wait()
    assert isinstance(encryptor._workers[0].error, tarfile.TarError)


@pytest.mark.parametrize(
    ("name", "resulting_filename"),
    [
        ("test", "test_2025-01-30_13.42_12345678.tar"),
        ("  leading spaces", "leading_spaces_2025-01-30_13.42_12345678.tar"),
        ("trailing spaces  ", "trailing_spaces_2025-01-30_13.42_12345678.tar"),
        ("double  spaces  ", "double_spaces_2025-01-30_13.42_12345678.tar"),
    ],
)
def test_suggested_filename(name: str, resulting_filename: str) -> None:
    """Test suggesting a filename."""
    backup = AgentBackup(
        addons=[],
        backup_id="1234",
        date="2025-01-30 13:42:12.345678-05:00",
        database_included=False,
        extra_metadata={},
        folders=[],
        homeassistant_included=True,
        homeassistant_version="2024.12.0.dev0",
        name=name,
        protected=False,
        size=1234,
    )
    assert suggested_filename(backup) == resulting_filename


# Bound receive_file awaits so a reintroduced deadlock fails fast instead of
# hanging the test run.
_RECEIVE_FILE_TIMEOUT = 10


async def _stream_chunks(
    chunks: list[bytes], error: Exception | None = None
) -> AsyncIterator[bytes]:
    """Yield chunks, then optionally raise to simulate a broken upload stream."""
    for chunk in chunks:
        yield chunk
    if error is not None:
        raise error


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([], id="empty"),
        pytest.param([b"single"], id="single_chunk"),
        pytest.param([b"chunk1", b"chunk2", b"chunk3"], id="multi_chunk"),
        # >5 chunks crosses the backpressure checkpoint (every 5th chunk).
        pytest.param([f"chunk{i}".encode() for i in range(12)], id="many_chunks"),
    ],
)
async def test_receive_file(
    hass: HomeAssistant, tmp_path: Path, chunks: list[bytes]
) -> None:
    """Test receiving a stream and writing it to a file."""
    path = tmp_path / "received.bin"
    async with asyncio.timeout(_RECEIVE_FILE_TIMEOUT):
        await receive_file(hass, _stream_chunks(chunks), path)
    assert path.read_bytes() == b"".join(chunks)


async def test_receive_file_writer_error(hass: HomeAssistant, tmp_path: Path) -> None:
    """Test an OSError from the file writer propagates without deadlocking."""
    # The parent directory does not exist, so opening the file for writing fails.
    path = tmp_path / "missing" / "received.bin"
    async with asyncio.timeout(_RECEIVE_FILE_TIMEOUT):
        with pytest.raises(FileNotFoundError):
            await receive_file(hass, _stream_chunks([b"data"] * 10), path)


async def test_receive_file_stream_error(hass: HomeAssistant, tmp_path: Path) -> None:
    """Test a stream error propagates and the consumer still terminates."""
    path = tmp_path / "received.bin"
    stream = _stream_chunks(
        [b"chunk1", b"chunk2"], ConnectionResetError("Connection lost")
    )
    async with asyncio.timeout(_RECEIVE_FILE_TIMEOUT):
        with pytest.raises(ConnectionResetError):
            await receive_file(hass, stream, path)
    # The consumer drained the queued chunks and closed the file before the error
    # surfaced, proving it terminated rather than deadlocked.
    assert path.read_bytes() == b"chunk1chunk2"


async def test_receive_file_cancelled(hass: HomeAssistant, tmp_path: Path) -> None:
    """Test cancelling mid-transfer propagates CancelledError without deadlocking."""
    path = tmp_path / "received.bin"
    first_chunk_sent = asyncio.Event()
    blocked = asyncio.Event()  # never set, so the stream blocks until cancelled

    async def _blocking_stream() -> AsyncIterator[bytes]:
        yield b"chunk1"
        first_chunk_sent.set()
        await blocked.wait()

    task = asyncio.create_task(receive_file(hass, _blocking_stream(), path))
    await first_chunk_sent.wait()
    task.cancel()

    # asyncio.wait does not cancel on timeout, so a deadlocked task stays pending
    # and the assertion fails fast instead of the run hanging.
    _done, pending = await asyncio.wait({task}, timeout=_RECEIVE_FILE_TIMEOUT)
    assert not pending
    with pytest.raises(asyncio.CancelledError):
        task.result()
    # The first chunk was flushed and the file closed before cancellation
    # completed, proving the consumer terminated rather than deadlocked.
    assert path.read_bytes() == b"chunk1"
