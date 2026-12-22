"""Test the script configuration editor."""

from pathlib import Path

import probatio
import pytest

from homeassistant.components.script import DOMAIN, async_get_config_editor
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.validation_errors import ValidationErrors
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util


async def test_config_editor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
) -> None:
    """Edit scripts without setting up the config integration."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text("script: !include scripts.yaml\n")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    editor = async_get_config_editor(hass)

    sun = {"alias": "Sun", "sequence": []}
    moon = {"alias": "Moon", "sequence": []}
    path = tmp_path / "scripts.yaml"
    path.write_text(yaml_util.dump({"sun": sun}))
    assert await editor.async_get("moon") is None

    with pytest.raises(ValidationErrors):
        await editor.async_save("moon", {"alias": "Moon"})
    with pytest.raises(probatio.Invalid):
        await editor.async_save("Not a slug", moon)
    assert yaml_util.parse_yaml(path.read_text()) == {"sun": sun}

    await editor.async_save("moon", moon)
    await hass.async_block_till_done()
    assert hass.states.get("script.moon").state == STATE_OFF
    assert await editor.async_get("moon") == moon

    assert await editor.async_delete("moon") == moon
    await hass.async_block_till_done()
    assert entity_registry.async_get("script.moon") is None
    assert yaml_util.parse_yaml(path.read_text()) == {"sun": sun}
    assert await editor.async_delete("moon") is None
