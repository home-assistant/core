"""Test config HTTP views."""

import asyncio
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

from pytest_homeassistant.common import async_mock_service
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import config, script
from homeassistant.components.config import script as script_view
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_concurrent_edits(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, tmp_path: Path
) -> None:
    """HTTP and direct edits to the same YAML file preserve both scripts."""
    hass.config.config_dir = str(tmp_path)
    async_mock_service(hass, script.DOMAIN, script.ScriptService.RELOAD)
    with patch.object(config, "SECTIONS", [script_view]):
        assert await async_setup_component(hass, config.DOMAIN, {})

    client = await hass_client()
    editor = script.async_get_config_editor(hass)
    sun = {"alias": "Sun", "sequence": []}
    moon = {"alias": "Moon", "sequence": []}

    response, _ = await asyncio.gather(
        client.post("/api/config/script/config/sun", json=sun),
        editor.async_save("moon", moon),
    )
    assert response.status == HTTPStatus.OK
    assert await editor.async_get("sun") == sun
    assert await editor.async_get("moon") == moon
