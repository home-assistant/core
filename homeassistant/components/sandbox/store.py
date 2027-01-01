"""Host-side access to Stores owned by integrations in a worker."""

from pathlib import Path
from threading import Lock

import orjson

from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import STORAGE_DIR, get_internal_store_manager
from homeassistant.util.file import write_utf8_file_atomic

from .const import DOMAIN
from .proxy_flow import SandboxFlowProxy

STORE_MAX_KEY_LENGTH = 128
STORE_MAX_VALUE_BYTES = 4 * 1024 * 1024
STORE_MAX_TOTAL_BYTES = 32 * 1024 * 1024
STORE_MAX_KEYS = 256

# Serialize the ownership check and mutation across workers, including a respawn.
_WRITE_LOCK = Lock()

type _Owner = tuple[str, str | None]

# Core in the worker has its own Stores, which must not replace those of the host.
_WORKER_CORE: _Owner = (HOMEASSISTANT_DOMAIN, None)


def _validate_key(key: str) -> None:
    """Allow subfolders, but never other workers' private files."""
    if len(key) > STORE_MAX_KEY_LENGTH:
        raise HomeAssistantError("store request: key too long")
    if (
        "\\" in key
        or "\x00" in key
        or key.partition("/")[0] == DOMAIN
        or any(part in {"", "."} or part.startswith("..") for part in key.split("/"))
    ):
        raise HomeAssistantError(f"store request: invalid key {key!r}")


def _owner_id(owner: object) -> _Owner:
    """Match the two owner forms written by Store."""
    match owner:
        case {"domain": str() as domain, **extra} if not extra:
            return domain, None
        case {"domain": str() as domain, "entry_id": str() as entry_id, **extra} if (
            not extra
        ):
            return domain, entry_id
    raise HomeAssistantError("store request: invalid or missing owner")


class SandboxStoreServer:
    """Check the worker's assignment and the file's recorded owner independently."""

    def __init__(self, hass: HomeAssistant, group: str) -> None:
        """Bind requests to the group on this channel."""
        self.hass = hass
        self.group = group
        self._root = Path(hass.config.path(STORAGE_DIR))
        self._private = self._root / DOMAIN / group
        self.removing: dict[str, str] = {}
        self._sizes: dict[Path, tuple[_Owner, int]] | None = None

    def _assigned_owners(self) -> set[_Owner]:
        """Return the owners whose normal host files this worker may use."""
        owners: set[_Owner] = {
            (entry.domain, entry.entry_id)
            for entry in self.hass.config_entries.async_entries()
            if entry.sandbox == self.group
        }
        owners.update((domain, entry_id) for entry_id, domain in self.removing.items())
        owners |= {(domain, None) for domain, _ in owners}
        # The first config flow may need a domain Store before an entry exists.
        owners.update(
            (flow.handler, None)
            for flow in self.hass.config_entries.flow._progress.values()  # noqa: SLF001
            if isinstance(flow, SandboxFlowProxy) and flow.sandbox_group == self.group
        )
        return owners

    def _is_dependency(self, owner: object, owners: set[_Owner]) -> bool:
        """Return if the owner only runs in the worker because others depend on it.

        It works with its defaults there, because its data belongs to the instance on
        the host. Selected integrations are refused instead, so no data is lost.
        """
        domain, entry_id = owner_id = _owner_id(owner)
        if entry_id is not None or owner_id == _WORKER_CORE or owner_id in owners:
            return False
        router = self.hass.config_entries.router
        return router is None or not router.is_remote_domain(domain)

    def _authorize(self, key: str, owner: object, owners: set[_Owner]) -> Path:
        """Return the file for a key that this worker may use."""
        _validate_key(key)
        if (owner_id := _owner_id(owner)) == _WORKER_CORE:
            return self._private / key
        if owner_id not in owners:
            raise HomeAssistantError("store request: owner not assigned to worker")
        return self._root / key

    def _read(self, path: Path, key: str, owner: object) -> bytes | None:
        """Never treat an unverifiable file as absent, even during removal."""
        try:
            with path.open("rb") as file:
                raw = file.read(STORE_MAX_VALUE_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(raw) > STORE_MAX_VALUE_BYTES:
            raise HomeAssistantError("store: value too large")
        data = orjson.loads(raw)
        if (
            not isinstance(data, dict)
            or data.get("key") != key
            or data.get("owner") != owner
        ):
            raise HomeAssistantError("store request: file owner or key mismatch")
        return raw

    async def async_load(self, key: str, owner: object) -> bytes | None:
        """Return the original envelope so Store handles migrations in the worker."""
        owners = self._assigned_owners()
        if self._is_dependency(owner, owners):
            return None
        path = self._authorize(key, owner, owners)
        return await self.hass.async_add_executor_job(self._read, path, key, owner)

    async def async_save(self, key: str, raw: bytes) -> None:
        """Validate the envelope before replacing a file."""
        if len(raw) > STORE_MAX_VALUE_BYTES:
            raise HomeAssistantError("store: value too large")
        data = orjson.loads(raw)
        if (
            not isinstance(data, dict)
            or data.get("key") != key
            or "data" not in data
            or "version" not in data
        ):
            raise HomeAssistantError("store request: invalid envelope")
        await self._async_update(key, data.get("owner"), raw)

    async def async_remove(self, key: str, owner: object) -> None:
        """Remove only this owner's Store."""
        await self._async_update(key, owner, None)

    async def _async_update(self, key: str, owner: object, raw: bytes | None) -> None:
        owners = self._assigned_owners()
        if self._is_dependency(owner, owners):
            return
        path = self._authorize(key, owner, owners)
        if path == self._root / key:
            get_internal_store_manager(self.hass).async_invalidate(key)
        await self.hass.async_add_executor_job(
            self._update, path, key, owner, raw, owners
        )

    def _update(
        self,
        path: Path,
        key: str,
        owner: object,
        raw: bytes | None,
        owners: set[_Owner],
    ) -> None:
        with _WRITE_LOCK:
            existing = self._read(path, key, owner)
            if raw is None:
                if existing is not None:
                    path.unlink()
                    if self._sizes is not None:
                        self._sizes.pop(path, None)
                return
            if self._sizes is None:
                self._sizes = self._store_sizes()
            sizes = [
                size
                for file, (assigned, size) in self._sizes.items()
                if file != path
                and (assigned in owners or file.is_relative_to(self._private))
            ]
            if len(sizes) >= STORE_MAX_KEYS:
                raise HomeAssistantError("store: too many keys")
            if sum(sizes) + len(raw) > STORE_MAX_TOTAL_BYTES:
                raise HomeAssistantError("store: group over quota")
            path.parent.mkdir(parents=True, exist_ok=True)
            write_utf8_file_atomic(str(path), raw, True, mode="wb")
            self._sizes[path] = (_owner_id(owner), len(raw))

    def _store_sizes(self) -> dict[Path, tuple[_Owner, int]]:
        """Index sizes once per worker so quotas survive restarts without a side file."""
        sizes: dict[Path, tuple[_Owner, int]] = {}
        for path in self._root.rglob("*"):
            if not path.is_file():
                continue
            try:
                size = path.stat().st_size
                if size > STORE_MAX_VALUE_BYTES:
                    continue
                data = orjson.loads(path.read_bytes())
                if isinstance(data, dict) and "owner" in data:
                    sizes[path] = (_owner_id(data["owner"]), size)
            except OSError, ValueError, HomeAssistantError:
                continue
        return sizes
