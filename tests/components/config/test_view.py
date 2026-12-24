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
from homeassistant.util.file import WriteError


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


async def test_save_write_error(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, tmp_path: Path
) -> None:
    """A storage failure is a server error even when the submitted script is valid."""
    hass.config.config_dir = str(tmp_path)
    with patch.object(config, "SECTIONS", [script_view]):
        assert await async_setup_component(hass, config.DOMAIN, {})

    client = await hass_client()
    with patch(
        "homeassistant.helpers.config_editor.write_utf8_file_atomic",
        side_effect=WriteError("disk full"),
    ):
        response = await client.post(
            "/api/config/script/config/sun", json={"sequence": []}
        )
    assert response.status == HTTPStatus.INTERNAL_SERVER_ERROR
