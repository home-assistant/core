"""Host ownership checks on the worker Store channel."""

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sandbox._proto import sandbox_pb2 as pb
from homeassistant.components.sandbox.bridge import SandboxBridge
from homeassistant.components.sandbox.channel import Channel, ChannelRemoteError
from homeassistant.components.sandbox.messages import encode_json
from homeassistant.components.sandbox.store import (
    STORE_MAX_KEY_LENGTH,
    STORE_MAX_VALUE_BYTES,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import storage

from ._helpers import make_channel_pair

OWNER = {"domain": "demo"}
ENTRY = {"domain": "demo", "entry_id": "first"}
KEY = "unrelated_name"


@pytest.fixture
def hass_storage() -> dict[str, object]:
    """Use the real file backend in the temporary config directory."""
    return {}


@pytest.fixture
async def worker(hass: HomeAssistant) -> AsyncGenerator[Channel]:
    """Connect a worker with two entries and a sibling on another worker."""
    for entry_id, group in (
        ("first", "built-in"),
        ("second", "built-in"),
        ("third", "custom"),
    ):
        MockConfigEntry(domain="demo", entry_id=entry_id, sandbox=group).add_to_hass(
            hass
        )
    main, channel = make_channel_pair(name_a="main", name_b="sandbox")
    SandboxBridge(hass, group="built-in", channel=main)
    main.start()
    channel.start()
    try:
        yield channel
    finally:
        await main.close()
        await channel.close()


@pytest.fixture
def root(hass: HomeAssistant) -> Path:
    """Return the host storage directory."""
    path = Path(hass.config.path(storage.STORAGE_DIR))
    path.mkdir(exist_ok=True)
    return path


def _save(key: str, owner: dict[str, str]) -> pb.StoreSave:
    return pb.StoreSave(
        key=key,
        data=encode_json(
            {
                "version": 1,
                "minor_version": 1,
                "key": key,
                "owner": owner,
                "data": {"saved": True},
            }
        ),
    )


@pytest.mark.parametrize("owner", [OWNER, ENTRY])
async def test_one_file(
    hass: HomeAssistant, worker: Channel, root: Path, owner: dict[str, str]
) -> None:
    """Host and worker see the same file even with the startup cache enabled."""
    await storage.get_internal_store_manager(hass).async_initialize()
    load = pb.StoreLoad(key=KEY, owner=owner)
    remove = pb.StoreRemove(key=KEY, owner=owner)
    assert not (await worker.call("sandbox/store_load", load)).HasField("data")
    save = _save(KEY, owner)
    await worker.call("sandbox/store_save", save)
    assert (root / KEY).read_bytes() == save.data
    assert not (root / "sandbox" / "built-in" / KEY).exists()
    assert (await worker.call("sandbox/store_load", load)).data == save.data
    assert await storage.Store(hass, 1, KEY).async_load() == {"saved": True}
    await worker.call("sandbox/store_remove", remove)
    assert not (root / KEY).exists()
    assert (await worker.call("sandbox/store_remove", remove)).ok


@pytest.mark.parametrize(
    ("requested", "stored"),
    [
        (OWNER, {"domain": "http"}),
        (OWNER, {}),
        (OWNER, ENTRY),
        (ENTRY, OWNER),
        (ENTRY, {"domain": "demo", "entry_id": "second"}),
        (
            {"domain": "demo", "entry_id": "third"},
            {"domain": "demo", "entry_id": "third"},
        ),
        (
            {"domain": "http", "entry_id": "first"},
            {"domain": "http", "entry_id": "first"},
        ),
        ({}, {}),
    ],
)
async def test_reject_wrong_owner(
    worker: Channel, root: Path, requested: dict[str, str], stored: dict[str, str]
) -> None:
    """Matching the file alone or the worker assignment alone is insufficient."""
    key = "demo/secret"
    path = root / key
    path.parent.mkdir()
    original = encode_json(
        {"version": 1, "key": key, "owner": stored, "data": {"secret": 123}}
    )
    path.write_bytes(original)
    with pytest.raises(ChannelRemoteError, match="owner"):
        await worker.call("sandbox/store_load", pb.StoreLoad(key=key, owner=requested))
    with pytest.raises(ChannelRemoteError, match="owner"):
        await worker.call("sandbox/store_save", _save(key, requested))
    with pytest.raises(ChannelRemoteError, match="owner"):
        await worker.call(
            "sandbox/store_remove", pb.StoreRemove(key=key, owner=requested)
        )
    assert path.read_bytes() == original


async def test_dependency_uses_defaults(worker: Channel, root: Path) -> None:
    """A dependency without entries here neither sees nor changes the host's data."""
    owner = {"domain": "http"}
    original = _save("http", owner).data
    (root / "http").write_bytes(original)
    load = pb.StoreLoad(key="http", owner=owner)
    assert not (await worker.call("sandbox/store_load", load)).HasField("data")
    changed = original.replace(b"true", b"false")
    await worker.call("sandbox/store_save", pb.StoreSave(key="http", data=changed))
    await worker.call("sandbox/store_remove", pb.StoreRemove(key="http", owner=owner))
    assert (root / "http").read_bytes() == original


@pytest.mark.parametrize(
    "key",
    [
        "",
        "../escape",
        "foo/../../escape",
        "foo/..",
        "/etc/passwd",
        "foo//bar",
        "./auth",
        "foo\\bar",
        "..",
        ".",
        "sandbox/custom/data",
        "x" * (STORE_MAX_KEY_LENGTH + 1),
    ],
)
async def test_reject_invalid_path(worker: Channel, key: str) -> None:
    """A valid owner cannot escape the Store directory or access private files."""
    with pytest.raises(ChannelRemoteError, match="key"):
        await worker.call("sandbox/store_save", _save(key, OWNER))


async def test_reject_mismatched_key(worker: Channel, root: Path) -> None:
    """Do not accept a different key in the envelope."""
    with pytest.raises(ChannelRemoteError):
        await worker.call(
            "sandbox/store_save", pb.StoreSave(key=KEY, data=_save("other", OWNER).data)
        )
    assert not (root / KEY).exists()


async def test_private_worker_state(worker: Channel, root: Path) -> None:
    """Stores of Core in the worker never touch the Stores of Core on the host."""
    key = "core.restore_state"
    core = {"domain": "homeassistant"}
    original = encode_json({"version": 1, "key": key, "owner": core, "data": []})
    (root / key).write_bytes(original)
    with pytest.raises(ChannelRemoteError, match="owner"):
        await worker.call("sandbox/store_save", _save(key, OWNER))
    load = pb.StoreLoad(key=key, owner=core)
    assert not (await worker.call("sandbox/store_load", load)).HasField("data")
    save = _save(key, core)
    await worker.call("sandbox/store_save", save)
    assert (root / "sandbox" / "built-in" / key).read_bytes() == save.data
    assert (await worker.call("sandbox/store_load", load)).data == save.data
    await worker.call("sandbox/store_remove", pb.StoreRemove(key=key, owner=core))
    assert not (root / "sandbox" / "built-in" / key).exists()
    assert (root / key).read_bytes() == original


async def test_store_quota(worker: Channel, root: Path) -> None:
    """Include existing nested Stores, exclude unrelated files, and allow replacements."""
    (root / "nested").mkdir()
    (root / "nested/existing").write_bytes(_save("nested/existing", OWNER).data)
    (root / "unrelated").write_bytes(_save("unrelated", {"domain": "http"}).data)
    (root / "sibling").write_bytes(
        _save("sibling", {**OWNER, "entry_id": "third"}).data
    )
    with patch("homeassistant.components.sandbox.store.STORE_MAX_KEYS", 2):
        await worker.call("sandbox/store_save", _save(KEY, OWNER))
        await worker.call("sandbox/store_save", _save(KEY, OWNER))
        with pytest.raises(ChannelRemoteError, match="too many keys"):
            await worker.call("sandbox/store_save", _save("third", OWNER))
        await worker.call("sandbox/store_remove", pb.StoreRemove(key=KEY, owner=OWNER))
        await worker.call("sandbox/store_save", _save("third", OWNER))
    with (
        patch("homeassistant.components.sandbox.store.STORE_MAX_TOTAL_BYTES", 100),
        pytest.raises(ChannelRemoteError, match="over quota"),
    ):
        await worker.call("sandbox/store_save", _save(KEY, OWNER))
    with pytest.raises(ChannelRemoteError, match="too large"):
        await worker.call(
            "sandbox/store_save",
            pb.StoreSave(key=KEY, data=b"x" * (STORE_MAX_VALUE_BYTES + 1)),
        )
    assert not (root / KEY).exists()


async def test_competing_owners(worker: Channel, root: Path) -> None:
    """Only one owner can claim a new key even when writes overlap."""
    results = await asyncio.gather(
        *(
            worker.call("sandbox/store_save", _save(KEY, owner))
            for owner in (OWNER, ENTRY)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, ChannelRemoteError) for result in results) == 1
    assert (root / KEY).read_bytes() in {_save(KEY, OWNER).data, _save(KEY, ENTRY).data}
