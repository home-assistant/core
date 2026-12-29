"""Tests for worker Store I/O."""

import asyncio
from collections.abc import AsyncGenerator
from functools import partial
import tempfile
from typing import Any

from homeassistant_sandbox._proto import sandbox_pb2 as pb
from homeassistant_sandbox.channel import Channel, ChannelRemoteError
from homeassistant_sandbox.codec_protobuf import ProtobufCodec
from homeassistant_sandbox.flow_runner import FlowRunner
from homeassistant_sandbox.messages import decode_json_dict, encode_json
from homeassistant_sandbox.sandbox_bridge import ChannelStoreIO
from homeassistant_sandbox.testing._jsoncodec import JsonCodec
import probatio
import pytest

from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import restore_state, storage as _storage
from homeassistant.util.file import WriteError


class _FakeBridge:
    """Host handling worker reads and writes."""

    def __init__(self) -> None:
        self.loaded: dict[str, Any] = {}
        self.load_keys: list[str] = []
        self.saved: dict[str, Any] = {}

    async def async_store_load(self, msg: pb.StoreLoad) -> pb.StoreLoadResult:
        self.load_keys.append(msg.key)
        if msg.key in self.loaded:
            return pb.StoreLoadResult(data=encode_json(self.loaded[msg.key]))
        return pb.StoreLoadResult()

    async def async_store_save(self, msg: pb.StoreSave) -> pb.StoreSaveResult:
        self.saved[msg.key] = decode_json_dict(msg.data)
        return pb.StoreSaveResult(ok=True)


def _wrap(version: int, minor_version: int, key: str, data: Any) -> dict[str, Any]:
    """Build a storage envelope the way ``Store.async_save`` does."""
    return {
        "version": version,
        "minor_version": minor_version,
        "key": key,
        "data": data,
    }


@pytest.fixture(name="hass_runtime")
async def _hass_runtime_fixture() -> AsyncGenerator[HomeAssistant]:
    """A bare sandbox HA, like the runtime builds via ``FlowRunner.create``."""
    with tempfile.TemporaryDirectory(prefix="sandbox_bridge_") as tmp:
        flow_runner = await FlowRunner.create(config_dir=tmp)
        try:
            yield flow_runner.hass
        finally:
            await flow_runner.async_stop()


@pytest.fixture(name="bridge")
async def _bridge_fixture(hass_runtime: HomeAssistant) -> AsyncGenerator[_FakeBridge]:
    """Install the worker's I/O factory for new Stores."""
    bridge = _FakeBridge()
    main, sandbox = _make_channel_pair()
    main.register("sandbox/store_load", bridge.async_store_load)
    main.register("sandbox/store_save", bridge.async_store_save)
    main.start()
    sandbox.start()
    hass_runtime.data[_storage.STORAGE_IO] = partial(ChannelStoreIO, sandbox)
    try:
        yield bridge
    finally:
        await main.close()
        await sandbox.close()


async def test_load_routes_to_bridge_and_unwraps(
    hass_runtime: HomeAssistant,
    bridge: _FakeBridge,
) -> None:
    """``Store.async_load`` reaches the bridge by key and returns unwrapped data."""
    bridge.loaded["demo"] = _wrap(1, 1, "demo", {"hello": "world"})

    store = _storage.Store(hass_runtime, 1, "demo", owner="demo")
    loaded = await store.async_load()

    assert bridge.load_keys == ["demo"]
    assert loaded == {"hello": "world"}


async def test_load_returns_none_when_bridge_has_no_data(
    hass_runtime: HomeAssistant,
    bridge: _FakeBridge,
) -> None:
    """A missing key reads back as ``None`` (matching ``Store`` semantics)."""
    store = _storage.Store(hass_runtime, 1, "missing", owner="demo")
    assert await store.async_load() is None
    assert bridge.load_keys == ["missing"]


@pytest.mark.parametrize(
    "migrate_params",
    [
        pytest.param(2, id="2-arg-migrate-func"),
        pytest.param(3, id="3-arg-migrate-func"),
    ],
)
async def test_migration_runs_through_bridge(
    hass_runtime: HomeAssistant,
    bridge: _FakeBridge,
    migrate_params: int,
) -> None:
    """A version mismatch runs the migrate func and saves back via the bridge."""
    bridge.loaded["migrating"] = _wrap(1, 1, "migrating", {"shape": "old"})

    if migrate_params == 2:

        class _MigratingStore(_storage.Store):
            async def _async_migrate_func(
                self,
                old_major_version: int,
                old_data: dict[str, Any],
            ) -> dict[str, Any]:
                return {"shape": "new", "was": old_data["shape"]}
    else:

        class _MigratingStore(_storage.Store):
            async def _async_migrate_func(
                self,
                old_major_version: int,
                old_minor_version: int,
                old_data: dict[str, Any],
            ) -> dict[str, Any]:
                return {"shape": "new", "was": old_data["shape"]}

    store = _MigratingStore(hass_runtime, 2, "migrating", owner="demo")
    loaded = await store.async_load()

    assert loaded == {"shape": "new", "was": "old"}
    # Migration recursed back through the bridge to persist the new shape.
    assert bridge.saved["migrating"]["version"] == 2
    assert bridge.saved["migrating"]["data"] == {"shape": "new", "was": "old"}


async def test_no_sandbox_round_trip_uses_local_disk(
    hass_runtime: HomeAssistant,
) -> None:
    """Without a worker factory, save/load hit local disk as before."""

    store = _storage.Store(hass_runtime, 1, "local_only")
    await store.async_save({"on": "disk"})

    other = _storage.Store(hass_runtime, 1, "local_only")
    assert await other.async_load() == {"on": "disk"}


async def test_restore_state_warm_load_without_workaround(
    hass_runtime: HomeAssistant,
    bridge: _FakeBridge,
) -> None:
    """``RestoreStateData`` warm-load reaches the bridge with no store swap."""
    data = restore_state.RestoreStateData(hass_runtime)
    await data.async_load()

    assert restore_state.STORAGE_KEY in bridge.load_keys
    assert data.last_states_by_entity_id == {}


async def test_store_keeps_its_io_across_tasks(
    hass_runtime: HomeAssistant,
    bridge: _FakeBridge,
) -> None:
    """Removing the factory does not redirect an existing Store to local disk."""
    bridge.loaded["in_task"] = _wrap(1, 1, "in_task", {"from": "task"})
    store = _storage.Store(hass_runtime, 1, "in_task", owner="demo")
    del hass_runtime.data[_storage.STORAGE_IO]
    result = await asyncio.create_task(store.async_load())

    assert bridge.load_keys == ["in_task"]
    assert result == {"from": "task"}


async def test_delayed_save_flushes_through_bridge(
    hass_runtime: HomeAssistant,
    bridge: _FakeBridge,
) -> None:
    """``async_delay_save`` + the FINAL_WRITE flush route through the bridge."""
    store = _storage.Store(hass_runtime, 1, "delayed", owner="demo")
    store.async_delay_save(lambda: {"foo": "bar"}, delay=0)

    # The FINAL_WRITE listener (armed by async_delay_save) flushes the
    # pending envelope; whichever of it / the delay timer fires first wins
    # the write lock, the other is a no-op. Either path is _async_write_data.
    hass_runtime.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass_runtime.async_block_till_done()

    assert "delayed" in bridge.saved
    assert bridge.saved["delayed"]["key"] == "delayed"
    assert bridge.saved["delayed"]["data"] == {"foo": "bar"}


class _LoopbackWriter:
    def __init__(self, target: asyncio.StreamReader) -> None:
        self._target = target

    def write(self, data: bytes) -> None:
        self._target.feed_data(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self._target.feed_eof()

    async def wait_closed(self) -> None:
        return None


def _make_channel_pair() -> tuple[Channel, Channel]:
    reader_a = asyncio.StreamReader()
    reader_b = asyncio.StreamReader()
    return (
        Channel(
            reader_a, _LoopbackWriter(reader_b), name="main", codec=ProtobufCodec()
        ),  # type: ignore[arg-type]
        Channel(
            reader_b, _LoopbackWriter(reader_a), name="sandbox", codec=ProtobufCodec()
        ),  # type: ignore[arg-type]
    )


def _make_json_channel_pair() -> tuple[Channel, Channel]:
    """Build a JSON-codec channel pair for off-registry handlers."""
    reader_a = asyncio.StreamReader()
    reader_b = asyncio.StreamReader()
    return (
        Channel(reader_a, _LoopbackWriter(reader_b), name="main", codec=JsonCodec()),  # type: ignore[arg-type]
        Channel(reader_b, _LoopbackWriter(reader_a), name="sandbox", codec=JsonCodec()),  # type: ignore[arg-type]
    )


async def test_channel_bridge_maps_store_rpcs(hass_runtime: HomeAssistant) -> None:
    """All three requests identify the same owner."""
    main, sandbox = _make_channel_pair()
    saved: dict[str, Any] = {}
    removed: list[str] = []

    async def _on_save(msg: pb.StoreSave) -> pb.StoreSaveResult:
        saved[msg.key] = decode_json_dict(msg.data)
        return pb.StoreSaveResult(ok=True)

    async def _on_load(msg: pb.StoreLoad) -> pb.StoreLoadResult:
        assert dict(msg.owner) == {"domain": "demo"}
        result = pb.StoreLoadResult()
        if msg.key in saved:
            result.data = encode_json(saved[msg.key])
        return result

    async def _on_remove(msg: pb.StoreRemove) -> pb.StoreRemoveResult:
        assert dict(msg.owner) == {"domain": "demo"}
        removed.append(msg.key)
        return pb.StoreRemoveResult(ok=True)

    main.register("sandbox/store_save", _on_save)
    main.register("sandbox/store_load", _on_load)
    main.register("sandbox/store_remove", _on_remove)
    main.start()
    sandbox.start()

    try:
        hass_runtime.data[_storage.STORAGE_IO] = partial(ChannelStoreIO, sandbox)
        store = _storage.Store(hass_runtime, 1, "wire", owner="demo")
        await store.async_save({"k": "v"})
        assert saved["wire"]["owner"] == {"domain": "demo"}
        assert await store.async_load() == {"k": "v"}
        await store.async_remove()
        assert removed == ["wire"]
    finally:
        await main.close()
        await sandbox.close()


async def test_failed_save_raises(hass_runtime: HomeAssistant) -> None:
    """An integration learns that main did not save its data, like for a local file."""
    main, sandbox = _make_channel_pair()

    async def _on_save(_msg: pb.StoreSave) -> pb.StoreSaveResult:
        raise HomeAssistantError("over quota")

    main.register("sandbox/store_save", _on_save)
    main.start()
    sandbox.start()
    hass_runtime.data[_storage.STORAGE_IO] = partial(ChannelStoreIO, sandbox)
    try:
        with pytest.raises(WriteError, match="over quota"):
            await _storage.Store(hass_runtime, 1, "demo", owner="demo").async_save({})
    finally:
        await main.close()
        await sandbox.close()


async def test_client_channel_serializes_vol_invalid() -> None:
    """A sandbox handler raising ``probatio.Invalid`` ships its path on the wire."""
    # ``probatio.Invalid`` and the ad-hoc ``test/bad`` route aren't in the proto
    # registry, so this pair rides the JSON codec rather than ProtobufCodec.
    main, sandbox = _make_json_channel_pair()

    async def _bad(_payload: Any) -> None:
        raise probatio.Invalid("expected int", path=["options", "count"])

    sandbox.register("test/bad", _bad)
    main.start()
    sandbox.start()

    try:
        with pytest.raises(ChannelRemoteError) as exc:
            await main.call("test/bad", None)
        assert exc.value.error_type == "Invalid"
        assert exc.value.error_data == {
            "kind": "invalid",
            "msg": "expected int",
            "path": ["options", "count"],
        }
    finally:
        await main.close()
        await sandbox.close()
