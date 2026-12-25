"""Test the automation configuration editor."""

from pathlib import Path

import pytest

from homeassistant.components.automation import DOMAIN, async_get_config_editor
from homeassistant.const import STATE_ON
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
    """Edit automations without setting up the config integration."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text(
        "automation: !include automations.yaml\n"
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    editor = async_get_config_editor(hass)

    sun = {"id": "sun", "alias": "Sun", "triggers": [], "actions": []}
    moon = {"alias": "Moon", "triggers": [], "actions": []}
    path = tmp_path / "automations.yaml"
    path.write_text(yaml_util.dump([sun]))
    assert await editor.async_get("moon") is None

    with pytest.raises(ValidationErrors):
        await editor.async_save("moon", {"alias": "Moon"})
    assert yaml_util.parse_yaml(path.read_text()) == [sun]

    await editor.async_save("moon", moon)
    await hass.async_block_till_done()
    assert hass.states.get("automation.moon").state == STATE_ON
    assert await editor.async_get("moon") == {"id": "moon", **moon}

    assert await editor.async_delete("moon") == {"id": "moon", **moon}
    await hass.async_block_till_done()
    assert entity_registry.async_get("automation.moon") is None
    assert yaml_util.parse_yaml(path.read_text()) == [sun]
    assert await editor.async_delete("moon") is None
