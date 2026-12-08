"""Fixtures for the Concord232 integration."""

from collections.abc import Callable, Generator
from datetime import timedelta
import threading
from typing import Any
from unittest.mock import MagicMock, create_autospec, patch

from concord232 import client as concord232_client
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.concord232 import IMPORT_DEBOUNCE, async_import_yaml
from homeassistant.components.concord232.const import DEFAULT_PORT, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


@pytest.fixture
def mock_concord232_client_class() -> Generator[MagicMock]:
    """Mock the concord232 Client class.

    The class is patched in the library module itself, so constructor
    calls from the platforms and the config flow all resolve to the same
    class mock and share one instance.
    """
    mock_client_class = create_autospec(concord232_client.Client)
    with patch("concord232.client.Client", new=mock_client_class):
        mock_instance = mock_client_class.return_value
        mock_instance.list_partitions.return_value = [{"arming_level": "Off"}]
        mock_instance.list_zones.return_value = [
            {"number": 1, "name": "FRONT DOOR", "state": "Normal"},
            {"number": 2, "name": "HALL MOTION", "state": "Normal"},
        ]
        yield mock_client_class


@pytest.fixture
def mock_concord232_client(mock_concord232_client_class: MagicMock) -> MagicMock:
    """Return the mocked concord232 client instance."""
    return mock_concord232_client_class.return_value


@pytest.fixture
def hanging_server(mock_concord232_client: MagicMock) -> Generator[threading.Event]:
    """Make the server accept requests without answering them.

    The requests are answered once the test sets the returned event. The
    connect timeout is shortened so the tests do not wait for the real one.
    """
    release = threading.Event()

    def _answer_late(
        answer: list[dict[str, Any]],
    ) -> Callable[[], list[dict[str, Any]]]:
        def _wait() -> list[dict[str, Any]]:
            release.wait(10)
            return answer

        return _wait

    for method in (
        mock_concord232_client.list_partitions,
        mock_concord232_client.list_zones,
    ):
        method.side_effect = _answer_late(method.return_value)
    with (
        patch("homeassistant.components.concord232.CONNECT_TIMEOUT", 0.2),
        patch("homeassistant.components.concord232.config_flow.CONNECT_TIMEOUT", 0.2),
    ):
        yield release
    # Let the executor threads that still wait for an answer finish
    release.set()


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="localhost",
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )


async def setup_integration(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the integration from a config entry."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def finish_yaml_import(hass: HomeAssistant) -> None:
    """Wait until the YAML blocks queued so far are imported."""
    await hass.async_block_till_done()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=IMPORT_DEBOUNCE + 1)
    )
    await hass.async_block_till_done()


async def import_yaml(hass: HomeAssistant, *blocks: dict[str, Any]) -> None:
    """Queue YAML blocks the way the platforms do and wait for their import."""
    for block in blocks:
        async_import_yaml(hass, block)
    await finish_yaml_import(hass)
