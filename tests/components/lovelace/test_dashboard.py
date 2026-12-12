"""Test the Lovelace initialization."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
import os
from pathlib import Path
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import assert_setup_component, async_capture_events
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import frontend
from homeassistant.components.lovelace import DOMAIN, dashboard
from homeassistant.const import EVENT_LOVELACE_UPDATED
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
def mock_onboarding_done() -> Generator[MagicMock]:
    """Mock that Home Assistant is currently onboarding.

    Enabled to prevent creating default dashboards during test execution.
    """
    with patch(
        "homeassistant.components.onboarding.async_is_onboarded",
        return_value=True,
    ) as mock_onboarding:
        yield mock_onboarding


async def test_lovelace_from_storage_new_installation(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test new installation has default lovelace panel but no dashboard entry."""
    assert await async_setup_component(hass, DOMAIN, {})

    # Default lovelace panel is registered for backward compatibility
    assert "lovelace" in hass.data[frontend.DATA_PANELS]

    client = await hass_ws_client(hass)

    # Dashboards list should be empty (no dashboard entry created)
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == []


async def test_lovelace_from_storage_migration(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test we migrate existing lovelace config from storage to dashboard."""
    # Pre-populate storage with existing lovelace config
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Home"}]}},
    }

    assert await async_setup_component(hass, DOMAIN, {})

    # After migration, lovelace panel should be registered as a dashboard
    assert "lovelace" in hass.data[frontend.DATA_PANELS]
    assert hass.data[frontend.DATA_PANELS]["lovelace"].config == {"mode": "storage"}

    client = await hass_ws_client(hass)

    # Dashboard should be in the list
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 1
    assert response["result"][0]["url_path"] == "lovelace"
    assert response["result"][0]["title"] == "Overview"

    # Fetch migrated config
    await client.send_json({"id": 6, "type": "lovelace/config", "url_path": "lovelace"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"views": [{"title": "Home"}]}

    # Old storage key should be gone, new one should exist
    assert dashboard.CONFIG_STORAGE_KEY_DEFAULT not in hass_storage
    assert dashboard.CONFIG_STORAGE_KEY.format("lovelace") in hass_storage

    # Store new config
    events = async_capture_events(hass, EVENT_LOVELACE_UPDATED)

    await client.send_json(
        {
            "id": 7,
            "type": "lovelace/config/save",
            "url_path": "lovelace",
            "config": {"yo": "hello"},
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert hass_storage[dashboard.CONFIG_STORAGE_KEY.format("lovelace")]["data"] == {
        "config": {"yo": "hello"}
    }
    assert len(events) == 1

    # Load new config
    await client.send_json({"id": 8, "type": "lovelace/config", "url_path": "lovelace"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"yo": "hello"}

    # Test with recovery mode
    hass.config.recovery_mode = True
    await client.send_json({"id": 9, "type": "lovelace/config", "url_path": "lovelace"})
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "config_not_found"

    await client.send_json(
        {
            "id": 10,
            "type": "lovelace/config/save",
            "url_path": "lovelace",
            "config": {"yo": "hello"},
        }
    )
    response = await client.receive_json()
    assert not response["success"]

    await client.send_json(
        {"id": 11, "type": "lovelace/config/delete", "url_path": "lovelace"}
    )
    response = await client.receive_json()
    assert not response["success"]


async def test_lovelace_dashboard_deleted_re_registers_panel(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test deleting the lovelace dashboard re-registers the default panel."""
    # Pre-populate storage with existing lovelace config (triggers migration)
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Home"}]}},
    }

    assert await async_setup_component(hass, DOMAIN, {})

    # After migration, lovelace panel should be registered as a dashboard
    assert "lovelace" in hass.data[frontend.DATA_PANELS]

    client = await hass_ws_client(hass)

    # Dashboard should be in the list
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 1
    dashboard_id = response["result"][0]["id"]

    # Delete the lovelace dashboard
    await client.send_json(
        {"id": 6, "type": "lovelace/dashboards/delete", "dashboard_id": dashboard_id}
    )
    response = await client.receive_json()
    assert response["success"]

    # Dashboard should be gone from the list
    await client.send_json({"id": 7, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == []

    # But the lovelace panel should still be registered (re-registered as default)
    assert "lovelace" in hass.data[frontend.DATA_PANELS]


async def test_lovelace_migration_completes_when_both_files_exist(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration completes when both old and new storage files exist."""
    # Pre-populate both old and new storage (simulating incomplete migration)
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Old"}]}},
    }
    hass_storage[dashboard.CONFIG_STORAGE_KEY.format("lovelace")] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY.format("lovelace"),
        "data": {"config": {"views": [{"title": "New"}]}},
    }

    with patch("homeassistant.components.lovelace.os.rename") as mock_rename:
        assert await async_setup_component(hass, DOMAIN, {})

    # Old file should be renamed as backup
    old_path = hass.config.path(".storage", dashboard.CONFIG_STORAGE_KEY_DEFAULT)
    mock_rename.assert_called_once_with(old_path, old_path + "_old")

    # Dashboard should be created, completing the incomplete migration
    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 1
    assert response["result"][0]["url_path"] == "lovelace"

    # New storage data should be preserved (not overwritten with old data)
    await client.send_json({"id": 6, "type": "lovelace/config", "url_path": "lovelace"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"views": [{"title": "New"}]}


async def test_lovelace_migration_skipped_for_yaml_dashboard(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test migration is skipped when YAML defines the default dashboard."""
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Old"}]}},
    }

    with patch("homeassistant.components.lovelace.os.rename") as mock_rename:
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                "lovelace": {
                    "dashboards": {
                        "lovelace": {
                            "mode": "yaml",
                            "filename": "ui-lovelace.yaml",
                            "title": "Overview",
                        }
                    }
                }
            },
        )

    mock_rename.assert_not_called()
    assert "Failed to create dashboard entry during migration" not in caplog.text
    assert hass.data[frontend.DATA_PANELS]["lovelace"].config == {"mode": "yaml"}

    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert [item["mode"] for item in response["result"]] == ["yaml"]


async def test_lovelace_migration_skipped_when_already_migrated(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration is skipped when dashboard already exists."""
    # Pre-populate dashboards with existing lovelace dashboard
    hass_storage[dashboard.DASHBOARDS_STORAGE_KEY] = {
        "version": 1,
        "key": dashboard.DASHBOARDS_STORAGE_KEY,
        "data": {
            "items": [
                {
                    "id": "lovelace",
                    "url_path": "lovelace",
                    "title": "Overview",
                    "icon": "mdi:view-dashboard",
                    "show_in_sidebar": True,
                    "require_admin": False,
                    "mode": "storage",
                }
            ]
        },
    }
    hass_storage[dashboard.CONFIG_STORAGE_KEY.format("lovelace")] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY.format("lovelace"),
        "data": {"config": {"views": [{"title": "Home"}]}},
    }
    # Also have old file (should be ignored since dashboard exists)
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Old"}]}},
    }

    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    # Only the pre-existing dashboard, no duplicate
    assert len(response["result"]) == 1
    assert response["result"][0]["url_path"] == "lovelace"

    # Old storage should still exist (not touched)
    assert dashboard.CONFIG_STORAGE_KEY_DEFAULT in hass_storage


async def test_lovelace_from_yaml(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we load lovelace config from yaml."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "lovelace": {
                "dashboards": {
                    "lovelace": {
                        "mode": "yaml",
                        "filename": "ui-lovelace.yaml",
                        "title": "Overview",
                    }
                }
            }
        },
    )
    assert hass.data[frontend.DATA_PANELS]["lovelace"].config == {"mode": "yaml"}

    client = await hass_ws_client(hass)

    # Fetch data
    await client.send_json({"id": 5, "type": "lovelace/config"})
    response = await client.receive_json()
    assert not response["success"]

    assert response["error"]["code"] == "config_not_found"

    # Store new config not allowed
    await client.send_json(
        {"id": 6, "type": "lovelace/config/save", "config": {"yo": "hello"}}
    )
    response = await client.receive_json()
    assert not response["success"]

    # Patch data
    events = async_capture_events(hass, EVENT_LOVELACE_UPDATED)

    with patch(
        "homeassistant.components.lovelace.dashboard.load_yaml_dict",
        return_value={"hello": "yo"},
    ):
        await client.send_json({"id": 7, "type": "lovelace/config"})
        response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"hello": "yo"}

    assert len(events) == 0

    # Fake new data to see we fire event
    with patch(
        "homeassistant.components.lovelace.dashboard.load_yaml_dict",
        return_value={"hello": "yo2"},
    ):
        await client.send_json({"id": 8, "type": "lovelace/config", "force": True})
        response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"hello": "yo2"}

    assert len(events) == 1

    # Make sure when the mtime changes, we reload the config
    with (
        patch(
            "homeassistant.components.lovelace.dashboard.load_yaml_dict",
            return_value={"hello": "yo3"},
        ),
        patch(
            "homeassistant.components.lovelace.dashboard.os.path.getmtime",
            return_value=time.time(),
        ),
    ):
        await client.send_json({"id": 9, "type": "lovelace/config", "force": False})
        response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"hello": "yo3"}

    assert len(events) == 2

    # If the mtime is lower, preserve the cache
    with (
        patch(
            "homeassistant.components.lovelace.dashboard.load_yaml_dict",
            return_value={"hello": "yo4"},
        ),
        patch(
            "homeassistant.components.lovelace.dashboard.os.path.getmtime",
            return_value=0,
        ),
    ):
        await client.send_json({"id": 10, "type": "lovelace/config", "force": False})
        response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"hello": "yo3"}

    assert len(events) == 2


def _write(path: Path, content: str) -> None:
    """Write a config file, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


async def test_referenced_files_follows_real_includes(tmp_path: Path) -> None:
    """Test the include graph is resolved from real files."""
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"
    scalar = tmp_path / "lovelace" / "enabled.yaml"
    in_dir = tmp_path / "views" / "power.yaml"
    hidden = tmp_path / "views" / ".hidden.yaml"

    _write(
        root,
        "views:\n  - !include lovelace/garage.yaml\nextra: !include_dir_list views\n",
    )
    _write(view, "title: Garage\npanel: !include enabled.yaml\n")
    _write(scalar, "true\n")
    _write(in_dir, "title: Power\n")
    _write(hidden, "title: Hidden\n")

    files = dashboard._referenced_files(str(root))

    assert str(root) in files
    assert str(view) in files
    assert str(scalar) in files, "a scalar !include must still be tracked"
    assert str(in_dir) in files, "!include_dir_list contents must be tracked"
    assert str(hidden) not in files, "dot files are skipped by the loader"


YAML_DASHBOARD = "test-yaml"

type LoadDashboard = Callable[[], Awaitable[dict[str, Any]]]


@pytest.fixture
async def load_dashboard(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, tmp_path: Path
) -> AsyncGenerator[LoadDashboard]:
    """Set up a YAML dashboard in a real config directory.

    The returned function reads the dashboard the way the frontend does,
    through the ``lovelace/config`` websocket command, so every load goes
    through the executor, the dashboard's cache and its update event.
    """
    with patch.object(hass.config, "config_dir", str(tmp_path)):
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                "lovelace": {
                    "dashboards": {
                        YAML_DASHBOARD: {
                            "mode": "yaml",
                            "filename": "ui-lovelace.yaml",
                            "title": "Test",
                            "show_in_sidebar": False,
                        }
                    }
                }
            },
        )
        client = await hass_ws_client(hass)

        async def load() -> dict[str, Any]:
            await client.send_json_auto_id(
                {"type": "lovelace/config", "url_path": YAML_DASHBOARD}
            )
            return await client.receive_json()

        yield load


async def _read_config(load_dashboard: LoadDashboard) -> dict[str, Any]:
    """Load the dashboard and return its config, failing on an error."""
    response = await load_dashboard()
    assert response["success"], response
    return response["result"]


async def test_yaml_dashboard_reloads_when_included_file_changes(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test editing an included file invalidates the cache."""
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"
    _write(root, "views:\n  - !include lovelace/garage.yaml\n")
    _write(view, "title: original\n")

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "original"

    events = async_capture_events(hass, EVENT_LOVELACE_UPDATED)
    root_mtime = root.stat().st_mtime
    await asyncio.sleep(0.01)
    _write(view, "title: updated\n")
    os.utime(view, (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "updated"
    assert [event.data for event in events] == [{"url_path": YAML_DASHBOARD}]


async def test_yaml_dashboard_reloads_when_scalar_include_changes(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test a scalar !include is tracked even though it carries no annotation."""
    root = tmp_path / "ui-lovelace.yaml"
    flag = tmp_path / "flag.yaml"
    _write(root, "views: []\npanel: !include flag.yaml\n")
    _write(flag, "true\n")

    config = await _read_config(load_dashboard)
    assert config["panel"] is True

    root_mtime = root.stat().st_mtime
    _write(flag, "false\n")
    os.utime(flag, (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert config["panel"] is False


async def test_yaml_dashboard_reloads_when_file_added_to_include_dir(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test a file added to an included directory invalidates the cache."""
    root = tmp_path / "ui-lovelace.yaml"
    views = tmp_path / "views"
    _write(root, "views: !include_dir_list views\n")
    _write(views / "garage.yaml", "title: Garage\n")

    config = await _read_config(load_dashboard)
    assert len(config["views"]) == 1

    root_mtime = root.stat().st_mtime
    _write(views / "power.yaml", "title: Power\n")
    os.utime(views / "power.yaml", (root_mtime + 10, root_mtime + 10))
    os.utime(views, (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert len(config["views"]) == 2


@pytest.mark.parametrize("depth", [3, 5, 10])
async def test_yaml_dashboard_reloads_on_nested_include(
    hass: HomeAssistant,
    tmp_path: Path,
    load_dashboard: LoadDashboard,
    depth: int,
) -> None:
    """Test includes are followed through several levels of nesting."""
    root = tmp_path / "ui-lovelace.yaml"

    # Each level lives one directory deeper and is included by a path relative
    # to the file that includes it, not to the dashboard file.
    levels = [
        tmp_path.joinpath(*[f"level{i}" for i in range(1, n + 1)], f"{n}.yaml")
        for n in range(1, depth + 1)
    ]

    _write(root, "views: !include level1/1.yaml\n")
    for index, path in enumerate(levels[:-1], start=2):
        _write(path, f"- title: Level\n  sub: !include level{index}/{index}.yaml\n")
    _write(levels[-1], "value: original\n")

    files = dashboard._referenced_files(str(root))
    assert {str(root), *(str(path) for path in levels)} <= files

    def deepest(config: dict[str, Any]) -> Any:
        """Walk down to the innermost included value."""
        node: Any = config["views"]
        while isinstance(node, list) or "value" not in node:
            node = node[0]["sub"] if isinstance(node, list) else node
        return node["value"]

    config = await _read_config(load_dashboard)
    assert deepest(config) == "original"

    # Touch only the deepest file; the dashboard file is left alone.
    root_mtime = root.stat().st_mtime
    _write(levels[-1], "value: updated\n")
    os.utime(levels[-1], (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert deepest(config) == "updated"


async def test_yaml_dashboard_follows_nested_include_dirs(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test directory includes recurse and may themselves contain directory includes."""
    root = tmp_path / "ui-lovelace.yaml"
    views = tmp_path / "views"
    nested_view = views / "sub" / "b.yaml"
    panel = tmp_path / "panels" / "panel.yaml"
    items = tmp_path / "panels" / "items"

    _write(root, "views: !include_dir_list views\nextra: !include panels/panel.yaml\n")
    _write(views / "a.yaml", "title: A\n")
    _write(nested_view, "title: B\n")
    # A directory include reached through a file that was itself included.
    _write(panel, "items: !include_dir_named items\n")
    _write(items / "d.yaml", "title: D\n")

    files = dashboard._referenced_files(str(root))

    # Directories are tracked so that added files are noticed.
    assert str(views) in files
    assert str(views / "sub") in files, "!include_dir_* must recurse into subdirs"
    assert str(items) in files
    # ...as are the files themselves, at every level.
    assert str(views / "a.yaml") in files
    assert str(nested_view) in files
    assert str(panel) in files
    assert str(items / "d.yaml") in files

    config = await _read_config(load_dashboard)
    assert config["extra"]["items"]["d"]["title"] == "D"

    # Editing a file two directory-includes deep invalidates the cache.
    root_mtime = root.stat().st_mtime
    _write(items / "d.yaml", "title: updated\n")
    os.utime(items / "d.yaml", (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert config["extra"]["items"]["d"]["title"] == "updated"

    # Adding a file to that nested directory is noticed too.
    _write(items / "e.yaml", "title: E\n")
    os.utime(items / "e.yaml", (root_mtime + 20, root_mtime + 20))
    os.utime(items, (root_mtime + 20, root_mtime + 20))

    config = await _read_config(load_dashboard)
    assert config["extra"]["items"]["e"]["title"] == "E"


async def test_yaml_dashboard_follows_absolute_include(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test an include given as an absolute path is tracked."""
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"

    _write(root, f"views:\n  - !include {view}\n")
    _write(view, "title: original\n")

    assert str(view) in dashboard._referenced_files(str(root))

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "original"

    root_mtime = root.stat().st_mtime
    _write(view, "title: updated\n")
    os.utime(view, (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "updated"


async def test_yaml_dashboard_reloads_when_include_dir_created(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test creating a not-yet-existing include directory invalidates the cache."""
    root = tmp_path / "ui-lovelace.yaml"
    views = tmp_path / "views"
    _write(root, "views: !include_dir_list views\n")

    # The directory does not exist yet, so the dashboard loads as empty.
    config = await _read_config(load_dashboard)
    assert config["views"] == []

    # Its nearest existing ancestor is tracked in its place.
    assert str(tmp_path) in dashboard._referenced_files(str(root))

    root_mtime = root.stat().st_mtime
    _write(views / "garage.yaml", "title: Garage\n")
    os.utime(views / "garage.yaml", (root_mtime + 10, root_mtime + 10))
    os.utime(views, (root_mtime + 10, root_mtime + 10))
    os.utime(tmp_path, (root_mtime + 10, root_mtime + 10))
    assert root.stat().st_mtime == root_mtime

    config = await _read_config(load_dashboard)
    assert len(config["views"]) == 1


async def test_yaml_dashboard_does_not_mask_edit_made_while_loading(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test an edit made during a load is not masked by the cache timestamp."""
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"
    _write(root, "views:\n  - !include lovelace/garage.yaml\n")
    _write(view, "title: original\n")

    real_load = dashboard.load_yaml_dict

    def load_then_edit(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Simulate the file changing after it is read but before caching."""
        loaded = real_load(*args, **kwargs)
        _write(view, "title: updated\n")
        os.utime(view, (time.time(), time.time()))
        return loaded

    with patch.object(dashboard, "load_yaml_dict", side_effect=load_then_edit):
        config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "original"

    # The edit landed after the timestamp was taken, so it must be picked up.
    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "updated"


async def test_yaml_dashboard_normalises_include_paths(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test a file reached by different spellings is tracked once."""
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"

    # The same file, reached directly and via a parent-relative detour.
    _write(
        root,
        "views:\n"
        "  - !include lovelace/garage.yaml\n"
        "  - !include lovelace/../lovelace/garage.yaml\n",
    )
    _write(view, "title: original\n")

    files = dashboard._referenced_files(str(root))
    assert str(view) in files
    assert not any(".." in path for path in files)

    config = await _read_config(load_dashboard)
    assert config["views"][1]["title"] == "original"

    root_mtime = root.stat().st_mtime
    _write(view, "title: updated\n")
    os.utime(view, (root_mtime + 10, root_mtime + 10))

    config = await _read_config(load_dashboard)
    assert config["views"][1]["title"] == "updated"


async def test_yaml_dashboard_scans_recursive_merge_anchor(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test a self-referencing anchor does not break the include scan.

    The loader turns it into an ordinary mapping, but the composed node refers
    back to itself, so a scan that does not track visited nodes never ends.
    """
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"
    _write(
        root,
        "base: &v {<<: *v, title: Base}\nviews:\n  - !include lovelace/garage.yaml\n",
    )
    _write(view, "title: original\n")

    config = await _read_config(load_dashboard)
    assert config["base"]["title"] == "Base"
    assert config["views"][0]["title"] == "original"

    root_mtime = root.stat().st_mtime
    _write(view, "title: updated\n")
    os.utime(view, (root_mtime + 10, root_mtime + 10))

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "updated"


async def test_yaml_dashboard_follows_include_through_symlink(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test ``link/..`` is resolved through a symlinked ``link``, as the loader does.

    Normalising the path textually would track ``view.yaml`` beside the
    dashboard instead of the file that is actually read.
    """
    root = tmp_path / "ui-lovelace.yaml"
    target = tmp_path / "elsewhere" / "nested"
    target.mkdir(parents=True)
    (tmp_path / "link").symlink_to(target, target_is_directory=True)
    decoy = tmp_path / "view.yaml"
    real = tmp_path / "elsewhere" / "view.yaml"
    _write(root, "views:\n  - !include link/../view.yaml\n")
    _write(decoy, "title: decoy\n")
    _write(real, "title: original\n")

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "original"

    files = dashboard._referenced_files(str(root))
    assert str(real) in files
    assert str(decoy) not in files

    root_mtime = root.stat().st_mtime
    _write(real, "title: updated\n")
    os.utime(real, (root_mtime + 10, root_mtime + 10))

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "updated"


async def test_yaml_dashboard_tracks_includes_per_symlinked_directory(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test one file reached through two directories resolves includes in each.

    The loader resolves ``!include settings.yaml`` against the directory the
    file was reached through, so both siblings are read and both must count.
    """
    root = tmp_path / "ui-lovelace.yaml"
    shared = tmp_path / "shared" / "view.yaml"
    _write(shared, "settings: !include settings.yaml\n")
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "view.yaml").symlink_to(shared)
        _write(tmp_path / name / "settings.yaml", f"title: {name}\n")
    _write(root, "views:\n  - !include a/view.yaml\n  - !include b/view.yaml\n")

    config = await _read_config(load_dashboard)
    assert [view["settings"]["title"] for view in config["views"]] == ["a", "b"]

    second = tmp_path / "b" / "settings.yaml"
    root_mtime = root.stat().st_mtime
    _write(second, "title: updated\n")
    os.utime(second, (root_mtime + 10, root_mtime + 10))

    config = await _read_config(load_dashboard)
    assert config["views"][1]["settings"]["title"] == "updated"


async def test_yaml_dashboard_reloads_when_symlink_repointed(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test pointing an included symlink at an older file invalidates the cache."""
    root = tmp_path / "ui-lovelace.yaml"
    link = tmp_path / "view.yaml"
    first = tmp_path / "first.yaml"
    second = tmp_path / "second.yaml"
    _write(root, "views:\n  - !include view.yaml\n")
    _write(first, "title: first\n")
    _write(second, "title: second\n")
    link.symlink_to(first)

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "first"

    # The new target predates the cache; only the link itself is new.
    root_mtime = root.stat().st_mtime
    os.utime(second, (root_mtime - 10, root_mtime - 10))
    link.unlink()
    link.symlink_to(second)
    os.utime(link, (root_mtime + 10, root_mtime + 10), follow_symlinks=False)

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "second"


async def test_yaml_dashboard_reloads_when_include_dir_symlink_removed(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test removing a symlinked include directory reloads its views as empty."""
    root = tmp_path / "ui-lovelace.yaml"
    real_views = tmp_path / "real_views"
    _write(root, "views: !include_dir_list views\n")
    _write(real_views / "garage.yaml", "title: Garage\n")
    (tmp_path / "views").symlink_to(real_views, target_is_directory=True)

    config = await _read_config(load_dashboard)
    assert len(config["views"]) == 1

    # The target directory and its file stay untouched.
    (tmp_path / "views").unlink()

    config = await _read_config(load_dashboard)
    assert config["views"] == []


async def test_yaml_dashboard_reloads_when_included_file_removed(
    hass: HomeAssistant, tmp_path: Path, load_dashboard: LoadDashboard
) -> None:
    """Test a removed included file forces a reload."""
    root = tmp_path / "ui-lovelace.yaml"
    view = tmp_path / "lovelace" / "garage.yaml"
    _write(root, "views:\n  - !include lovelace/garage.yaml\n")
    _write(view, "title: original\n")

    config = await _read_config(load_dashboard)
    assert config["views"][0]["title"] == "original"

    view.unlink()

    response = await load_dashboard()
    assert not response["success"]
    assert response["error"]["code"] == "error"


@pytest.mark.parametrize("url_path", ["test-panel", "test-panel-no-sidebar"])
async def test_dashboard_from_yaml(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, url_path
) -> None:
    """Test we load lovelace dashboard config from yaml."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "lovelace": {
                "dashboards": {
                    "test-panel": {
                        "mode": "yaml",
                        "filename": "bla.yaml",
                        "title": "Test Panel",
                        "icon": "mdi:test-icon",
                        "show_in_sidebar": False,
                        "require_admin": True,
                    },
                    "test-panel-no-sidebar": {
                        "title": "Title No Sidebar",
                        "mode": "yaml",
                        "filename": "bla2.yaml",
                    },
                }
            }
        },
    )
    assert hass.data[frontend.DATA_PANELS]["test-panel"].config == {"mode": "yaml"}
    assert hass.data[frontend.DATA_PANELS]["test-panel-no-sidebar"].config == {
        "mode": "yaml"
    }

    client = await hass_ws_client(hass)

    # List dashboards
    await client.send_json({"id": 4, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 2
    with_sb, without_sb = response["result"]

    assert with_sb["mode"] == "yaml"
    assert with_sb["filename"] == "bla.yaml"
    assert with_sb["title"] == "Test Panel"
    assert with_sb["icon"] == "mdi:test-icon"
    assert with_sb["show_in_sidebar"] is False
    assert with_sb["require_admin"] is True
    assert with_sb["url_path"] == "test-panel"

    assert without_sb["mode"] == "yaml"
    assert without_sb["filename"] == "bla2.yaml"
    assert without_sb["show_in_sidebar"] is True
    assert without_sb["require_admin"] is False
    assert without_sb["url_path"] == "test-panel-no-sidebar"

    # Fetch data
    await client.send_json({"id": 5, "type": "lovelace/config", "url_path": url_path})
    response = await client.receive_json()
    assert not response["success"]

    assert response["error"]["code"] == "config_not_found"

    # Store new config not allowed
    await client.send_json(
        {
            "id": 6,
            "type": "lovelace/config/save",
            "config": {"yo": "hello"},
            "url_path": url_path,
        }
    )
    response = await client.receive_json()
    assert not response["success"]

    # Patch data
    events = async_capture_events(hass, EVENT_LOVELACE_UPDATED)

    with patch(
        "homeassistant.components.lovelace.dashboard.load_yaml_dict",
        return_value={"hello": "yo"},
    ):
        await client.send_json(
            {"id": 7, "type": "lovelace/config", "url_path": url_path}
        )
        response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"hello": "yo"}

    assert len(events) == 0

    # Fake new data to see we fire event
    with patch(
        "homeassistant.components.lovelace.dashboard.load_yaml_dict",
        return_value={"hello": "yo2"},
    ):
        await client.send_json(
            {"id": 8, "type": "lovelace/config", "force": True, "url_path": url_path}
        )
        response = await client.receive_json()

    assert response["success"]
    assert response["result"] == {"hello": "yo2"}

    assert len(events) == 1


async def test_wrong_key_dashboard_from_yaml(hass: HomeAssistant) -> None:
    """Test we don't load lovelace dashboard without hyphen config from yaml."""
    with assert_setup_component(0, "lovelace"):
        assert not await async_setup_component(
            hass,
            DOMAIN,
            {
                "lovelace": {
                    "dashboards": {
                        "testpanel": {
                            "mode": "yaml",
                            "filename": "bla.yaml",
                            "title": "Test Panel",
                            "icon": "mdi:test-icon",
                            "show_in_sidebar": False,
                            "require_admin": True,
                        }
                    }
                }
            },
        )


async def test_storage_dashboards(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test we load lovelace config from storage."""
    assert await async_setup_component(hass, DOMAIN, {})

    # Default lovelace panel is registered for backward compatibility
    assert "lovelace" in hass.data[frontend.DATA_PANELS]

    client = await hass_ws_client(hass)

    # Fetch data
    await client.send_json({"id": 5, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == []

    # Add a wrong dashboard (no hyphen)
    await client.send_json(
        {
            "id": 6,
            "type": "lovelace/dashboards/create",
            "url_path": "path",
            "title": "Test path without hyphen",
        }
    )
    response = await client.receive_json()
    assert not response["success"]

    # Add a dashboard
    await client.send_json(
        {
            "id": 7,
            "type": "lovelace/dashboards/create",
            "url_path": "created-url-path",
            "require_admin": True,
            "title": "New Title",
            "icon": "mdi:map",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["require_admin"] is True
    assert response["result"]["title"] == "New Title"
    assert response["result"]["icon"] == "mdi:map"

    dashboard_id = response["result"]["id"]

    assert "created-url-path" in hass.data[frontend.DATA_PANELS]

    await client.send_json({"id": 8, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 1
    assert response["result"][0]["mode"] == "storage"
    assert response["result"][0]["title"] == "New Title"
    assert response["result"][0]["icon"] == "mdi:map"
    assert response["result"][0]["show_in_sidebar"] is True
    assert response["result"][0]["require_admin"] is True

    # Fetch config
    await client.send_json(
        {"id": 9, "type": "lovelace/config", "url_path": "created-url-path"}
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "config_not_found"

    # Store new config
    events = async_capture_events(hass, EVENT_LOVELACE_UPDATED)

    await client.send_json(
        {
            "id": 10,
            "type": "lovelace/config/save",
            "url_path": "created-url-path",
            "config": {"yo": "hello"},
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert hass_storage[dashboard.CONFIG_STORAGE_KEY.format(dashboard_id)]["data"] == {
        "config": {"yo": "hello"}
    }
    assert len(events) == 1
    assert events[0].data["url_path"] == "created-url-path"

    await client.send_json(
        {"id": 11, "type": "lovelace/config", "url_path": "created-url-path"}
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"yo": "hello"}

    # Update a dashboard
    await client.send_json(
        {
            "id": 12,
            "type": "lovelace/dashboards/update",
            "dashboard_id": dashboard_id,
            "require_admin": False,
            "icon": "mdi:updated",
            "show_in_sidebar": False,
            "title": "Updated Title",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["mode"] == "storage"
    assert response["result"]["url_path"] == "created-url-path"
    assert response["result"]["title"] == "Updated Title"
    assert response["result"]["icon"] == "mdi:updated"
    assert response["result"]["show_in_sidebar"] is False
    assert response["result"]["require_admin"] is False

    # List dashboards again and make sure we see latest config
    await client.send_json({"id": 13, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 1
    assert response["result"][0]["mode"] == "storage"
    assert response["result"][0]["url_path"] == "created-url-path"
    assert response["result"][0]["title"] == "Updated Title"
    assert response["result"][0]["icon"] == "mdi:updated"
    assert response["result"][0]["show_in_sidebar"] is False
    assert response["result"][0]["require_admin"] is False

    # Add a wrong dashboard (missing title)
    await client.send_json(
        {
            "id": 14,
            "type": "lovelace/dashboards/create",
            "url_path": "path",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_format"

    # Add dashboard with existing url path
    await client.send_json(
        {
            "id": 15,
            "type": "lovelace/dashboards/create",
            "url_path": "created-url-path",
            "title": "Another title",
        }
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "home_assistant_error"
    assert response["error"]["translation_key"] == "url_already_exists"
    assert response["error"]["translation_placeholders"]["url"] == "created-url-path"

    # Delete dashboards
    await client.send_json(
        {"id": 16, "type": "lovelace/dashboards/delete", "dashboard_id": dashboard_id}
    )
    response = await client.receive_json()
    assert response["success"]

    assert "created-url-path" not in hass.data[frontend.DATA_PANELS]
    assert dashboard.CONFIG_STORAGE_KEY.format(dashboard_id) not in hass_storage


async def test_websocket_list_dashboards(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test listing dashboards both storage + YAML."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "lovelace": {
                "dashboards": {
                    "test-panel-no-sidebar": {
                        "title": "Test YAML",
                        "mode": "yaml",
                        "filename": "bla.yaml",
                    },
                }
            }
        },
    )

    client = await hass_ws_client(hass)

    # Create a storage dashboard
    await client.send_json(
        {
            "id": 6,
            "type": "lovelace/dashboards/create",
            "url_path": "created-url-path",
            "title": "Test Storage",
        }
    )
    response = await client.receive_json()
    assert response["success"]

    # List dashboards
    await client.send_json({"id": 8, "type": "lovelace/dashboards/list"})
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]) == 2
    with_sb, without_sb = response["result"]

    assert with_sb["mode"] == "yaml"
    assert with_sb["title"] == "Test YAML"
    assert with_sb["filename"] == "bla.yaml"
    assert with_sb["url_path"] == "test-panel-no-sidebar"

    assert without_sb["mode"] == "storage"
    assert without_sb["title"] == "Test Storage"
    assert without_sb["url_path"] == "created-url-path"


async def test_lovelace_migration_sets_default_panel(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration sets default_panel to lovelace when not configured."""
    # Pre-populate storage with existing lovelace config
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Home"}]}},
    }

    # Need to setup frontend to register the websocket commands
    assert await async_setup_component(hass, "frontend", {})
    assert await async_setup_component(hass, DOMAIN, {})

    # Verify default_panel was set in frontend system storage via websocket
    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "frontend/get_system_data", "key": "core"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["value"]["default_panel"] == "lovelace"


async def test_lovelace_migration_preserves_existing_default_panel(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration does not override existing default_panel."""
    # Pre-populate storage with existing lovelace config
    hass_storage[dashboard.CONFIG_STORAGE_KEY_DEFAULT] = {
        "version": 1,
        "key": dashboard.CONFIG_STORAGE_KEY_DEFAULT,
        "data": {"config": {"views": [{"title": "Home"}]}},
    }
    # Pre-populate frontend system storage with existing default_panel
    storage_key = f"{frontend.DOMAIN}.system_data"
    hass_storage[storage_key] = {
        "version": 1,
        "key": storage_key,
        "data": {"core": {"default_panel": "other-dashboard"}},
    }

    # Need to setup frontend to register the websocket commands
    assert await async_setup_component(hass, "frontend", {})
    assert await async_setup_component(hass, DOMAIN, {})

    # Verify default_panel was NOT overwritten via websocket
    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "frontend/get_system_data", "key": "core"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["value"]["default_panel"] == "other-dashboard"


async def test_lovelace_no_migration_no_default_panel_set(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test no default_panel is set when there's nothing to migrate."""
    # Need to setup frontend to register the websocket commands
    assert await async_setup_component(hass, "frontend", {})
    # No pre-existing lovelace storage = no migration
    assert await async_setup_component(hass, DOMAIN, {})

    # Verify default_panel was NOT set via websocket
    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "frontend/get_system_data", "key": "core"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["value"] is None


async def test_lovelace_info_default(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test lovelace/info returns default resource_mode."""
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "lovelace/info"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"resource_mode": "storage"}


async def test_lovelace_info_yaml_resource_mode(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test lovelace/info returns yaml resource_mode."""
    assert await async_setup_component(
        hass, DOMAIN, {"lovelace": {"resource_mode": "yaml"}}
    )

    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "lovelace/info"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"resource_mode": "yaml"}


async def test_legacy_yaml_mode_ignored(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the removed mode option is ignored instead of failing the setup."""
    assert await async_setup_component(hass, DOMAIN, {"lovelace": {"mode": "yaml"}})

    assert "The 'mode' option has been removed" in caplog.text
    assert "lovelace" in hass.data[frontend.DATA_PANELS]

    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "lovelace/info"})
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {"resource_mode": "storage"}
