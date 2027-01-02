"""Tests for the Overseerr integration."""

from typing import Any
from urllib.parse import urlparse

from aiohttp.test_utils import TestClient
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.webhook import async_generate_url
from homeassistant.core import HomeAssistant

from .const import WEBHOOK_ID


async def setup_integration(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Fixture for setting up the component."""
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def call_webhook(
    hass: HomeAssistant,
    data: dict[str, Any],
    client: TestClient,
    webhook_id: str = WEBHOOK_ID,
) -> None:
    """Call the webhook."""
    webhook_url = async_generate_url(hass, webhook_id)

    resp = await client.post(
        urlparse(webhook_url).path,
        json=data,
    )

    # Wait for remaining tasks to complete.
    await hass.async_block_till_done()

    data = await resp.json()
    resp.close()
