"""Test abstract template entity."""

import asyncio
from collections.abc import Awaitable, Callable
import logging
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.cover import CoverState
from homeassistant.components.light import ColorMode
from homeassistant.components.template import DOMAIN, entity as abstract_entity
from homeassistant.components.template.const import TemplateService
from homeassistant.const import EVENT_STATE_CHANGED, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import (
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.setup import async_setup_component


async def test_template_entity_not_implemented(hass: HomeAssistant) -> None:
    """Test abstract template entity raises not implemented error."""

    with pytest.raises(TypeError):
        _ = abstract_entity.AbstractTemplateEntity(hass, {})


@pytest.mark.parametrize(
    "config",
    [
        # State-based template light
        {
            "template": {
                "light": {
                    "name": "test_light",
                    "state": "{{ true }}",
                    "turn_on": [
                        {"delay": {"seconds": 120}},
                    ],
                    "turn_off": {"event": "turn_off"},
                },
            }
        },
        # Trigger-based template light
        {
            "template": {
                "trigger": {"platform": "event", "event_type": "test_event"},
                "light": {
                    "name": "test_light",
                    "state": "{{ true }}",
                    "turn_on": [
                        {"delay": {"seconds": 120}},
                    ],
                    "turn_off": {"event": "turn_off"},
                },
            }
        },
    ],
    ids=["state_based", "trigger_based"],
)
async def test_reload_stops_entity_action_scripts(
    hass: HomeAssistant, config: dict
) -> None:
    """Test that reloading stops template entity action scripts."""
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    entity = hass.data["light"].get_entity("light.test_light")
    assert entity is not None

    # Call turn_on — script will start and hang on delay
    hass.async_create_task(
        hass.services.async_call("light", "turn_on", {"entity_id": "light.test_light"})
    )
    await asyncio.sleep(0)

    turn_on_script = entity._action_scripts["turn_on"]
    assert turn_on_script.is_running

    # Reload with empty config removes the entity and stops scripts
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={"template": []},
    ):
        await hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert not turn_on_script.is_running
    assert turn_on_script._unloaded
    assert hass.data["light"].get_entity("light.test_light") is None


async def test_reload_rendered_value_not_replaced_by_restored_value(
    hass: HomeAssistant,
) -> None:
    """Test templates rendered on reload are not replaced by the restored state."""

    def make_config(brightness: int) -> dict:
        return {
            "template": {
                "light": {
                    "name": "test_light",
                    "level": f"{{{{ {brightness} }}}}",
                    "turn_on": [],
                    "turn_off": [],
                    "set_level": [],
                }
            }
        }

    assert await async_setup_component(hass, DOMAIN, make_config(102))
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.test_light"}, blocking=True
    )
    state = hass.states.get("light.test_light")
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == 102

    await _reload(hass, make_config(153))

    state = hass.states.get("light.test_light")
    # The optimistic state is restored, the template result is kept
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == 153


async def _reload(hass: HomeAssistant, config: dict) -> None:
    """Reload the template integration with a new configuration."""
    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value=config,
    ):
        await hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
        await hass.async_block_till_done()


async def _restart(hass: HomeAssistant, config: dict) -> None:
    """Re-add the entities with a new configuration while starting up."""
    hass.set_state(CoreState.not_running)
    await _reload(hass, config)
    await hass.async_start()
    await hass.async_block_till_done()


_BASE_CONFIGS: dict[str, dict] = {
    "cover": {"open_cover": [], "close_cover": []},
    "climate": {
        "hvac_mode": "{{ 'heat' }}",
        "hvac_modes": "{{ ['off', 'heat'] }}",
        "set_hvac_mode": [],
    },
    "device_tracker": {"latitude": "{{ 10 }}", "longitude": "{{ 20 }}"},
    "fan": {
        "state": "{{ true }}",
        "turn_on": [],
        "turn_off": [],
        "percentage": "{{ 50 }}",
        "set_percentage": [],
    },
    "light": {"state": "{{ true }}", "turn_on": [], "turn_off": []},
    "media_player": {"state": "{{ 'playing' }}"},
    "sensor": {},
    "vacuum": {"state": "{{ 'docked' }}", "start": []},
    "lock": {"state": "{{ 'locked' }}", "lock": [], "unlock": []},
    "water_heater": {
        "operation_list": "{{ ['eco'] }}",
        "operation_mode": "{{ 'eco' }}",
        "set_operation_mode": [],
    },
    "weather": {
        "condition": "{{ 'sunny' }}",
        "humidity": "{{ 50 }}",
        "temperature": "{{ 20 }}",
    },
}


def _config(domain: str, **extra_config: str | list) -> dict:
    return {
        "template": {
            domain: {
                "unique_id": "unique_1",
                "default_entity_id": f"{domain}.test",
                **_BASE_CONFIGS[domain],
                **extra_config,
            }
        }
    }


@pytest.mark.parametrize(
    "apply_config",
    [pytest.param(_reload, id="reload"), pytest.param(_restart, id="restart")],
)
@pytest.mark.parametrize(
    ("old_config", "new_config", "entity_id", "expected_attributes"),
    [
        pytest.param(
            _config("light", name="Old name"),
            _config("light", name="New name", set_level=[]),
            "light.test",
            {
                "friendly_name": "New name",
                "supported_color_modes": [ColorMode.BRIGHTNESS],
                "color_mode": ColorMode.BRIGHTNESS,
            },
            id="light_name_and_color_modes",
        ),
        pytest.param(
            _config(
                "light",
                temperature="{{ 300 }}",
                set_temperature=[],
                min_mireds="{{ 200 }}",
            ),
            _config("light", temperature="{{ 300 }}", set_temperature=[]),
            "light.test",
            {"max_color_temp_kelvin": 6535},
            id="light_color_temp_range",
        ),
        pytest.param(
            _config(
                "light",
                temperature="{{ 300 }}",
                set_temperature=[],
                min_mireds="{{ 200 }}",
            ),
            _config(
                "light",
                temperature="{{ 160 }}",
                set_temperature=[],
                min_mireds="{{ 153 }}",
            ),
            "light.test",
            {"max_color_temp_kelvin": 6535, "color_temp_kelvin": 6250},
            id="light_color_temp_and_range",
        ),
        pytest.param(
            _config(
                "light",
                level="{{ 250 }}",
                set_level=[],
                temperature="{{ 250 }}",
                set_temperature=[],
                min_mireds="{{ 250 }}",
            ),
            _config(
                "light",
                level="{{ 200 }}",
                set_level=[],
                temperature="{{ 200 }}",
                set_temperature=[],
                min_mireds="{{ 153 }}",
            ),
            "light.test",
            {"color_temp_kelvin": 5000},
            id="light_shared_temperature_template",
        ),
        pytest.param(
            _config(
                "light",
                temperature="{{ 500 }}",
                set_temperature=[],
                min_mireds="{{ 400 }}",
                max_mireds="{{ 600 }}",
            ),
            _config(
                "light",
                temperature="{{ 300 }}",
                set_temperature=[],
                min_mireds="{{ 200 }}",
                max_mireds="{{ 300 }}",
            ),
            "light.test",
            {"color_temp_kelvin": 3333},
            id="light_temperature_shared_with_bound",
        ),
        pytest.param(
            _config(
                "light",
                level="{{ 100 }}",
                set_level=[],
                rgb="{{ (255, 0, 0) }}",
                set_rgb=[],
            ),
            _config("light", rgb="{{ (255, 0, 0) }}", set_rgb=[]),
            "light.test",
            {"color_mode": ColorMode.RGB, "brightness": None},
            id="light_brightness",
        ),
        pytest.param(
            _config(
                "climate", current_temperature="{{ 21 }}", current_humidity="{{ 40 }}"
            ),
            _config("climate"),
            "climate.test",
            {"current_temperature": None, "current_humidity": None},
            id="climate_measurements",
        ),
        pytest.param(
            _config("climate", hvac_action="{{ 'heating' }}"),
            _config("climate"),
            "climate.test",
            {"hvac_action": None},
            id="climate_hvac_action",
        ),
        pytest.param(
            _config("device_tracker", location_accuracy="{{ 5 }}"),
            _config("device_tracker"),
            "device_tracker.test",
            {"gps_accuracy": 0},
            id="device_tracker_location_accuracy",
        ),
        pytest.param(
            _config("lock", code_format="{{ '\\\\d+' }}"),
            _config("lock"),
            "lock.test",
            {"code_format": None},
            id="lock_code_format",
        ),
        pytest.param(
            _config(
                "fan",
                preset_mode="{{ 'auto' }}",
                preset_modes=["auto"],
                set_preset_mode=[],
            ),
            _config("fan"),
            "fan.test",
            {"percentage": 50, "preset_mode": None},
            id="fan_preset_mode",
        ),
        pytest.param(
            _config(
                "vacuum",
                fan_speed="{{ 'low' }}",
                fan_speeds=["low", "high"],
                set_fan_speed=[],
            ),
            _config("vacuum"),
            "vacuum.test",
            {"fan_speed": None},
            id="vacuum_fan_speed",
        ),
        pytest.param(
            _config(
                "media_player",
                is_volume_muted="{{ true }}",
                media_album_artist="{{ 'Album artist' }}",
                media_album_name="{{ 'Album' }}",
                media_artist="{{ 'Artist' }}",
                media_channel="{{ 'Channel' }}",
                media_content_id="{{ 'song-1' }}",
                media_content_type="{{ 'music' }}",
                media_duration="{{ 300 }}",
                media_episode="{{ 'Episode' }}",
                media_playlist="{{ 'Playlist' }}",
                media_position="{{ 30 }}",
                media_season="{{ 'Season' }}",
                media_series_title="{{ 'Series' }}",
                media_title="{{ 'Song' }}",
                media_track="{{ 3 }}",
                repeat="{{ 'all' }}",
                shuffle="{{ true }}",
                sound_mode="{{ 'music' }}",
                sound_mode_list="{{ ['music'] }}",
                source="{{ 'radio' }}",
                source_list="{{ ['radio'] }}",
                volume_level="{{ 0.5 }}",
            ),
            _config("media_player"),
            "media_player.test",
            {
                "is_volume_muted": None,
                "media_album_artist": None,
                "media_album_name": None,
                "media_artist": None,
                "media_channel": None,
                "media_content_id": None,
                "media_content_type": None,
                "media_duration": None,
                "media_episode": None,
                "media_playlist": None,
                "media_position": None,
                "media_position_updated_at": None,
                "media_season": None,
                "media_series_title": None,
                "media_title": None,
                "media_track": None,
                "repeat": None,
                "shuffle": None,
                "sound_mode": None,
                "source": None,
                "volume_level": None,
            },
            id="media_player_media",
        ),
        pytest.param(
            _config(
                "water_heater",
                current_temperature="{{ 40 }}",
                target_temperature="{{ 50 }}",
                set_temperature=[],
            ),
            _config("water_heater"),
            "water_heater.test",
            {"current_temperature": None, "temperature": None},
            id="water_heater_temperatures",
        ),
        pytest.param(
            _config("weather", ozone="{{ 5 }}", wind_bearing="{{ 180 }}"),
            _config("weather"),
            "weather.test",
            {"ozone": None, "wind_bearing": None},
            id="weather_measurements",
        ),
    ],
)
async def test_values_without_template_not_restored(
    hass: HomeAssistant,
    apply_config: Callable[[HomeAssistant, dict], Awaitable[None]],
    old_config: dict,
    new_config: dict,
    entity_id: str,
    expected_attributes: dict,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test values that only came from the old configuration are not restored."""
    assert await async_setup_component(hass, DOMAIN, old_config)
    await hass.async_block_till_done()

    await apply_config(hass, new_config)

    state = hass.states.get(entity_id)
    for attribute, value in expected_attributes.items():
        assert state.attributes.get(attribute) == value
    # Templates sharing a template string are applied in setup order, so a
    # temperature is validated against its updated range
    assert "expected a number between" not in caplog.text


@pytest.mark.parametrize(
    "apply_config",
    [pytest.param(_reload, id="reload"), pytest.param(_restart, id="restart")],
)
async def test_this_state_is_restored_state(
    hass: HomeAssistant,
    apply_config: Callable[[HomeAssistant, dict], Awaitable[None]],
) -> None:
    """Test `this` refers to the restored state on the first render."""
    config = _config(
        "sensor",
        state=(
            "{{ states('sensor.source') if has_value('sensor.source')"
            " else this.state }}"
        ),
    )
    hass.states.async_set("sensor.source", "42")
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.test").state == "42"

    hass.states.async_set("sensor.source", STATE_UNAVAILABLE)
    await apply_config(hass, config)

    assert hass.states.get("sensor.test").state == "42"


@pytest.mark.parametrize(
    "apply_config",
    [pytest.param(_reload, id="reload"), pytest.param(_restart, id="restart")],
)
@pytest.mark.parametrize(
    ("new_config", "expected_state"),
    [
        pytest.param(
            {"state": "{{ 42 }}", "unit_of_measurement": "%"}, "42", id="numeric"
        ),
        pytest.param(
            {
                "state": "{{ '2026-01-01T00:00:00+00:00' }}",
                "device_class": "timestamp",
            },
            "2026-01-01T00:00:00+00:00",
            id="timestamp",
        ),
    ],
)
async def test_sensor_incompatible_restored_value(
    hass: HomeAssistant,
    apply_config: Callable[[HomeAssistant, dict], Awaitable[None]],
    new_config: dict,
    expected_state: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a restored value that does not fit the new configuration is dropped."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.template.sensor")
    assert await async_setup_component(
        hass, DOMAIN, _config("sensor", state="{{ 'offline' }}")
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.test").state == "offline"

    await apply_config(hass, _config("sensor", **new_config))

    assert hass.states.get("sensor.test").state == expected_state
    assert "Not restoring sensor.test: " in caplog.text


@pytest.mark.parametrize(
    "apply_config",
    [pytest.param(_reload, id="reload"), pytest.param(_restart, id="restart")],
)
@pytest.mark.parametrize(
    ("old_bounds", "color_temp_kelvin", "new_bounds", "expected_color_temp_kelvin"),
    [
        pytest.param(
            {"min_kelvin": "{{ 2000 }}"},
            3000,
            {"min_kelvin": "{{ 4000 }}"},
            None,
            id="range_excludes",
        ),
        pytest.param(
            {"min_kelvin": "{{ 8000 }}", "max_kelvin": "{{ 4000 }}"},
            5000,
            {"min_kelvin": "{{ 2000 }}", "max_kelvin": "{{ 6535 }}"},
            5000,
            id="inverted_to_valid",
        ),
        # The light service does not limit an optimistic temperature to the range
        pytest.param({}, 8130, {}, 8130, id="outside_unchanged_range"),
    ],
)
async def test_optimistic_temperature_after_range_change(
    hass: HomeAssistant,
    apply_config: Callable[[HomeAssistant, dict], Awaitable[None]],
    old_bounds: dict[str, str],
    color_temp_kelvin: int,
    new_bounds: dict[str, str],
    expected_color_temp_kelvin: int | None,
) -> None:
    """Test an optimistic temperature is only dropped when the new range excludes it."""
    assert await async_setup_component(
        hass, DOMAIN, _config("light", set_temperature=[], **old_bounds)
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.test", "color_temp_kelvin": color_temp_kelvin},
        blocking=True,
    )
    assert (
        hass.states.get("light.test").attributes["color_temp_kelvin"]
        == color_temp_kelvin
    )

    await apply_config(hass, _config("light", set_temperature=[], **new_bounds))

    assert (
        hass.states.get("light.test").attributes["color_temp_kelvin"]
        == expected_color_temp_kelvin
    )


@pytest.mark.parametrize(
    "apply_config",
    [pytest.param(_reload, id="reload"), pytest.param(_restart, id="restart")],
)
async def test_cover_motion_not_restored_without_state_template(
    hass: HomeAssistant,
    apply_config: Callable[[HomeAssistant, dict], Awaitable[None]],
) -> None:
    """Test the cover motion is not restored when no state template updates it."""
    assert await async_setup_component(
        hass, DOMAIN, _config("cover", state="{{ 'opening' }}")
    )
    await hass.async_block_till_done()
    assert hass.states.get("cover.test").state == CoverState.OPENING

    await apply_config(hass, _config("cover", position="{{ 100 }}"))

    assert hass.states.get("cover.test").state == CoverState.OPEN


def _on_first_write_after_reload(
    hass: HomeAssistant, entity_id: str, action: Callable[[Entity], None]
) -> None:
    """Run an action inline on the first state write after a reload.

    The templates start one loop iteration after that write.
    """

    @callback
    def _first_write(event: Event[EventStateChangedData]) -> None:
        unsub()
        action(hass.data[split_entity_id(entity_id)[0]].get_entity(entity_id))

    unsub = hass.bus.async_listen(
        EVENT_STATE_CHANGED,
        _first_write,
        event_filter=callback(
            lambda data: (
                data["entity_id"] == entity_id
                and data["old_state"].state == STATE_UNAVAILABLE
            )
        ),
    )


async def test_forced_update_before_templates_start(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a forced update between the first state write and the template start."""
    config = _config("sensor", state="{{ 42 }}")
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    forced_updates = []
    _on_first_write_after_reload(
        hass,
        "sensor.test",
        lambda entity: forced_updates.append(
            hass.async_create_task(entity.async_update_ha_state(True), eager_start=True)
        ),
    )

    await _reload(hass, config)

    assert len(forced_updates) == 1
    assert "Update for sensor.test fails" not in caplog.text
    assert hass.states.get("sensor.test").state == "42"


async def test_removed_before_templates_start(hass: HomeAssistant) -> None:
    """Test the templates do not start when removed before the template start."""
    config = _config("sensor", state="{{ states('sensor.source') }}")
    hass.states.async_set("sensor.source", "a")
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    removed: list[Entity] = []

    def _remove(entity: Entity) -> None:
        removed.append(entity)
        hass.async_create_task(entity.async_remove(), eager_start=True)

    _on_first_write_after_reload(hass, "sensor.test", _remove)

    await _reload(hass, config)
    hass.states.async_set("sensor.source", "b")
    await hass.async_block_till_done()

    assert len(removed) == 1
    # A started template would keep tracking sensor.source after the removal
    assert removed[0]._template_result_info is None
    assert hass.states.get("sensor.test").state == STATE_UNAVAILABLE


async def test_entity_id_changed_before_templates_start(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an entity_id change between the first state write and the template start."""
    config = _config(
        "sensor", state="{{ this.entity_id ~ ' ' ~ states('sensor.source') }}"
    )
    hass.states.async_set("sensor.source", "a")
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    _on_first_write_after_reload(
        hass,
        "sensor.test",
        lambda entity: entity_registry.async_update_entity(
            entity.entity_id, new_entity_id="sensor.new"
        ),
    )

    await _reload(hass, config)

    assert hass.states.get("sensor.test") is None
    assert hass.states.get("sensor.new").state == "sensor.new a"

    hass.states.async_set("sensor.source", "b")
    await hass.async_block_till_done()

    assert hass.states.get("sensor.new").state == "sensor.new b"
    assert "Error handling entity_id change" not in caplog.text


def _trigger_config(name: str) -> dict:
    config = _config("sensor", name=name, state="{{ 1 }}")
    config["template"]["trigger"] = {"platform": "event", "event_type": "test_event"}
    return config


@pytest.mark.parametrize(
    "apply_config",
    [pytest.param(_reload, id="reload"), pytest.param(_restart, id="restart")],
)
@pytest.mark.parametrize(
    ("config", "custom_name", "friendly_name", "restored_name"),
    [
        pytest.param(
            _trigger_config("{{ trigger.event.data.name }}"),
            None,
            "Kitchen",
            "Kitchen",
            id="trigger",
        ),
        pytest.param(
            _trigger_config("{{ trigger.event.data.name }}"),
            "My kitchen",
            "My kitchen",
            None,
            id="trigger_custom_name",
        ),
        pytest.param(
            _config("sensor", name="{{ 'Kitchen' }}", state="{{ 1 }}"),
            "My kitchen",
            "My kitchen",
            "Kitchen",
            id="state_custom_name",
        ),
    ],
)
async def test_custom_name_not_restored_as_original_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config: dict,
    custom_name: str | None,
    friendly_name: str,
    restored_name: str | None,
    apply_config: Callable[[HomeAssistant, dict], Awaitable[None]],
) -> None:
    """Test a custom name does not become the original name of an entity."""
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_start()
    await hass.async_block_till_done()
    hass.bus.async_fire("test_event", {"name": "Kitchen"})
    await hass.async_block_till_done()
    entity_registry.async_update_entity("sensor.test", name=custom_name)
    await hass.async_block_till_done()
    original_names = []

    @callback
    def registry_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        original_names.append(entity_registry.async_get("sensor.test").original_name)

    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, registry_updated)

    await apply_config(hass, config)

    assert "My kitchen" not in original_names
    assert entity_registry.async_get("sensor.test").original_name == restored_name
    assert hass.states.get("sensor.test").attributes["friendly_name"] == friendly_name

    hass.bus.async_fire("test_event", {"name": "Kitchen"})
    await hass.async_block_till_done()

    assert entity_registry.async_get("sensor.test").original_name == "Kitchen"


async def test_device_name_not_restored_as_original_name(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the device name does not become part of the original name."""
    device_config_entry = MockConfigEntry()
    device_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=device_config_entry.entry_id,
        identifiers={("test", "device")},
        name="Device",
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "template_type": "sensor",
            "name": "{{ 'Kitchen' }}",
            "state": "{{ 1 }}",
            "device_id": device.id,
        },
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)
    # The templates are not rendered again before the start
    hass.set_state(CoreState.not_running)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.device_kitchen")
    assert state.attributes["friendly_name"] == "Device Kitchen"
    entry = entity_registry.async_get("sensor.device_kitchen")
    assert entry.original_name == "Kitchen"
