"""Test the scene configuration editor."""

from pathlib import Path

import probatio
import pytest

from homeassistant.components.scene import DOMAIN, async_get_config_editor
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util


async def test_config_editor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
) -> None:
    """Edit scenes without setting up the config integration."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text("scene: !include scenes.yaml\n")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()
    editor = async_get_config_editor(hass)

    light_on = {"id": "light_on", "name": "Lights on", "entities": {}}
    light_off = {"name": "Lights off", "entities": {"light.bedroom": "off"}}
    path = tmp_path / "scenes.yaml"
    path.write_text(yaml_util.dump([light_on]))
    assert await editor.async_get("light_off") is None

    with pytest.raises(probatio.Invalid):
        await editor.async_save("light_off", {"name": "Lights off"})
    assert yaml_util.parse_yaml(path.read_text()) == [light_on]

    await editor.async_save("light_off", light_off)
    await hass.async_block_till_done()
    assert hass.states.get("scene.lights_off") is not None
    stored = {"id": "light_off", **light_off}
    assert await editor.async_get("light_off") == stored

    assert await editor.async_delete("light_off") == stored
    await hass.async_block_till_done()
    assert entity_registry.async_get("scene.lights_off") is None
    assert yaml_util.parse_yaml(path.read_text()) == [light_on]
    assert await editor.async_delete("light_off") is None
