"""Lovelace dashboard support."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
import logging
import os
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, override

import probatio
import yaml

from homeassistant.components import websocket_api
from homeassistant.components.frontend import async_panel_exists
from homeassistant.const import CONF_FILENAME, CONF_ICON, EVENT_LOVELACE_UPDATED
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import collection, storage
from homeassistant.helpers.json import cached_json_fragment, json_fragment
from homeassistant.util.yaml import SECRET_YAML, Secrets, load_yaml_dict

from .const import (
    CONF_ALLOW_SINGLE_WORD,
    CONF_URL_PATH,
    DOMAIN,
    LOVELACE_CONFIG_FILE,
    LOVELACE_DATA,
    MODE_STORAGE,
    MODE_YAML,
    STORAGE_DASHBOARD_CREATE_FIELDS,
    STORAGE_DASHBOARD_UPDATE_FIELDS,
    ConfigNotFound,
)

CONFIG_STORAGE_KEY_DEFAULT = DOMAIN
CONFIG_STORAGE_KEY = "lovelace.{}"
CONFIG_STORAGE_VERSION = 1
DASHBOARDS_STORAGE_KEY = f"{DOMAIN}_dashboards"
DASHBOARDS_STORAGE_VERSION = 1
_LOGGER = logging.getLogger(__name__)


class LovelaceConfig(ABC):
    """Base class for Lovelace config."""

    def __init__(
        self, hass: HomeAssistant, url_path: str | None, config: dict[str, Any] | None
    ) -> None:
        """Initialize Lovelace config."""
        self.hass = hass
        if config:
            self.config: dict[str, Any] | None = {**config, CONF_URL_PATH: url_path}
        else:
            self.config = None

    @property
    def url_path(self) -> str | None:
        """Return url path."""
        return self.config[CONF_URL_PATH] if self.config else None

    @property
    @abstractmethod
    def mode(self) -> str:
        """Return mode of the lovelace config."""

    @abstractmethod
    async def async_get_info(self) -> dict[str, Any]:
        """Return the config info."""

    @abstractmethod
    async def async_load(self, force: bool) -> dict[str, Any]:
        """Load config."""

    async def async_save(self, config: dict[str, Any]) -> None:
        """Save config."""
        raise HomeAssistantError("Not supported")

    async def async_delete(self) -> None:
        """Delete config."""
        raise HomeAssistantError("Not supported")

    @abstractmethod
    async def async_json(self, force: bool) -> json_fragment:
        """Return JSON representation of the config."""

    @callback
    def _config_updated(self) -> None:
        """Fire config updated event."""
        self.hass.bus.async_fire(EVENT_LOVELACE_UPDATED, {"url_path": self.url_path})


class LovelaceStorage(LovelaceConfig):
    """Class to handle Storage based Lovelace config."""

    def __init__(self, hass: HomeAssistant, config: dict[str, Any] | None) -> None:
        """Initialize Lovelace config based on storage helper."""
        if config is None:
            url_path: str | None = None
            storage_key = CONFIG_STORAGE_KEY_DEFAULT
        else:
            url_path = config[CONF_URL_PATH]
            storage_key = CONFIG_STORAGE_KEY.format(config["id"])

        super().__init__(hass, url_path, config)

        self._store = storage.Store[dict[str, Any]](
            hass, CONFIG_STORAGE_VERSION, storage_key, owner=DOMAIN
        )
        self._data: dict[str, Any] | None = None
        self._json_config: json_fragment | None = None

    @property
    @override
    def mode(self) -> str:
        """Return mode of the lovelace config."""
        return MODE_STORAGE

    @override
    async def async_get_info(self) -> dict[str, Any]:
        """Return the Lovelace storage info."""
        data = self._data or await self._load()
        if data["config"] is None:
            return {"mode": "auto-gen"}
        return _config_info(self.mode, data["config"])

    @override
    async def async_load(self, force: bool) -> dict[str, Any]:
        """Load config."""
        if self.hass.config.recovery_mode:
            raise ConfigNotFound

        data = self._data or await self._load()
        if (config := data["config"]) is None:
            raise ConfigNotFound

        return config  # type: ignore[no-any-return]

    @override
    async def async_json(self, force: bool) -> json_fragment:
        """Return JSON representation of the config."""
        if self.hass.config.recovery_mode:
            raise ConfigNotFound
        if self._data is None:
            await self._load()
        return self._json_config or self._async_build_json()

    @override
    async def async_save(self, config: dict[str, Any]) -> None:
        """Save config."""
        if self.hass.config.recovery_mode:
            raise HomeAssistantError("Saving not supported in recovery mode")

        if self._data is None:
            await self._load()
            if TYPE_CHECKING:
                assert self._data is not None
        self._data["config"] = config
        self._json_config = None
        self._config_updated()
        await self._store.async_save(self._data)

    @override
    async def async_delete(self) -> None:
        """Delete config."""
        if self.hass.config.recovery_mode:
            raise HomeAssistantError("Deleting not supported in recovery mode")

        await self._store.async_remove()
        self._data = None
        self._json_config = None
        self._config_updated()

    async def _load(self) -> dict[str, Any]:
        """Load the config."""
        data = await self._store.async_load()
        # A concurrent call can load and change the data first
        if self._data is None:
            self._data = data or {"config": None}
        return self._data

    @callback
    def _async_build_json(self) -> json_fragment:
        """Build JSON representation of the config."""
        if self._data is None or self._data["config"] is None:
            raise ConfigNotFound
        self._json_config = cached_json_fragment(self._data["config"])
        return self._json_config


class LovelaceYAML(LovelaceConfig):
    """Class to handle YAML-based Lovelace config."""

    def __init__(
        self, hass: HomeAssistant, url_path: str | None, config: dict[str, Any] | None
    ) -> None:
        """Initialize the YAML config."""
        super().__init__(hass, url_path, config)

        self.path = hass.config.path(
            config[CONF_FILENAME] if config else LOVELACE_CONFIG_FILE
        )
        self._cache: (
            tuple[dict[str, Any], float, json_fragment, frozenset[str]] | None
        ) = None

    @property
    @override
    def mode(self) -> str:
        """Return mode of the lovelace config."""
        return MODE_YAML

    @override
    async def async_get_info(self) -> dict[str, Any]:
        """Return the YAML storage mode."""
        try:
            config = await self.async_load(False)
        except ConfigNotFound:
            return {
                "mode": self.mode,
                "error": f"{self.path} not found",
            }

        return _config_info(self.mode, config)

    @override
    async def async_load(self, force: bool) -> dict[str, Any]:
        """Load config."""
        config, _json = await self._async_load_or_cached(force)
        return config

    @override
    async def async_json(self, force: bool) -> json_fragment:
        """Return JSON representation of the config."""
        _config, json = await self._async_load_or_cached(force)
        return json

    async def _async_load_or_cached(
        self, force: bool
    ) -> tuple[dict[str, Any], json_fragment]:
        """Load the config or return a cached version."""
        is_updated, config, json = await self.hass.async_add_executor_job(
            self._load_config, force
        )
        if is_updated:
            self._config_updated()
        return config, json

    def _load_config(self, force: bool) -> tuple[bool, dict[str, Any], json_fragment]:
        """Load the actual config."""
        # Check for a cached version of the config
        if not force and self._cache is not None:
            config, last_update, json, referenced_files = self._cache
            if config and not _any_file_modified_since(referenced_files, last_update):
                return False, config, json

        is_updated = self._cache is not None

        # Taken before anything is read: an edit made while loading must not be
        # masked by a timestamp captured afterwards. Erring this way costs at
        # most one extra reload.
        last_update = time.time()

        try:
            config = load_yaml_dict(
                self.path, Secrets(Path(self.hass.config.config_dir))
            )
        except FileNotFoundError:
            raise ConfigNotFound from None

        json = cached_json_fragment(config)
        self._cache = (config, last_update, json, _referenced_files(self.path))
        return is_updated, config, json


_INCLUDE_FILE_TAGS = frozenset({"!include"})
_INCLUDE_DIR_TAGS = frozenset(
    {
        "!include_dir_list",
        "!include_dir_merge_list",
        "!include_dir_merge_named",
        "!include_dir_named",
    }
)


def _nearest_existing_dir(path: str) -> str:
    """Return the closest ancestor of a path that exists."""
    while not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def _walk_include_dir(directory: str) -> Iterator[tuple[str, list[str]]]:
    """Yield each directory an ``!include_dir_*`` tag walks and its YAML files."""
    for root, dirs, filenames in os.walk(directory, topdown=True):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        yield (
            root,
            [
                os.path.join(root, basename)
                for basename in sorted(filenames)
                if not basename.startswith(".")
                and basename.endswith(".yaml")
                and basename != SECRET_YAML
            ],
        )


def _track(path: str, files: set[str]) -> None:
    """Track a path the way the loader reaches it.

    The resolved name catches edits to what is actually read. Every symlink on
    the way is tracked as well, under its own canonical name, because deleting
    a link or pointing it at another, older file leaves the old target's mtime
    untouched; only the link's own mtime (or its absence) reveals it.
    """
    files.add(os.path.realpath(path))
    prefix = ""
    for part in path.split(os.sep):
        prefix = os.path.join(prefix, part) if prefix else part or os.sep
        if os.path.islink(prefix):
            files.add(
                os.path.join(
                    os.path.realpath(os.path.dirname(prefix)),
                    os.path.basename(prefix),
                )
            )


def _scan_includes(
    node: yaml.nodes.Node,
    directory: str,
    files: set[str],
    visited: set[tuple[str, str]],
    seen: set[int],
) -> None:
    """Walk a composed YAML node tree, following ``!include`` style tags.

    Paths are joined exactly as the loader joins them and left to the
    filesystem to resolve, so ``link/../x.yaml`` follows a symlinked ``link``
    the way the loader does.
    """
    if isinstance(node, yaml.nodes.ScalarNode):
        if node.tag in _INCLUDE_FILE_TAGS:
            _collect_include_graph(os.path.join(directory, node.value), files, visited)
        elif node.tag in _INCLUDE_DIR_TAGS:
            location = os.path.join(directory, node.value)
            # Track the directory itself: adding or removing a file changes its
            # mtime, which the remaining files cannot reveal. A directory that
            # does not exist yet is loaded as empty, so track the nearest
            # existing ancestor instead: creating it changes that ancestor.
            _track(_nearest_existing_dir(location), files)
            for root, filenames in _walk_include_dir(location):
                _track(root, files)
                for filename in filenames:
                    _collect_include_graph(filename, files, visited)
        return

    # Anchors and aliases make the composed tree a graph: a merge key such as
    # ``view: &v {<<: *v}`` refers back to its own node. Visit each node once.
    if id(node) in seen:
        return
    seen.add(id(node))

    if isinstance(node, yaml.nodes.SequenceNode):
        for child in node.value:
            _scan_includes(child, directory, files, visited, seen)
    elif isinstance(node, yaml.nodes.MappingNode):
        for key, value in node.value:
            _scan_includes(key, directory, files, visited, seen)
            _scan_includes(value, directory, files, visited, seen)


def _collect_include_graph(
    path: str, files: set[str], visited: set[tuple[str, str]]
) -> None:
    """Add a file and, recursively, everything it includes.

    The file is composed rather than loaded, so no constructor runs and no
    secret is resolved; only the tags are inspected. This does not rely on the
    loaded values carrying ``__config_file__``, which scalars cannot do.
    """
    directory = os.path.dirname(path)
    # A file's includes resolve against the directory it was reached through,
    # so one file reached through two symlinked directories is scanned once
    # for each. Resolving both halves still ends include cycles, and makes
    # ``a/../b.yaml`` and ``b.yaml`` the same visit.
    identity = (os.path.realpath(path), os.path.realpath(directory))
    if identity in visited:
        return
    visited.add(identity)
    _track(path, files)

    try:
        with open(path, encoding="utf-8") as config_file:
            node = yaml.compose(config_file, Loader=yaml.SafeLoader)
    except OSError, yaml.YAMLError:
        # Unreadable or invalid: loading will raise separately, and the file is
        # already tracked so a later fix to it still invalidates the cache.
        return

    if node is not None:
        _scan_includes(node, directory, files, visited, set())


def _referenced_files(path: str) -> frozenset[str]:
    """Return the paths a dashboard is built from, including the root file."""
    files: set[str] = set()
    _collect_include_graph(path, files, set())
    return frozenset(files)


def _any_file_modified_since(files: frozenset[str], last_update: float) -> bool:
    """Return if any of the paths changed since the config was cached.

    A symlink is checked as well as its target: re-pointing a link changes
    only the link's own mtime.
    """
    for file in files:
        try:
            if os.path.getmtime(file) >= last_update or (
                os.path.islink(file) and os.lstat(file).st_mtime >= last_update
            ):
                return True
        except OSError:
            # The path vanished or became unreadable; reload to surface it.
            return True
    return False


def _config_info(mode: str, config: dict[str, Any]) -> dict[str, Any]:
    """Generate info about the config."""
    return {
        "mode": mode,
        "views": len(config.get("views", [])),
    }


class DashboardsCollection(collection.DictStorageCollection):
    """Collection of dashboards."""

    CREATE_SCHEMA = probatio.Schema(STORAGE_DASHBOARD_CREATE_FIELDS)
    UPDATE_SCHEMA = probatio.Schema(STORAGE_DASHBOARD_UPDATE_FIELDS)

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the dashboards collection."""
        super().__init__(
            storage.Store(
                hass, DASHBOARDS_STORAGE_VERSION, DASHBOARDS_STORAGE_KEY, owner=DOMAIN
            ),
        )

    @override
    async def _process_create_data(self, data: dict) -> dict:
        """Validate the config is valid."""
        url_path = data[CONF_URL_PATH]

        allow_single_word = data.pop(CONF_ALLOW_SINGLE_WORD, False)

        if not allow_single_word and "-" not in url_path:
            raise probatio.Invalid("Url path needs to contain a hyphen (-)")

        if async_panel_exists(self.hass, url_path):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="url_already_exists",
                translation_placeholders={"url": url_path},
            )

        return self.CREATE_SCHEMA(data)  # type: ignore[no-any-return]

    @callback
    @override
    def _get_suggested_id(self, info: dict) -> str:
        """Suggest an ID based on the config."""
        return info[CONF_URL_PATH]  # type: ignore[no-any-return]

    @override
    async def _update_data(self, item: dict, update_data: dict) -> dict:
        """Return a new updated data object."""
        update_data = self.UPDATE_SCHEMA(update_data)
        updated = {**item, **update_data}

        if CONF_ICON in updated and updated[CONF_ICON] is None:
            updated.pop(CONF_ICON)

        return updated


class DashboardsCollectionWebSocket(collection.DictStorageCollectionWebsocket):
    """Class to expose storage collection management over websocket."""

    @callback
    @override
    def ws_list_item(
        self,
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        msg: dict[str, Any],
    ) -> None:
        """Send Lovelace UI resources over WebSocket connection."""
        connection.send_result(
            msg["id"],
            [
                dashboard.config
                for dashboard in hass.data[LOVELACE_DATA].dashboards.values()
                if dashboard.config
            ],
        )
