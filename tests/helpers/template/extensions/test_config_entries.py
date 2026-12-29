"""Test config entry functions for Home Assistant templates."""

from datetime import timedelta
import json
import logging

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockEntity, MockEntityPlatform

from homeassistant import config_entries
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import entity, entity_registry as er
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.helpers.event import (
    TrackTemplate,
    TrackTemplateResult,
    async_track_template_result,
)
from homeassistant.helpers.template import Template

from tests.helpers.template.helpers import assert_result_info, render, render_to_info


async def test_integration_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test integration_entities function."""
    # test entities for untitled config entry
    config_entry = MockConfigEntry(domain="mock", title="")
    config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "sensor", "mock", "untitled", config_entry=config_entry
    )
    info = render_to_info(hass, "{{ integration_entities('') }}")
    assert_result_info(info, [])
    assert info.rate_limit is None

    # test entities for given config entry title
    config_entry = MockConfigEntry(domain="mock", title="Mock bridge 2")
    config_entry.add_to_hass(hass)
    entity_entry = entity_registry.async_get_or_create(
        "sensor", "mock", "test", config_entry=config_entry
    )
    info = render_to_info(hass, "{{ integration_entities('Mock bridge 2') }}")
    assert_result_info(info, [entity_entry.entity_id])
    assert info.rate_limit is None

    # test entities for given non unique config entry title
    config_entry = MockConfigEntry(domain="mock", title="Not unique")
    config_entry.add_to_hass(hass)
    entity_entry_not_unique_1 = entity_registry.async_get_or_create(
        "sensor", "mock", "not_unique_1", config_entry=config_entry
    )
    config_entry = MockConfigEntry(domain="mock", title="Not unique")
    config_entry.add_to_hass(hass)
    entity_entry_not_unique_2 = entity_registry.async_get_or_create(
        "sensor", "mock", "not_unique_2", config_entry=config_entry
    )
    info = render_to_info(hass, "{{ integration_entities('Not unique') }}")
    assert_result_info(
        info, [entity_entry_not_unique_1.entity_id, entity_entry_not_unique_2.entity_id]
    )
    assert info.rate_limit is None

    # test integration entities not in entity registry
    mock_entity = entity.Entity()
    mock_entity.hass = hass
    mock_entity.entity_id = "light.test_entity"
    mock_entity.platform = EntityPlatform(
        hass=hass,
        logger=logging.getLogger(__name__),
        domain="light",
        platform_name="entryless_integration",
        platform=None,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )
    await mock_entity.async_internal_added_to_hass()
    info = render_to_info(hass, "{{ integration_entities('entryless_integration') }}")
    assert_result_info(info, ["light.test_entity"])
    assert info.rate_limit is None

    # Test non existing integration/entry title
    info = render_to_info(hass, "{{ integration_entities('abc123') }}")
    assert_result_info(info, [])
    assert info.rate_limit is None


async def test_integration_entities_not_added_yet(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test registered entities are returned before the integration adds them."""
    entity_entry = entity_registry.async_get_or_create("update", "mock", "enabled")
    entity_registry.async_get_or_create(
        "update", "mock", "disabled", disabled_by=er.RegistryEntryDisabler.USER
    )
    entity_registry.async_get_or_create("update", "other", "other")

    info = render_to_info(hass, "{{ integration_entities('mock') }}")
    assert_result_info(info, [entity_entry.entity_id])
    assert info.rate_limit is None

    # The entity is not returned twice once it is added
    platform = MockEntityPlatform(hass, domain="update", platform_name="mock")
    await platform.async_add_entities([MockEntity(unique_id="enabled")])
    assert entity_entry.entity_id in entity.entity_sources(hass)
    info = render_to_info(hass, "{{ integration_entities('mock') }}")
    assert_result_info(info, [entity_entry.entity_id])


async def test_integration_entities_tracks_entities_not_added_yet(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a template updates when the entities are added after the first render."""
    entity_registry.async_get_or_create("update", "mock", "test")
    results: list[int] = []

    @callback
    def template_result(
        event: Event[EventStateChangedData] | None,
        updates: list[TrackTemplateResult],
    ) -> None:
        results.append(updates[0].result)

    template = Template(
        "{{ integration_entities('mock') | select('has_value') | list | count }}", hass
    )
    track_info = async_track_template_result(
        hass, [TrackTemplate(template, None)], template_result
    )
    track_info.async_refresh()
    await hass.async_block_till_done()
    assert results == [0]

    platform = MockEntityPlatform(hass, domain="update", platform_name="mock")
    mock_entity = MockEntity(unique_id="test")
    mock_entity._attr_state = "on"
    await platform.async_add_entities([mock_entity])
    await hass.async_block_till_done()
    assert results == [0, 1]

    track_info.async_remove()


async def test_config_entry_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test config_entry_id function."""
    config_entry = MockConfigEntry(domain="light", title="Some integration")
    config_entry.add_to_hass(hass)
    entity_entry = entity_registry.async_get_or_create(
        "sensor", "test", "test", suggested_object_id="test", config_entry=config_entry
    )

    info = render_to_info(hass, "{{ 'sensor.fail' | config_entry_id }}")
    assert_result_info(info, None)
    assert info.rate_limit is None

    info = render_to_info(hass, "{{ 56 | config_entry_id }}")
    assert_result_info(info, None)

    info = render_to_info(hass, "{{ 'not_a_real_entity_id' | config_entry_id }}")
    assert_result_info(info, None)

    info = render_to_info(
        hass, f"{{{{ config_entry_id('{entity_entry.entity_id}') }}}}"
    )
    assert_result_info(info, config_entry.entry_id)
    assert info.rate_limit is None


async def test_config_entry_attr(hass: HomeAssistant) -> None:
    """Test config entry attr."""
    config_entry = MockConfigEntry(
        domain="mock_light",
        title="mock title",
        source=config_entries.SOURCE_BLUETOOTH,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
        pref_disable_polling=True,
    )
    config_entry.add_to_hass(hass)

    expected = {
        "domain": "mock_light",
        "title": "mock title",
        "source": config_entries.SOURCE_BLUETOOTH,
        "disabled_by": "user",
        "pref_disable_polling": "True",
        "state": "not_loaded",
    }

    for key, value in expected.items():
        assert (
            render(
                hass,
                "{{ config_entry_attr('"
                + config_entry.entry_id
                + "', '"
                + key
                + "') }}",
                parse_result=False,
            )
            == value
        )

    for config_entry_id, key in (
        (config_entry.entry_id, "invalid_key"),
        (56, "domain"),
    ):
        with pytest.raises(TemplateError):
            render(
                hass,
                "{{ config_entry_attr("
                + json.dumps(config_entry_id)
                + ", '"
                + key
                + "') }}",
            )

    assert (
        render(
            hass, "{{ config_entry_attr('invalid_id', 'domain') }}", parse_result=False
        )
        == "None"
    )
