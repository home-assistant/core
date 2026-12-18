"""Test fixtures for Tasmota component."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from hatasmota.discovery import get_status_sensor_entities
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.tasmota.const import (
    CONF_DISCOVERY_PREFIX,
    DEFAULT_PREFIX,
    DOMAIN,
)
from homeassistant.core import HomeAssistant

from .test_common import NEWER_VERSION, mock_github_release

from tests.components.light.conftest import mock_light_profiles  # noqa: F401


@pytest.fixture(autouse=True)
def disable_debounce():
    """Set MQTT debounce timer to zero."""
    with patch("hatasmota.mqtt.DEBOUNCE_TIMEOUT", 0):
        yield


@pytest.fixture
def status_sensor_disabled():
    """Fixture to allow overriding MQTT config."""
    return True


@pytest.fixture(autouse=True)
def disable_status_sensor(status_sensor_disabled):
    """Disable Tasmota status sensor."""
    wraps = None if status_sensor_disabled else get_status_sensor_entities
    with patch("hatasmota.discovery.get_status_sensor_entities", wraps=wraps):
        yield


@pytest.fixture
def update_entity_mqtt_disabled() -> bool:
    """Fixture to allow the update platform to use MQTT."""
    return True


@pytest.fixture(autouse=True)
def disable_update_entity_mqtt(update_entity_mqtt_disabled: bool) -> Generator[None]:
    """Keep the update platform off MQTT.

    Its subscriptions and STATUS2 polls would disturb the tests of other platforms.
    """
    if not update_entity_mqtt_disabled:
        yield
        return
    with (
        patch("hatasmota.update.TasmotaUpdate.subscribe_topics"),
        patch("hatasmota.update.TasmotaUpdate.poll_status"),
    ):
        yield


@pytest.fixture(autouse=True)
def mock_github_api() -> Generator[AsyncMock]:
    """Mock the GitHub release API to prevent network requests."""
    with patch("homeassistant.components.tasmota.coordinator.GitHubAPI") as api_class:
        mock_client = AsyncMock()
        api_class.return_value = mock_client
        mock_client.repos.releases.latest.return_value = AsyncMock(
            data=mock_github_release(NEWER_VERSION)
        )
        yield mock_client


async def setup_tasmota_helper(hass: HomeAssistant) -> None:
    """Set up Tasmota."""
    hass.config.components.add("tasmota")

    entry = MockConfigEntry(
        data={CONF_DISCOVERY_PREFIX: DEFAULT_PREFIX},
        domain=DOMAIN,
        title="Tasmota",
    )

    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert "tasmota" in hass.config.components


@pytest.fixture
async def setup_tasmota(hass: HomeAssistant) -> None:
    """Set up Tasmota."""
    await setup_tasmota_helper(hass)
