"""Test select entity."""

from dataclasses import replace

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockPlatform,
    mock_platform,
    mock_restore_cache,
)

from homeassistant.components.assist_pipeline import (
    DOMAIN,
    OPTION_PREFERRED,
    Pipeline,
    async_update_pipeline,
)
from homeassistant.components.assist_pipeline.pipeline import PipelineStorageCollection
from homeassistant.components.assist_pipeline.runtime import AssistDevice, PipelineData
from homeassistant.components.assist_pipeline.select import (
    AssistPipelineSelect,
    VadSensitivitySelect,
    async_get_selected_pipeline_id,
)
from homeassistant.components.assist_pipeline.vad import VadSensitivity
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import (
    device_registry as dr,
    entity_platform,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .conftest import AUDIO_AGENT_ID, MockAudioConversationEntity


class SelectPlatform(MockPlatform):
    """Fake select platform."""

    async def async_setup_entry(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Set up fake select platform."""
        pipeline_entity = AssistPipelineSelect(hass, "test-domain", "test-prefix")
        pipeline_entity._attr_device_info = DeviceInfo(
            identifiers={("test", "test")},
        )
        sensitivity_entity = VadSensitivitySelect(hass, "test")
        sensitivity_entity._attr_device_info = DeviceInfo(
            identifiers={("test", "test")},
        )
        async_add_entities([pipeline_entity, sensitivity_entity])


def _registered_audio_agent() -> MockAudioConversationEntity:
    """Return an audio agent that is in the entity registry."""
    agent = MockAudioConversationEntity()
    agent._attr_unique_id = "audio-agent"
    return agent


@pytest.fixture
def mock_audio_agent() -> MockAudioConversationEntity:
    """Mock conversation agent with audio input and output."""
    return _registered_audio_agent()


@pytest.fixture
async def init_select(hass: HomeAssistant, init_components) -> ConfigEntry:
    """Initialize select entity."""
    mock_platform(hass, "assist_pipeline.select", SelectPlatform())
    config_entry = MockConfigEntry(domain=DOMAIN, state=ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.SELECT]
    )
    return config_entry


@pytest.fixture
async def pipeline_1(
    hass: HomeAssistant, init_select, pipeline_storage: PipelineStorageCollection
) -> Pipeline:
    """Create a pipeline."""
    return await pipeline_storage.async_create_item(
        {
            "name": "Test 1",
            "language": "en-US",
            "conversation_engine": None,
            "conversation_language": "en-US",
            "tts_engine": None,
            "tts_language": None,
            "tts_voice": None,
            "stt_engine": None,
            "stt_language": None,
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )


@pytest.fixture
async def pipeline_2(
    hass: HomeAssistant, init_select, pipeline_storage: PipelineStorageCollection
) -> Pipeline:
    """Create a pipeline."""
    return await pipeline_storage.async_create_item(
        {
            "name": "Test 2",
            "language": "en-US",
            "conversation_engine": None,
            "conversation_language": "en-US",
            "tts_engine": None,
            "tts_language": None,
            "tts_voice": None,
            "stt_engine": None,
            "stt_language": None,
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )


async def test_select_entity_registering_device(
    hass: HomeAssistant,
    init_select: ConfigEntry,
    pipeline_data: PipelineData,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test entity registering as an assist device."""
    device = device_registry.async_get_device_by_identifier(
        ("test", "test"), init_select.entry_id
    )
    assert device is not None

    # Test device is registered
    assert pipeline_data.pipeline_devices == {
        device.id: AssistDevice("test-domain", "test-prefix")
    }

    await hass.config_entries.async_remove(init_select.entry_id)
    await hass.async_block_till_done()

    # Test device is removed
    assert pipeline_data.pipeline_devices == {}


async def test_select_entity_changing_pipelines(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
    pipeline_1: Pipeline,
    pipeline_2: Pipeline,
    pipeline_storage: PipelineStorageCollection,
) -> None:
    """Test entity tracking pipeline changes."""
    config_entry = init_select  # nicer naming
    config_entry.mock_state(hass, ConfigEntryState.LOADED)

    pipeline_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-prefix-pipeline"
    )
    assert pipeline_entity_id is not None

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "preferred"
    assert state.attributes["options"] == [
        "preferred",
        "Home Assistant",
        pipeline_1.name,
        pipeline_2.name,
    ]

    # Change select to new pipeline
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": pipeline_entity_id,
            "option": pipeline_2.name,
        },
        blocking=True,
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == pipeline_2.name

    # Reload config entry to test selected option persists
    assert await hass.config_entries.async_forward_entry_unload(
        config_entry, Platform.SELECT
    )
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.SELECT]
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == pipeline_2.name

    # Remove selected pipeline
    await pipeline_storage.async_delete_item(pipeline_2.id)

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "preferred"
    assert state.attributes["options"] == [
        "preferred",
        "Home Assistant",
        pipeline_1.name,
    ]


async def test_select_entity_preferred_option_with_same_name_pipeline(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
    pipeline_2: Pipeline,
) -> None:
    """Test the preferred option does not follow a pipeline named like it."""
    config_entry = init_select  # nicer naming
    config_entry.mock_state(hass, ConfigEntryState.LOADED)

    pipeline_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-prefix-pipeline"
    )
    assert pipeline_entity_id is not None

    await async_update_pipeline(hass, pipeline_2, name=OPTION_PREFERRED)
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": pipeline_entity_id, "option": OPTION_PREFERRED},
        blocking=True,
    )
    await async_update_pipeline(
        hass, replace(pipeline_2, name=OPTION_PREFERRED), name="Renamed"
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == OPTION_PREFERRED


async def test_select_entity_follows_pipeline_rename(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
    pipeline_1: Pipeline,
    pipeline_2: Pipeline,
) -> None:
    """Test the entity keeps its pipeline when the pipeline is renamed."""
    config_entry = init_select  # nicer naming
    config_entry.mock_state(hass, ConfigEntryState.LOADED)

    pipeline_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-prefix-pipeline"
    )
    assert pipeline_entity_id is not None

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": pipeline_entity_id, "option": pipeline_2.name},
        blocking=True,
    )

    await async_update_pipeline(hass, pipeline_2, name="Renamed")

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "Renamed"
    assert state.attributes["options"] == [
        "preferred",
        "Home Assistant",
        "Renamed",
        pipeline_1.name,
    ]

    # Rename while the entity is not loaded
    assert await hass.config_entries.async_forward_entry_unload(
        config_entry, Platform.SELECT
    )
    await async_update_pipeline(
        hass, replace(pipeline_2, name="Renamed"), name="Renamed again"
    )
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.SELECT]
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "Renamed again"


async def test_select_entity_restores_state_without_pipeline_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
    pipeline_1: Pipeline,
    pipeline_2: Pipeline,
) -> None:
    """Test the entity restores a state that only has the pipeline name."""
    config_entry = init_select  # nicer naming
    config_entry.mock_state(hass, ConfigEntryState.LOADED)

    pipeline_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-prefix-pipeline"
    )
    assert pipeline_entity_id is not None

    assert await hass.config_entries.async_forward_entry_unload(
        config_entry, Platform.SELECT
    )
    mock_restore_cache(hass, [State(pipeline_entity_id, pipeline_2.name)])
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.SELECT]
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == pipeline_2.name

    # The entity now knows the pipeline by ID
    await async_update_pipeline(hass, pipeline_2, name="Renamed")

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "Renamed"


async def test_select_entity_conversation_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
    init_audio_agent: None,
    mock_audio_agent: MockAudioConversationEntity,
) -> None:
    """Test selecting a conversation entity that handles audio itself."""
    config_entry = init_select  # nicer naming
    config_entry.mock_state(hass, ConfigEntryState.LOADED)

    pipeline_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-prefix-pipeline"
    )
    assert pipeline_entity_id is not None

    # The select offers the entity, but not a conversation entity without audio
    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "preferred"
    assert state.attributes["options"] == [
        "preferred",
        "Audio Agent",
        "Home Assistant",
    ]
    assert async_get_selected_pipeline_id(hass, pipeline_entity_id) is None

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": pipeline_entity_id, "option": "Audio Agent"},
        blocking=True,
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "Audio Agent"
    assert async_get_selected_pipeline_id(hass, pipeline_entity_id) == AUDIO_AGENT_ID

    # The select loads before the conversation entity
    assert await hass.config_entries.async_forward_entry_unload(
        config_entry, Platform.SELECT
    )
    await mock_audio_agent.async_remove()
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.SELECT]
    )

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "preferred"
    assert state.attributes["options"] == ["preferred", "Home Assistant"]
    assert async_get_selected_pipeline_id(hass, pipeline_entity_id) is None

    # The select keeps its choice until the conversation entity loads
    platform = entity_platform.async_get_platforms(hass, "test_audio_agent")[0]
    await platform.async_add_entities([_registered_audio_agent()])

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "Audio Agent"
    assert async_get_selected_pipeline_id(hass, pipeline_entity_id) == AUDIO_AGENT_ID

    # The select follows the conversation entity to a new entity ID
    entity_registry.async_update_entity(
        AUDIO_AGENT_ID, new_entity_id="conversation.renamed"
    )
    await hass.async_block_till_done()

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "Audio Agent"
    assert (
        async_get_selected_pipeline_id(hass, pipeline_entity_id)
        == "conversation.renamed"
    )

    # The select drops a conversation entity that is removed
    entity_registry.async_remove("conversation.renamed")
    await hass.async_block_till_done()

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "preferred"
    assert state.attributes["options"] == ["preferred", "Home Assistant"]

    await platform.async_add_entities([_registered_audio_agent()])

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.state == "preferred"
    assert state.attributes["options"] == [
        "preferred",
        "Audio Agent",
        "Home Assistant",
    ]


async def test_select_entity_conversation_entity_with_pipeline_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
    init_audio_agent: None,
    pipeline_1: Pipeline,
) -> None:
    """Test a stored pipeline wins over a conversation entity with its name."""
    pipeline_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-prefix-pipeline"
    )
    assert pipeline_entity_id is not None

    await async_update_pipeline(hass, pipeline_1, name="Audio Agent")

    state = hass.states.get(pipeline_entity_id)
    assert state is not None
    assert state.attributes["options"] == [
        "preferred",
        "Audio Agent",
        "Home Assistant",
    ]

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": pipeline_entity_id, "option": "Audio Agent"},
        blocking=True,
    )
    assert async_get_selected_pipeline_id(hass, pipeline_entity_id) == pipeline_1.id


async def test_select_entity_changing_vad_sensitivity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_select: MockConfigEntry,
) -> None:
    """Test entity tracking vad sensitivity changes."""
    config_entry = init_select  # nicer naming
    config_entry.mock_state(hass, ConfigEntryState.LOADED)

    vad_entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "test-vad_sensitivity"
    )
    assert vad_entity_id is not None

    state = hass.states.get(vad_entity_id)
    assert state is not None
    assert state.state == VadSensitivity.DEFAULT.value

    # Change select to new sensitivity
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": vad_entity_id,
            "option": VadSensitivity.AGGRESSIVE.value,
        },
        blocking=True,
    )

    state = hass.states.get(vad_entity_id)
    assert state is not None
    assert state.state == VadSensitivity.AGGRESSIVE.value

    # Reload config entry to test selected option persists
    assert await hass.config_entries.async_forward_entry_unload(
        config_entry, Platform.SELECT
    )
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.SELECT]
    )

    state = hass.states.get(vad_entity_id)
    assert state is not None
    assert state.state == VadSensitivity.AGGRESSIVE.value
