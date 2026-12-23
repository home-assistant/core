"""Fixtures for tests that run an integration in a real sandbox worker."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from functools import partial
import json
from pathlib import Path
import sys
from textwrap import dedent
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockModule, mock_integration

from homeassistant.components.sandbox import SandboxData, async_setup_runtime
from homeassistant.components.sandbox.const import DATA_SANDBOX
from homeassistant.components.sandbox.manager import SandboxConfig, SandboxManager
from homeassistant.core import HomeAssistant

WORKER_DOMAIN = "worker_test"

type StartWorker = Callable[[dict[str, str]], Awaitable[SandboxData]]

WORKER_CONFIG = SandboxConfig(
    restart_limit=2,
    restart_backoff=0.05,
    ready_timeout=20,
    shutdown_grace=5,
    ping_interval=0.2,
    ping_timeout=1,
)

_RUN_WORKER = """
import asyncio, sys
from datetime import timedelta
from homeassistant.helpers import restore_state
from homeassistant_sandbox.runtime import SandboxRuntime
restore_state.STATE_DUMP_INTERVAL = timedelta(seconds=0.2)
group, url, config_dir = sys.argv[1:]
asyncio.run(SandboxRuntime(group=group, url=url, config_dir=config_dir).run())
"""


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Keep the stored files out of the shared test configuration."""
    return hass_tmp_config_dir


@pytest.fixture
async def start_worker(
    hass: HomeAssistant, tmp_path: Path
) -> AsyncGenerator[StartWorker]:
    """Return a function that routes an integration, given its files, to a worker.

    The host only knows the integration's manifest, so code that runs on the wrong
    side fails. Each worker process starts with an empty registry, as in production.
    """
    integration_dir = tmp_path / "custom_components" / WORKER_DOMAIN

    def command(group: str, url: str) -> list[str]:
        return [sys.executable, "-c", _RUN_WORKER, group, url, str(tmp_path)]

    async def start(files: dict[str, str]) -> SandboxData:
        integration_dir.mkdir(parents=True)
        (integration_dir.parent / "__init__.py").touch()
        manifest = {
            "domain": WORKER_DOMAIN,
            "name": "Worker test",
            "version": "1.0.0",
            "codeowners": [],
            "config_flow": "config_flow.py" in files,
            "requirements": [],
        }
        (integration_dir / "manifest.json").write_text(json.dumps(manifest))
        for name, content in files.items():
            path = integration_dir / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(dedent(content))
        mock_integration(hass, MockModule(WORKER_DOMAIN))
        with patch(
            "homeassistant.components.sandbox.SandboxManager",
            partial(SandboxManager, command_factory=command, config=WORKER_CONFIG),
        ):
            await async_setup_runtime(hass, domains=frozenset({WORKER_DOMAIN}))
        return hass.data[DATA_SANDBOX]

    await hass.async_start()
    yield start
    for entry in hass.config_entries.async_entries(WORKER_DOMAIN):
        if entry.state.recoverable:
            await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_stop(force=True)


@pytest.fixture
def ignore_translations_for_mock_domains() -> list[str]:
    """The synthetic integration has no translations on the host."""
    return [WORKER_DOMAIN]
