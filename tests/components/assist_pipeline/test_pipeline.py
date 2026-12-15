"""Websocket tests for Voice Assistant integration."""

import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    Awaitable,
    Callable,
    Generator,
)
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import replace
import io
from pathlib import Path
from typing import Any, NamedTuple, override
from unittest.mock import ANY, AsyncMock, Mock, _Call, call, patch
import wave

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
from hassil.recognize import Intent, IntentData, RecognizeResult
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
    flush_store,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import (
    assist_pipeline,
    conversation,
    media_player,
    media_source,
    stt,
    tts,
    voice_support,
)
from homeassistant.components.assist_pipeline.agent_pipeline import (
    _async_stream_until_stopped,
)
from homeassistant.components.assist_pipeline.const import (
    ACKNOWLEDGE_PATH,
    CONF_DEBUG_RECORDING_DIR,
    DATA_CONFIG,
    DOMAIN,
)
from homeassistant.components.assist_pipeline.conversation_helpers import (
    async_get_pipeline_conversation_data,
)
from homeassistant.components.assist_pipeline.default_pipeline import (
    STREAM_RESPONSE_CHARS,
    WAITING_PHRASE_DELAY,
    _async_local_fallback_intent_filter,
    _DefaultPipelineProcessor,
)
from homeassistant.components.assist_pipeline.error import (
    PipelineRunValidationError,
    TextToSpeechError,
)
from homeassistant.components.assist_pipeline.models import Pipeline, PipelineEventType
from homeassistant.components.assist_pipeline.pipeline import (
    STORAGE_KEY,
    STORAGE_VERSION,
    STORAGE_VERSION_MINOR,
    PipelineStorageCollection,
    PipelineStore,
    async_create_default_pipeline,
    async_get_pipeline,
    async_get_pipelines,
    async_update_pipeline,
)
from homeassistant.components.assist_pipeline.run import PipelineInput, PipelineRun
from homeassistant.components.assist_pipeline.runtime import PipelineData
from homeassistant.components.llm import LLMTools
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import MATCH_ALL, EntityStateAttribute
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    chat_session,
    device_registry as dr,
    entity_registry as er,
    intent,
    llm,
)
from homeassistant.setup import async_setup_component

from . import MANY_LANGUAGES, process_events
from .conftest import (
    AUDIO_AGENT_ID,
    MockAudioConversationEntity,
    MockSTTProvider,
    MockSTTProviderEntity,
    MockTTSEntity,
    MockTTSProvider,
    MockWakeWordEntity,
    make_10ms_chunk,
)

WAITING_PHRASE = "One moment."
WAITING_ANSWER = "It is 25 degrees."
WAITING_ERROR = "Sorry, something went wrong."
WAITING_INPUT = "What is the temperature"
TOOL_CALL = llm.ToolInput(tool_name="test_tool", tool_args={}, id="tool_id")

AgentBehavior = Callable[[conversation.ChatLog, str], Awaitable[str]]


@pytest.fixture(autouse=True)
async def delay_save_fixture() -> AsyncGenerator[None]:
    """Load the homeassistant integration."""
    with patch("homeassistant.helpers.collection.SAVE_DELAY", new=0):
        yield


@pytest.fixture(autouse=True)
async def load_homeassistant(hass: HomeAssistant) -> None:
    """Load the homeassistant integration."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
async def disable_tts_entity(mock_tts_entity: tts.TextToSpeechEntity) -> None:
    """Disable the TTS entity."""
    mock_tts_entity._attr_entity_registry_enabled_default = False


@pytest.mark.usefixtures("init_components")
async def test_load_pipelines(hass: HomeAssistant) -> None:
    """Make sure that we can load/save data correctly."""

    pipelines = [
        {
            "conversation_engine": "conversation_engine_1",
            "conversation_language": "language_1",
            "language": "language_1",
            "name": "name_1",
            "stt_engine": "stt_engine_1",
            "stt_language": "language_1",
            "tts_engine": "tts_engine_1",
            "tts_language": "language_1",
            "tts_voice": "Arnold Schwarzenegger",
            "wake_word_entity": "wakeword_entity_1",
            "wake_word_id": "wakeword_id_1",
        },
        {
            "conversation_engine": "conversation_engine_2",
            "conversation_language": "language_2",
            "language": "language_2",
            "name": "name_2",
            "stt_engine": "stt_engine_2",
            "stt_language": "language_1",
            "tts_engine": "tts_engine_2",
            "tts_language": "language_2",
            "tts_voice": "The Voice",
            "wake_word_entity": "wakeword_entity_2",
            "wake_word_id": "wakeword_id_2",
        },
        {
            "conversation_engine": "conversation_engine_3",
            "conversation_language": "language_3",
            "language": "language_3",
            "name": "name_3",
            "stt_engine": None,
            "stt_language": None,
            "tts_engine": None,
            "tts_language": None,
            "tts_voice": None,
            "wake_word_entity": "wakeword_entity_3",
            "wake_word_id": "wakeword_id_3",
        },
    ]

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store1 = pipeline_data.pipeline_store
    pipeline_ids = [
        (await store1.async_create_item(pipeline)).id for pipeline in pipelines
    ]
    assert len(store1.data) == 4  # 3 manually created plus a default pipeline
    assert store1.async_get_preferred_item() == list(store1.data)[0]

    await store1.async_delete_item(pipeline_ids[1])
    assert len(store1.data) == 3

    store2 = PipelineStorageCollection(
        PipelineStore(
            hass, STORAGE_VERSION, STORAGE_KEY, minor_version=STORAGE_VERSION_MINOR
        )
    )
    await flush_store(store1.store)
    await store2.async_load()

    assert len(store2.data) == 3

    assert store1.data is not store2.data
    assert store1.data == store2.data
    assert store1.async_get_preferred_item() == store2.async_get_preferred_item()


@pytest.fixture(autouse=True)
def mock_chat_session_id() -> Generator[Mock]:
    """Mock the conversation ID of chat sessions."""
    with patch(
        "homeassistant.helpers.chat_session.secure_ulid_now", return_value="mock-ulid"
    ) as mock_ulid_now:
        yield mock_ulid_now


@pytest.fixture(autouse=True)
def mock_tts_token() -> Generator[None]:
    """Mock the TTS token for URLs."""
    with patch("secrets.token_urlsafe", return_value="mocked-token"):
        yield


async def test_loading_pipelines_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test loading stored pipelines on start."""
    id_1 = "01GX8ZWBAQYWNB1XV3EXEZ75DY"
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": STORAGE_VERSION_MINOR,
        "key": "assist_pipeline.pipelines",
        "data": {
            "items": [
                {
                    "conversation_engine": conversation.HOME_ASSISTANT_AGENT,
                    "conversation_language": "language_1",
                    "id": id_1,
                    "language": "language_1",
                    "name": "name_1",
                    "stt_engine": "stt_engine_1",
                    "stt_language": "language_1",
                    "tts_engine": "tts_engine_1",
                    "tts_language": "language_1",
                    "tts_voice": "Arnold Schwarzenegger",
                    "wake_word_entity": "wakeword_entity_1",
                    "wake_word_id": "wakeword_id_1",
                },
                {
                    "conversation_engine": "conversation_engine_2",
                    "conversation_language": "language_2",
                    "id": "01GX8ZWBAQTKFQNK4W7Q4CTRCX",
                    "language": "language_2",
                    "name": "name_2",
                    "stt_engine": "stt_engine_2",
                    "stt_language": "language_2",
                    "tts_engine": "tts_engine_2",
                    "tts_language": "language_2",
                    "tts_voice": "The Voice",
                    "wake_word_entity": "wakeword_entity_2",
                    "wake_word_id": "wakeword_id_2",
                },
                {
                    "conversation_engine": "conversation_engine_3",
                    "conversation_language": "language_3",
                    "id": "01GX8ZWBAQSV1HP3WGJPFWEJ8J",
                    "language": "language_3",
                    "name": "name_3",
                    "stt_engine": None,
                    "stt_language": None,
                    "tts_engine": None,
                    "tts_language": None,
                    "tts_voice": None,
                    "wake_word_entity": "wakeword_entity_3",
                    "wake_word_id": "wakeword_id_3",
                },
            ],
            "preferred_item": id_1,
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 3
    assert store.async_get_preferred_item() == id_1
    assert store.data[id_1].conversation_engine == conversation.HOME_ASSISTANT_AGENT


async def test_migrate_pipeline_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test loading stored pipelines from an older version."""
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": "assist_pipeline.pipelines",
        "data": {
            "items": [
                {
                    "conversation_engine": "conversation_engine_1",
                    "conversation_language": "language_1",
                    "id": "01GX8ZWBAQYWNB1XV3EXEZ75DY",
                    "language": "language_1",
                    "name": "name_1",
                    "stt_engine": "stt_engine_1",
                    "stt_language": "language_1",
                    "tts_engine": "tts_engine_1",
                    "tts_language": "language_1",
                    "tts_voice": "Arnold Schwarzenegger",
                },
                {
                    "conversation_engine": "conversation_engine_2",
                    "conversation_language": "language_2",
                    "id": "01GX8ZWBAQTKFQNK4W7Q4CTRCX",
                    "language": "language_2",
                    "name": "name_2",
                    "stt_engine": "stt_engine_2",
                    "stt_language": "language_2",
                    "tts_engine": "tts_engine_2",
                    "tts_language": "language_2",
                    "tts_voice": "The Voice",
                },
                {
                    "conversation_engine": "conversation_engine_3",
                    "conversation_language": "language_3",
                    "id": "01GX8ZWBAQSV1HP3WGJPFWEJ8J",
                    "language": "language_3",
                    "name": "name_3",
                    "stt_engine": None,
                    "stt_language": None,
                    "tts_engine": None,
                    "tts_language": None,
                    "tts_voice": None,
                },
            ],
            "preferred_item": "01GX8ZWBAQYWNB1XV3EXEZ75DY",
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 3
    assert store.async_get_preferred_item() == "01GX8ZWBAQYWNB1XV3EXEZ75DY"


@pytest.mark.usefixtures("init_supporting_components")
@pytest.mark.usefixtures("disable_tts_entity")
async def test_create_default_pipeline(hass: HomeAssistant) -> None:
    """Test async_create_default_pipeline."""
    assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    assert (
        await async_create_default_pipeline(
            hass,
            stt_engine_id="bla",
            tts_engine_id="bla",
            pipeline_name="Bla pipeline",
        )
        is None
    )
    assert await async_create_default_pipeline(
        hass,
        stt_engine_id="test",
        tts_engine_id="test",
        pipeline_name="Test pipeline",
    ) == Pipeline(
        conversation_engine="conversation.home_assistant",
        conversation_language="en",
        id=ANY,
        language="en",
        name="Test pipeline",
        stt_engine="test",
        stt_language="en-US",
        tts_engine="test",
        tts_language="en-US",
        tts_voice="james_earl_jones",
        wake_word_entity=None,
        wake_word_id=None,
    )


async def test_get_pipeline(hass: HomeAssistant) -> None:
    """Test async_get_pipeline."""
    assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    # Test we get the preferred pipeline if none is specified
    pipeline = async_get_pipeline(hass, None)
    assert pipeline.id == store.async_get_preferred_item()

    # Test getting a specific pipeline
    assert pipeline is async_get_pipeline(hass, pipeline.id)


async def test_get_pipelines(hass: HomeAssistant) -> None:
    """Test async_get_pipelines."""
    assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    pipelines = async_get_pipelines(hass)
    assert list(pipelines) == [
        Pipeline(
            conversation_engine="conversation.home_assistant",
            conversation_language="en",
            id=ANY,
            language="en",
            name="Home Assistant",
            stt_engine=None,
            stt_language=None,
            tts_engine=None,
            tts_language=None,
            tts_voice=None,
            wake_word_entity=None,
            wake_word_id=None,
        )
    ]


@pytest.mark.parametrize(
    ("ha_language", "ha_country", "conv_language", "pipeline_language"),
    [
        ("en", None, "en", "en"),
        ("de", "de", "de", "de"),
        ("de", "ch", "de-CH", "de"),
        ("en", "us", "en", "en"),
        ("en", "uk", "en", "en"),
        ("pt", "pt", "pt", "pt"),
        ("pt", "br", "pt-BR", "pt"),
    ],
)
async def test_default_pipeline_no_stt_tts(
    hass: HomeAssistant,
    ha_language: str,
    ha_country: str | None,
    conv_language: str,
    pipeline_language: str,
) -> None:
    """Test async_get_pipeline."""
    hass.config.country = ha_country
    hass.config.language = ha_language
    assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    # Check the default pipeline
    pipeline = async_get_pipeline(hass, None)
    assert pipeline == Pipeline(
        conversation_engine="conversation.home_assistant",
        conversation_language=conv_language,
        id=pipeline.id,
        language=pipeline_language,
        name="Home Assistant",
        stt_engine=None,
        stt_language=None,
        tts_engine=None,
        tts_language=None,
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )


@pytest.mark.parametrize(
    (
        "ha_language",
        "ha_country",
        "conv_language",
        "pipeline_language",
        "stt_language",
        "tts_language",
    ),
    [
        ("en", None, "en", "en", "en", "en"),
        ("de", "de", "de", "de", "de", "de"),
        ("de", "ch", "de-CH", "de", "de-CH", "de-CH"),
        ("en", "us", "en", "en", "en", "en"),
        ("en", "uk", "en", "en", "en", "en"),
        ("pt", "pt", "pt", "pt", "pt", "pt"),
        ("pt", "br", "pt-BR", "pt", "pt-br", "pt-br"),
    ],
)
@pytest.mark.usefixtures("init_supporting_components")
@pytest.mark.usefixtures("disable_tts_entity")
async def test_default_pipeline(
    hass: HomeAssistant,
    mock_stt_provider_entity: MockSTTProviderEntity,
    mock_tts_provider: MockTTSProvider,
    ha_language: str,
    ha_country: str | None,
    conv_language: str,
    pipeline_language: str,
    stt_language: str,
    tts_language: str,
) -> None:
    """Test async_get_pipeline."""
    hass.config.country = ha_country
    hass.config.language = ha_language

    with (
        patch.object(mock_stt_provider_entity, "_supported_languages", MANY_LANGUAGES),
        patch.object(mock_tts_provider, "_supported_languages", MANY_LANGUAGES),
    ):
        assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    # Check the default pipeline
    pipeline = async_get_pipeline(hass, None)
    assert pipeline == Pipeline(
        conversation_engine="conversation.home_assistant",
        conversation_language=conv_language,
        id=pipeline.id,
        language=pipeline_language,
        name="Home Assistant",
        stt_engine="stt.mock_stt",
        stt_language=stt_language,
        tts_engine="test",
        tts_language=tts_language,
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )


@pytest.mark.usefixtures("init_supporting_components")
@pytest.mark.usefixtures("disable_tts_entity")
async def test_default_pipeline_unsupported_stt_language(
    hass: HomeAssistant, mock_stt_provider_entity: MockSTTProviderEntity
) -> None:
    """Test async_get_pipeline."""
    with patch.object(mock_stt_provider_entity, "_supported_languages", ["smurfish"]):
        assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    # Check the default pipeline
    pipeline = async_get_pipeline(hass, None)
    assert pipeline == Pipeline(
        conversation_engine="conversation.home_assistant",
        conversation_language="en",
        id=pipeline.id,
        language="en",
        name="Home Assistant",
        stt_engine=None,
        stt_language=None,
        tts_engine="test",
        tts_language="en-US",
        tts_voice="james_earl_jones",
        wake_word_entity=None,
        wake_word_id=None,
    )


@pytest.mark.usefixtures("init_supporting_components")
@pytest.mark.usefixtures("disable_tts_entity")
async def test_default_pipeline_unsupported_tts_language(
    hass: HomeAssistant, mock_tts_provider: MockTTSProvider
) -> None:
    """Test async_get_pipeline."""
    with patch.object(mock_tts_provider, "_supported_languages", ["smurfish"]):
        assert await async_setup_component(hass, DOMAIN, {})

    pipeline_data: PipelineData = hass.data[DOMAIN]
    store = pipeline_data.pipeline_store
    assert len(store.data) == 1

    # Check the default pipeline
    pipeline = async_get_pipeline(hass, None)
    assert pipeline == Pipeline(
        conversation_engine="conversation.home_assistant",
        conversation_language="en",
        id=pipeline.id,
        language="en",
        name="Home Assistant",
        stt_engine="stt.mock_stt",
        stt_language="en-US",
        tts_engine=None,
        tts_language=None,
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )


async def test_update_pipeline(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test async_update_pipeline."""
    assert await async_setup_component(hass, DOMAIN, {})

    pipelines = async_get_pipelines(hass)
    pipelines = list(pipelines)
    assert pipelines == [
        Pipeline(
            conversation_engine="conversation.home_assistant",
            conversation_language="en",
            id=ANY,
            language="en",
            name="Home Assistant",
            stt_engine=None,
            stt_language=None,
            tts_engine=None,
            tts_language=None,
            tts_voice=None,
            wake_word_entity=None,
            wake_word_id=None,
        )
    ]

    pipeline = pipelines[0]
    await async_update_pipeline(
        hass,
        pipeline,
        conversation_engine="homeassistant_1",
        conversation_language="de",
        language="de",
        name="Home Assistant 1",
        stt_engine="stt.test_1",
        stt_language="de",
        tts_engine="test_1",
        tts_language="de",
        tts_voice="test_voice",
        wake_word_entity="wake_work.test_1",
        wake_word_id="wake_word_id_1",
    )

    pipelines = async_get_pipelines(hass)
    pipelines = list(pipelines)
    pipeline = pipelines[0]
    assert pipelines == [
        Pipeline(
            conversation_engine="homeassistant_1",
            conversation_language="de",
            id=pipeline.id,
            language="de",
            name="Home Assistant 1",
            stt_engine="stt.test_1",
            stt_language="de",
            tts_engine="test_1",
            tts_language="de",
            tts_voice="test_voice",
            wake_word_entity="wake_work.test_1",
            wake_word_id="wake_word_id_1",
        )
    ]
    assert len(hass_storage[STORAGE_KEY]["data"]["items"]) == 1
    assert hass_storage[STORAGE_KEY]["data"]["items"][0] == {
        "conversation_engine": "homeassistant_1",
        "conversation_language": "de",
        "id": pipeline.id,
        "language": "de",
        "name": "Home Assistant 1",
        "stt_engine": "stt.test_1",
        "stt_language": "de",
        "tts_engine": "test_1",
        "tts_language": "de",
        "tts_voice": "test_voice",
        "wake_word_entity": "wake_work.test_1",
        "wake_word_id": "wake_word_id_1",
        "prefer_local_intents": False,
        "waiting_phrases": [],
    }

    await async_update_pipeline(
        hass,
        pipeline,
        stt_engine="stt.test_2",
        stt_language="en",
        tts_engine="test_2",
        tts_language="en",
    )

    pipelines = async_get_pipelines(hass)
    pipelines = list(pipelines)
    assert pipelines == [
        Pipeline(
            conversation_engine="homeassistant_1",
            conversation_language="de",
            id=pipeline.id,
            language="de",
            name="Home Assistant 1",
            stt_engine="stt.test_2",
            stt_language="en",
            tts_engine="test_2",
            tts_language="en",
            tts_voice="test_voice",
            wake_word_entity="wake_work.test_1",
            wake_word_id="wake_word_id_1",
        )
    ]
    assert len(hass_storage[STORAGE_KEY]["data"]["items"]) == 1
    assert hass_storage[STORAGE_KEY]["data"]["items"][0] == {
        "conversation_engine": "homeassistant_1",
        "conversation_language": "de",
        "id": pipeline.id,
        "language": "de",
        "name": "Home Assistant 1",
        "stt_engine": "stt.test_2",
        "stt_language": "en",
        "tts_engine": "test_2",
        "tts_language": "en",
        "tts_voice": "test_voice",
        "wake_word_entity": "wake_work.test_1",
        "wake_word_id": "wake_word_id_1",
        "prefer_local_intents": False,
        "waiting_phrases": [],
    }


async def test_loading_waiting_phrases_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test pipelines stored with and without waiting phrases load."""
    pipeline_data = {
        "conversation_engine": conversation.HOME_ASSISTANT_AGENT,
        "conversation_language": "en",
        "language": "en",
        "stt_engine": None,
        "stt_language": None,
        "tts_engine": None,
        "tts_language": None,
        "tts_voice": None,
        "wake_word_entity": None,
        "wake_word_id": None,
    }
    id_without_phrases = "01GX8ZWBAQYWNB1XV3EXEZ75DY"
    id_with_phrases = "01GX8ZWBAQTKFQNK4W7Q4CTRCX"
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": STORAGE_VERSION_MINOR,
        "key": "assist_pipeline.pipelines",
        "data": {
            "items": [
                {"id": id_without_phrases, "name": "name_1"} | pipeline_data,
                {"id": id_with_phrases, "name": "name_2"}
                | pipeline_data
                | {"waiting_phrases": ["One moment.", "Let me check."]},
            ],
            "preferred_item": id_without_phrases,
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})

    store = hass.data[DOMAIN].pipeline_store
    assert store.data[id_without_phrases].waiting_phrases == ()
    assert store.data[id_with_phrases].waiting_phrases == (
        "One moment.",
        "Let me check.",
    )


async def test_update_waiting_phrases(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test updating the waiting phrases of a pipeline."""
    assert await async_setup_component(hass, DOMAIN, {})

    await async_update_pipeline(hass, async_get_pipeline(hass), waiting_phrases=("A",))

    assert async_get_pipeline(hass).waiting_phrases == ("A",)
    hash(async_get_pipeline(hass))
    assert hass_storage[STORAGE_KEY]["data"]["items"][0]["waiting_phrases"] == ["A"]


def test_fallback_intent_filter() -> None:
    """Test that we filter the right things."""
    assert (
        _async_local_fallback_intent_filter(
            RecognizeResult(
                intent=Intent(intent.INTENT_GET_STATE),
                intent_data=IntentData([]),
                entities={},
                entities_list=[],
            )
        )
        is True
    )
    assert (
        _async_local_fallback_intent_filter(
            RecognizeResult(
                intent=Intent(media_player.INTENT_MEDIA_SEARCH_AND_PLAY),
                intent_data=IntentData([]),
                entities={},
                entities_list=[],
            )
        )
        is True
    )
    assert (
        _async_local_fallback_intent_filter(
            RecognizeResult(
                intent=Intent(intent.INTENT_NEVERMIND),
                intent_data=IntentData([]),
                entities={},
                entities_list=[],
            )
        )
        is False
    )
    assert (
        _async_local_fallback_intent_filter(
            RecognizeResult(
                intent=Intent(intent.INTENT_TURN_ON),
                intent_data=IntentData([]),
                entities={},
                entities_list=[],
            )
        )
        is False
    )


async def test_wake_word_detection_aborted(
    hass: HomeAssistant,
    mock_stt_provider: MockSTTProvider,
    mock_wake_word_provider_entity: MockWakeWordEntity,
    init_components,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test wake word stream is first detected, then aborted."""

    events: list[assist_pipeline.PipelineEvent] = []

    async def audio_data():
        yield make_10ms_chunk(b"silence!")
        yield make_10ms_chunk(b"wake word!")
        yield make_10ms_chunk(b"part1")
        yield make_10ms_chunk(b"part2")
        yield b""

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        session=mock_chat_session,
        device_id=None,
        stt_metadata=stt.SpeechMetadata(
            language="",
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        ),
        stt_stream=audio_data(),
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.WAKE_WORD,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
            tts_audio_output=None,
            wake_word_settings=assist_pipeline.WakeWordSettings(
                audio_seconds_to_buffer=1.5
            ),
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        ),
    )
    await pipeline_input.validate()

    updates = pipeline.to_json()
    updates.pop("id")
    await pipeline_store.async_update_item(
        pipeline_id,
        updates,
    )
    await pipeline_input.execute()

    assert process_events(events) == snapshot


def test_pipeline_run_equality(hass: HomeAssistant, init_components) -> None:
    """Test that pipeline run equality uses unique id."""

    def event_callback(event):
        pass

    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass)
    run_1 = PipelineRun(
        hass,
        context=Context(),
        pipeline=pipeline,
        start_stage=assist_pipeline.PipelineStage.STT,
        end_stage=assist_pipeline.PipelineStage.TTS,
        event_callback=event_callback,
    )
    run_2 = PipelineRun(
        hass,
        context=Context(),
        pipeline=pipeline,
        start_stage=assist_pipeline.PipelineStage.STT,
        end_stage=assist_pipeline.PipelineStage.TTS,
        event_callback=event_callback,
    )

    assert run_1 == run_1  # noqa: PLR0124
    assert run_1 != run_2
    assert run_1 != 1234


async def test_pipeline_run_delegates_to_processor(
    hass: HomeAssistant,
    init_components: None,
    mock_chat_session: chat_session.ChatSession,
) -> None:
    """Test that the run controller delegates processing and owns the lifecycle."""
    events: list[assist_pipeline.PipelineEvent] = []
    processor = Mock(
        response_audio=None,
        supports_streaming_response=False,
        async_validate=AsyncMock(),
        async_execute=AsyncMock(),
        invalidate=Mock(),
        cleanup=Mock(),
    )

    with patch(
        "homeassistant.components.assist_pipeline.run._create_pipeline_processor",
        return_value=processor,
    ):
        pipeline_input = PipelineInput(
            intent_input="test input",
            session=mock_chat_session,
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=assist_pipeline.pipeline.async_get_pipeline(hass),
                start_stage=assist_pipeline.PipelineStage.INTENT,
                end_stage=assist_pipeline.PipelineStage.INTENT,
                event_callback=events.append,
            ),
        )

    await pipeline_input.execute(validate=True)

    assert processor.async_validate.await_args.args[0] is pipeline_input
    assert processor.async_execute.await_args.args[0] is pipeline_input
    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.RUN_END,
    ]


async def test_text_only_run_does_not_start_debug_recording_thread(
    hass: HomeAssistant,
    init_components,
    tmp_path: Path,
) -> None:
    """Test that text-only runs do not start debug recording."""
    hass.data[DATA_CONFIG][CONF_DEBUG_RECORDING_DIR] = str(tmp_path)

    events: list[assist_pipeline.PipelineEvent] = []
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass)
    run = PipelineRun(
        hass,
        context=Context(),
        pipeline=pipeline,
        start_stage=assist_pipeline.PipelineStage.INTENT,
        end_stage=assist_pipeline.PipelineStage.INTENT,
        event_callback=events.append,
    )

    run.start(conversation_id="mock-ulid", device_id=None, satellite_id=None)
    assert run.debug_recording_thread is None
    assert run.debug_recording_queue is None

    await run.end()

    assert not any(tmp_path.iterdir())


async def test_tts_audio_output(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_tts_entity: MockTTSProvider,
    init_components,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test using tts_audio_output with wav sets options correctly."""
    client = await hass_client()
    assert await async_setup_component(hass, media_source.DOMAIN, {})

    events: list[assist_pipeline.PipelineEvent] = []

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        tts_input="This is a test.",
        session=mock_chat_session,
        device_id=None,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.TTS,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
            tts_audio_output="wav",
        ),
    )
    await pipeline_input.validate()

    # Verify TTS audio settings
    processor = pipeline_input.run._processor
    assert isinstance(processor, _DefaultPipelineProcessor)
    assert processor.tts_stream is not None
    assert processor.tts_stream.options is not None
    assert (
        processor.tts_stream.options.get(TextToSpeechCommonOption.PREFERRED_FORMAT)
        == "wav"
    )
    assert (
        processor.tts_stream.options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE)
        == 16000
    )
    assert (
        processor.tts_stream.options.get(
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS
        )
        == 1
    )

    with patch.object(mock_tts_entity, "get_tts_audio") as mock_get_tts_audio:
        await pipeline_input.execute()

        for event in events:
            if event.type == assist_pipeline.PipelineEventType.TTS_END:
                # We must fetch the media URL to trigger the TTS
                assert event.data
                await client.get(event.data["tts_output"]["url"])

        # Ensure that no unsupported options were passed in
        assert mock_get_tts_audio.called
        options = mock_get_tts_audio.call_args_list[0].kwargs["options"]
        extra_options = set(options).difference(mock_tts_entity.supported_options)
        assert len(extra_options) == 0, extra_options


async def test_tts_wav_preferred_format(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_tts_entity: MockTTSEntity,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test that preferred format options are given to the TTS system if supported."""
    client = await hass_client()
    assert await async_setup_component(hass, media_source.DOMAIN, {})

    events: list[assist_pipeline.PipelineEvent] = []

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        tts_input="This is a test.",
        session=mock_chat_session,
        device_id=None,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.TTS,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
            tts_audio_output="wav",
        ),
    )
    await pipeline_input.validate()

    # Make the TTS provider support preferred format options
    supported_options = list(mock_tts_entity.supported_options or [])
    supported_options.extend(
        [
            TextToSpeechCommonOption.PREFERRED_FORMAT,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES,
        ]
    )

    with (
        patch.object(mock_tts_entity, "_supported_options", supported_options),
        patch.object(mock_tts_entity, "get_tts_audio") as mock_get_tts_audio,
    ):
        await pipeline_input.execute()

        for event in events:
            if event.type == assist_pipeline.PipelineEventType.TTS_END:
                # We must fetch the media URL to trigger the TTS
                assert event.data
                await client.get(event.data["tts_output"]["url"])

        assert mock_get_tts_audio.called
        options = mock_get_tts_audio.call_args_list[0].kwargs["options"]

        # We should have received preferred format options in get_tts_audio
        assert options.get(TextToSpeechCommonOption.PREFERRED_FORMAT) == "wav"
        assert int(options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE)) == 16000
        assert int(options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS)) == 1
        assert int(options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES)) == 2


async def test_tts_dict_preferred_format(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_tts_entity: MockTTSEntity,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test that preferred format options are given to the TTS system if supported."""
    client = await hass_client()
    assert await async_setup_component(hass, media_source.DOMAIN, {})

    events: list[assist_pipeline.PipelineEvent] = []

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        tts_input="This is a test.",
        session=mock_chat_session,
        device_id=None,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.TTS,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
            tts_audio_output={
                TextToSpeechCommonOption.PREFERRED_FORMAT: "flac",
                TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: 48000,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: 2,
                TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES: 2,
            },
        ),
    )
    await pipeline_input.validate()

    # Make the TTS provider support preferred format options
    supported_options = list(mock_tts_entity.supported_options or [])
    supported_options.extend(
        [
            TextToSpeechCommonOption.PREFERRED_FORMAT,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS,
            TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES,
        ]
    )

    with (
        patch.object(mock_tts_entity, "_supported_options", supported_options),
        patch.object(mock_tts_entity, "get_tts_audio") as mock_get_tts_audio,
    ):
        await pipeline_input.execute()

        for event in events:
            if event.type == assist_pipeline.PipelineEventType.TTS_END:
                # We must fetch the media URL to trigger the TTS
                assert event.data
                await client.get(event.data["tts_output"]["url"])

        assert mock_get_tts_audio.called
        options = mock_get_tts_audio.call_args_list[0].kwargs["options"]

        # We should have received preferred format options in get_tts_audio
        assert options.get(TextToSpeechCommonOption.PREFERRED_FORMAT) == "flac"
        assert int(options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE)) == 48000
        assert int(options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS)) == 2
        assert int(options.get(TextToSpeechCommonOption.PREFERRED_SAMPLE_BYTES)) == 2


async def test_sentence_trigger_overrides_conversation_agent(
    hass: HomeAssistant,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test sentence triggers checked before non-default agent."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "conversation",
                    "command": [
                        "test trigger sentence",
                    ],
                },
                "action": {
                    "set_conversation_response": "test trigger response",
                },
            }
        },
    )

    events: list[assist_pipeline.PipelineEvent] = []

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="test trigger sentence",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )

    # Ensure prepare succeeds
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ):
        await pipeline_input.validate()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse"
    ) as mock_async_converse:
        await pipeline_input.execute()

        # Sentence trigger should have been handled
        mock_async_converse.assert_not_called()

        # Verify sentence trigger response
        intent_end_event = next(
            (
                e
                for e in events
                if e.type == assist_pipeline.PipelineEventType.INTENT_END
            ),
            None,
        )
        assert (intent_end_event is not None) and intent_end_event.data
        assert intent_end_event.data["processed_locally"] is True
        assert (
            intent_end_event.data["intent_output"]["response"]["speech"]["plain"][
                "speech"
            ]
            == "test trigger response"
        )


async def test_prefer_local_intents(
    hass: HomeAssistant,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test that the default agent is checked first when local intents are preferred."""
    events: list[assist_pipeline.PipelineEvent] = []

    # Reuse custom sentences in test config
    class OrderBeerIntentHandler(intent.IntentHandler):
        intent_type = "OrderBeer"

        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            response = intent_obj.create_response()
            response.async_set_speech("Order confirmed")
            return response

    handler = OrderBeerIntentHandler()
    intent.async_register(hass, handler)

    # Fake a test agent and prefer local intents
    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, conversation_engine="test-agent", prefer_local_intents=True
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="I'd like to order a stout please",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )

    # Ensure prepare succeeds
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ):
        await pipeline_input.validate()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse"
    ) as mock_async_converse:
        await pipeline_input.execute()

        # Test agent should not have been called
        mock_async_converse.assert_not_called()

        # Verify local intent response
        intent_end_event = next(
            (
                e
                for e in events
                if e.type == assist_pipeline.PipelineEventType.INTENT_END
            ),
            None,
        )
        assert (intent_end_event is not None) and intent_end_event.data
        assert intent_end_event.data["processed_locally"] is True
        assert (
            intent_end_event.data["intent_output"]["response"]["speech"]["plain"][
                "speech"
            ]
            == "Order confirmed"
        )


@pytest.mark.usefixtures("init_components")
async def test_prefer_local_intents_match_failed(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test that a local intent without targets leaves no trace for the agent."""

    class OrderBeerIntentHandler(intent.IntentHandler):
        intent_type = "OrderBeer"

        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            raise intent.MatchFailedError(
                result=intent.MatchTargetsResult(is_match=False),
                constraints=intent.MatchTargetsConstraints(),
            )

    intent.async_register(hass, OrderBeerIntentHandler())

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, conversation_engine="test-agent", prefer_local_intents=True
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="I'd like to order a stout please",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=lambda event: None,
        ),
    )

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ):
        await pipeline_input.validate()

    agent_chat_log_roles: list[str] = []

    async def mock_converse(**kwargs: Any) -> conversation.ConversationResult:
        with (
            chat_session.async_get_chat_session(
                hass, kwargs["conversation_id"], context=None
            ) as session,
            conversation.async_get_chat_log(hass, session) as chat_log,
        ):
            agent_chat_log_roles.extend(content.role for content in chat_log.content)
        response = intent.IntentResponse(language=hass.config.language)
        response.async_set_speech("Agent response")
        return conversation.ConversationResult(response=response)

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        side_effect=mock_converse,
    ):
        await pipeline_input.execute()

    assert agent_chat_log_roles == ["system", "user"]


async def test_reply_of_agent_without_chat_log(
    hass: HomeAssistant,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test the speech of an agent that does not use the chat log is its reply."""
    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, conversation_engine="test-agent"
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="Hello",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=lambda event: None,
        ),
    )

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ):
        await pipeline_input.validate()

    response = intent.IntentResponse(language=hass.config.language)
    response.async_set_speech("Agent response")
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(response=response),
    ):
        await pipeline_input.execute()

    with conversation.async_get_chat_log(hass, mock_chat_session) as chat_log:
        assert [(c.role, c.content) for c in chat_log.content[1:]] == [
            ("user", "Hello"),
            ("assistant", "Agent response"),
        ]
        assert chat_log.content[-1].agent_id == "test-agent"


async def test_intent_continue_conversation(
    hass: HomeAssistant,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test that a conversation agent flagging continue conversation gets response."""
    events: list[assist_pipeline.PipelineEvent] = []

    # Fake a test agent and prefer local intents
    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, conversation_engine="test-agent"
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="Set a timer",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )

    # Ensure prepare succeeds
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ):
        await pipeline_input.validate()

    response = intent.IntentResponse("en")
    response.async_set_speech("For how long?")

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(
            response=response,
            conversation_id=mock_chat_session.conversation_id,
            continue_conversation=True,
        ),
    ) as mock_async_converse:
        await pipeline_input.execute()

        mock_async_converse.assert_called()

    results = [
        event.data
        for event in events
        if event.type
        in (
            assist_pipeline.PipelineEventType.INTENT_START,
            assist_pipeline.PipelineEventType.INTENT_END,
        )
    ]
    assert results[1]["intent_output"]["continue_conversation"] is True

    # Change conversation agent to default one and register
    # sentence trigger that should not be called
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, conversation_engine=None
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "conversation",
                    "command": ["Hello"],
                },
                "action": {
                    "set_conversation_response": "test trigger response",
                },
            }
        },
    )

    # Because we did continue conversation, it should respond to the test agent again.
    events.clear()

    pipeline_input = PipelineInput(
        intent_input="Hello",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )

    # Ensure prepare succeeds
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ) as mock_prepare:
        await pipeline_input.validate()

    # It requested test agent even if that was not default agent.
    assert mock_prepare.mock_calls[0][1][1] == "test-agent"

    response = intent.IntentResponse("en")
    response.async_set_speech("Timer set for 20 minutes")

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(
            response=response,
            conversation_id=mock_chat_session.conversation_id,
        ),
    ) as mock_async_converse:
        await pipeline_input.execute()

        mock_async_converse.assert_called()

    # Snapshot will show it was still handled by the test agent and not default agent
    results = [
        event.data
        for event in events
        if event.type
        in (
            assist_pipeline.PipelineEventType.INTENT_START,
            assist_pipeline.PipelineEventType.INTENT_END,
        )
    ]
    assert results[0]["engine"] == "test-agent"
    assert results[1]["intent_output"]["continue_conversation"] is False


async def test_stt_language_used_instead_of_conversation_language(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test STT language is used first when conversation language is '*'."""
    client = await hass_ws_client(hass)

    events: list[assist_pipeline.PipelineEvent] = []

    await client.send_json_auto_id(
        {
            "type": "assist_pipeline/pipeline/create",
            "conversation_engine": conversation.HOME_ASSISTANT_AGENT,
            "conversation_language": MATCH_ALL,
            "language": "en",
            "name": "test_name",
            "stt_engine": "test",
            "stt_language": "en-US",
            "tts_engine": "test",
            "tts_language": "en-US",
            "tts_voice": "Arnold Schwarzenegger",
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    pipeline_id = msg["result"]["id"]
    pipeline = assist_pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="test input",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )
    await pipeline_input.validate()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(
            intent.IntentResponse(pipeline.language)
        ),
    ) as mock_async_converse:
        await pipeline_input.execute()

        # Check intent start event
        assert process_events(events) == snapshot
        intent_start: assist_pipeline.PipelineEvent | None = None
        for event in events:
            if event.type == assist_pipeline.PipelineEventType.INTENT_START:
                intent_start = event
                break

        assert intent_start is not None

        # STT language (en-US) should be used instead of '*'
        assert intent_start.data.get("language") == pipeline.stt_language

        # Check input to async_converse
        mock_async_converse.assert_called_once()
        assert (
            mock_async_converse.call_args_list[0].kwargs.get("language")
            == pipeline.stt_language
        )


async def test_tts_language_used_instead_of_conversation_language(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test TTS language used after STT when conversation language is '*'."""
    client = await hass_ws_client(hass)

    events: list[assist_pipeline.PipelineEvent] = []

    await client.send_json_auto_id(
        {
            "type": "assist_pipeline/pipeline/create",
            "conversation_engine": conversation.HOME_ASSISTANT_AGENT,
            "conversation_language": MATCH_ALL,
            "language": "en",
            "name": "test_name",
            "stt_engine": None,
            "stt_language": None,
            "tts_engine": None,
            "tts_language": "en-us",
            "tts_voice": "Arnold Schwarzenegger",
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    pipeline_id = msg["result"]["id"]
    pipeline = assist_pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="test input",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )
    await pipeline_input.validate()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(
            intent.IntentResponse(pipeline.language)
        ),
    ) as mock_async_converse:
        await pipeline_input.execute()

        # Check intent start event
        assert process_events(events) == snapshot
        intent_start: assist_pipeline.PipelineEvent | None = None
        for event in events:
            if event.type == assist_pipeline.PipelineEventType.INTENT_START:
                intent_start = event
                break

        assert intent_start is not None

        # STT language (en-US) should be used instead of '*'
        assert intent_start.data.get("language") == pipeline.tts_language

        # Check input to async_converse
        mock_async_converse.assert_called_once()
        assert (
            mock_async_converse.call_args_list[0].kwargs.get("language")
            == pipeline.tts_language
        )


async def test_pipeline_language_used_instead_of_conversation_language(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test pipeline language used last when conversation language is '*'."""
    client = await hass_ws_client(hass)

    events: list[assist_pipeline.PipelineEvent] = []

    await client.send_json_auto_id(
        {
            "type": "assist_pipeline/pipeline/create",
            "conversation_engine": conversation.HOME_ASSISTANT_AGENT,
            "conversation_language": MATCH_ALL,
            "language": "en",
            "name": "test_name",
            "stt_engine": None,
            "stt_language": None,
            "tts_engine": None,
            "tts_language": None,
            "tts_voice": None,
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    pipeline_id = msg["result"]["id"]
    pipeline = assist_pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="test input",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.INTENT,
            event_callback=events.append,
        ),
    )
    await pipeline_input.validate()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(
            intent.IntentResponse(pipeline.language)
        ),
    ) as mock_async_converse:
        await pipeline_input.execute()

        # Check intent start event
        assert process_events(events) == snapshot
        intent_start: assist_pipeline.PipelineEvent | None = None
        for event in events:
            if event.type == assist_pipeline.PipelineEventType.INTENT_START:
                intent_start = event
                break

        assert intent_start is not None

        # STT language (en-US) should be used instead of '*'
        assert intent_start.data.get("language") == pipeline.language

        # Check input to async_converse
        mock_async_converse.assert_called_once()
        assert (
            mock_async_converse.call_args_list[0].kwargs.get("language")
            == pipeline.language
        )


@pytest.mark.parametrize(
    ("to_stream_deltas", "expected_chunks", "chunk_text"),
    [
        # Size below STREAM_RESPONSE_CHUNKS
        (
            (
                [
                    "hello,",
                    " ",
                    "how",
                    " ",
                    "are",
                    " ",
                    "you",
                    "?",
                ],
            ),
            # We always stream when possible, so 1 chunk via streaming method
            1,
            "hello, how are you?",
        ),
        # Size above STREAM_RESPONSE_CHUNKS
        (
            (
                [
                    "hello, ",
                    "how ",
                    "are ",
                    "you",
                    "? ",
                    "I'm ",
                    "doing ",
                    "well",
                    ", ",
                    "thank ",
                    "you",
                    ". ",
                    "What ",
                    "about ",
                    "you",
                    "?",
                    "!",
                ],
            ),
            # We are streamed. First 15 chunks are grouped into 1 chunk
            # and the rest are streamed
            3,
            "hello, how are you? I'm doing well, thank you. What about you?!",
        ),
        # Stream a bit, then a tool call, then stream some more
        (
            (
                [
                    "hello, ",
                    "how ",
                    "are ",
                    "you",
                    "? ",
                ],
                {
                    "tool_calls": [
                        llm.ToolInput(
                            tool_name="test_tool",
                            tool_args={},
                            id="test_tool_id",
                        )
                    ],
                },
                [
                    "I'm ",
                    "doing ",
                    "well",
                    ", ",
                    "thank ",
                    "you",
                    ".",
                ],
            ),
            # 1 chunk before tool call, then 7 after
            8,
            "hello, how are you? I'm doing well, thank you.",
        ),
        # Text ending without whitespace, a tool call, then more text
        (
            (
                [
                    "Let me check the temperature.",
                ],
                {
                    "tool_calls": [
                        llm.ToolInput(
                            tool_name="test_tool",
                            tool_args={},
                            id="test_tool_id",
                        )
                    ],
                },
                [
                    "It is ",
                    "25 degrees.",
                ],
            ),
            # 1 chunk before tool call, the separator, then 2 after
            4,
            "Let me check the temperature. It is 25 degrees.",
        ),
        # Text, then an assistant message with only another tool call
        (
            (
                [
                    "Let me check the temperature.",
                ],
                {
                    "tool_calls": [
                        llm.ToolInput(
                            tool_name="test_tool",
                            tool_args={},
                            id="test_tool_id",
                        )
                    ],
                },
                [],
                {
                    "tool_calls": [
                        llm.ToolInput(
                            tool_name="test_tool",
                            tool_args={},
                            id="test_tool_id_2",
                        )
                    ],
                },
                [
                    "It is ",
                    "25 degrees.",
                ],
            ),
            # 1 chunk before the tool calls, one separator, then 2 after
            4,
            "Let me check the temperature. It is 25 degrees.",
        ),
    ],
)
@freeze_time("2025-10-31 12:00:00")
async def test_chat_log_tts_streaming(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
    mock_tts_entity: MockTTSEntity,
    pipeline_data: PipelineData,
    to_stream_deltas: tuple[dict | list[str]],
    expected_chunks: int,
    chunk_text: str,
) -> None:
    """Test that chat log events are streamed to the TTS entity."""
    text_deltas = [
        delta
        for deltas in to_stream_deltas
        if isinstance(deltas, list)
        for delta in deltas
    ]

    events: list[assist_pipeline.PipelineEvent] = []

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, conversation_engine="test-agent"
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = PipelineInput(
        intent_input="Set a timer",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
        ),
    )

    received_tts = []

    async def async_stream_tts_audio(
        request: tts.TTSAudioRequest,
    ) -> tts.TTSAudioResponse:
        """Mock stream TTS audio."""

        async def gen_data():
            async for msg in request.message_gen:
                received_tts.append(msg)
                yield msg.encode()

        return tts.TTSAudioResponse(
            extension="mp3",
            data_gen=gen_data(),
        )

    async def async_get_tts_audio(
        message: str,
        language: str,
        options: dict[str, Any] | None = None,
    ) -> tts.TtsAudioType:
        """Mock get TTS audio."""
        return ("mp3", b"".join([chunk.encode() for chunk in text_deltas]))

    mock_tts_entity.async_get_tts_audio = async_get_tts_audio
    mock_tts_entity.async_stream_tts_audio = async_stream_tts_audio
    mock_tts_entity.async_supports_streaming_input = Mock(return_value=True)

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=True,
        ),
    ):
        await pipeline_input.validate()

    async def mock_converse(
        hass: HomeAssistant,
        text: str,
        conversation_id: str | None,
        context: Context,
        language: str | None = None,
        agent_id: str | None = None,
        device_id: str | None = None,
        satellite_id: str | None = None,
        extra_system_prompt: str | None = None,
        audio: conversation.ConversationAudioInput | None = None,
        audio_output: conversation.ConversationAudioOutput | None = None,
    ):
        """Mock converse."""
        conversation_input = conversation.ConversationInput(
            text=text,
            context=context,
            conversation_id=conversation_id,
            device_id=device_id,
            satellite_id=satellite_id,
            language=language,
            agent_id=agent_id,
            extra_system_prompt=extra_system_prompt,
            audio=audio,
            audio_output=audio_output,
        )

        async def stream_llm_response():
            for deltas in to_stream_deltas:
                if isinstance(deltas, dict):
                    yield deltas
                else:
                    yield {"role": "assistant"}
                    for chunk in deltas:
                        yield {"content": chunk}

        with (
            chat_session.async_get_chat_session(
                hass, conversation_id, context=None
            ) as session,
            conversation.async_get_chat_log(
                hass,
                session,
                conversation_input,
            ) as chat_log,
        ):
            await chat_log.async_provide_llm_data(
                conversation_input.as_llm_context("test"),
                user_llm_hass_api="assist",
                user_llm_prompt=None,
                user_extra_system_prompt=conversation_input.extra_system_prompt,
            )
            async for _content in chat_log.async_add_delta_content_stream(
                agent_id, stream_llm_response()
            ):
                pass
            intent_response = intent.IntentResponse(language)
            intent_response.async_set_speech("".join(to_stream_deltas[-1]))
            return conversation.ConversationResult(
                response=intent_response,
                conversation_id=chat_log.conversation_id,
                continue_conversation=chat_log.continue_conversation,
            )

    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    mock_tool.async_call.return_value = llm.ToolResult(data="Test response")

    with (
        patch(
            "homeassistant.components.llm.async_get_tools",
            new_callable=AsyncMock,
            return_value=LLMTools(tools=[mock_tool]),
        ),
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
            mock_converse,
        ),
    ):
        await pipeline_input.execute()

    stream = tts.async_get_stream(hass, events[0].data["tts_output"]["token"])
    assert stream is not None
    tts_result = "".join(
        [chunk.decode() async for chunk in stream.async_stream_result()]
    )

    assert tts_result == chunk_text
    assert len(received_tts) == expected_chunks
    assert "".join(received_tts) == chunk_text

    assert process_events(events) == snapshot


class WaitingPhraseRun(NamedTuple):
    """What a pipeline run with a slow agent produced."""

    events: list[assist_pipeline.PipelineEvent]
    received_tts: list[str]
    tts_text_ended: asyncio.Event


async def _async_pass_waiting_phrase_delay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    delay: float = WAITING_PHRASE_DELAY,
) -> None:
    """Let time pass, by default the delay before a waiting phrase."""
    await hass.async_block_till_done()
    freezer.tick(delay)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _mock_agent_converse(
    hass: HomeAssistant, behavior: AgentBehavior, *, error: bool = False
) -> Callable[..., Awaitable[conversation.ConversationResult]]:
    """Return a conversation function that answers with the behavior.

    With error, the result is an error response, as a failed agent gives.
    """

    async def converse(**kwargs: Any) -> conversation.ConversationResult:
        with (
            chat_session.async_get_chat_session(
                hass, kwargs["conversation_id"], context=None
            ) as session,
            conversation.async_get_chat_log(hass, session) as chat_log,
        ):
            speech = await behavior(chat_log, kwargs["agent_id"])
        response = intent.IntentResponse(language=hass.config.language)
        if error:
            response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, speech)
        else:
            response.async_set_speech(speech)
        return conversation.ConversationResult(
            response=response, conversation_id=chat_log.conversation_id
        )

    return converse


async def _fast_agent(chat_log: conversation.ChatLog, agent_id: str) -> str:
    """Answer without taking time."""
    return WAITING_ANSWER


def _slow_agent(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, speech: str = WAITING_ANSWER
) -> AgentBehavior:
    """Return an agent that only returns its speech, after the delay."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_pass_waiting_phrase_delay(hass, freezer)
        return speech

    return behavior


async def _stream_answer(
    chat_log: conversation.ChatLog, agent_id: str, chunks: list[str]
) -> None:
    """Stream the chunks as the answer of the agent."""

    async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
        yield {"role": "assistant"}
        for chunk in chunks:
            yield {"content": chunk}

    async for _content in chat_log.async_add_delta_content_stream(agent_id, deltas()):
        pass


async def _async_prepare_waiting_phrase_pipeline(
    hass: HomeAssistant,
    session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    *,
    waiting_phrases: tuple[str, ...] = (WAITING_PHRASE,),
    conversation_engine: str = "test-agent",
    continue_conversation_agent: str | None = None,
    prefer_local_intents: bool = False,
    supports_streaming_input: bool = True,
    end_stage: assist_pipeline.PipelineStage = assist_pipeline.PipelineStage.TTS,
    intent_input: str = WAITING_INPUT,
    from_speech: bool = False,
) -> tuple[PipelineInput, WaitingPhraseRun]:
    """Return a validated pipeline input and what its run will produce."""
    events: list[assist_pipeline.PipelineEvent] = []
    received_tts: list[str] = []
    tts_text_ended = asyncio.Event()

    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        conversation_engine=conversation_engine,
        prefer_local_intents=prefer_local_intents,
        waiting_phrases=waiting_phrases,
    )
    async_get_pipeline_conversation_data(
        hass, session
    ).continue_conversation_agent = continue_conversation_agent
    if from_speech:
        pipeline_input = _stt_to_intent_input(
            hass,
            session,
            async_get_pipeline(hass),
            end_stage=end_stage,
            event_callback=events.append,
        )
    else:
        pipeline_input = PipelineInput(
            intent_input=intent_input,
            session=session,
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=async_get_pipeline(hass),
                start_stage=assist_pipeline.PipelineStage.INTENT,
                end_stage=end_stage,
                event_callback=events.append,
            ),
        )

    async def async_stream_tts_audio(
        request: tts.TTSAudioRequest,
    ) -> tts.TTSAudioResponse:
        """Mock stream TTS audio."""

        async def gen_data() -> AsyncGenerator[bytes]:
            async for msg in request.message_gen:
                received_tts.append(msg)
                yield msg.encode()
            tts_text_ended.set()

        return tts.TTSAudioResponse(extension="mp3", data_gen=gen_data())

    async def async_get_tts_audio(
        message: str, language: str, options: dict[str, Any] | None = None
    ) -> tts.TtsAudioType:
        """Mock get TTS audio."""
        return ("mp3", message.encode())

    def get_agent_info(hass: HomeAssistant, agent_id: str) -> conversation.AgentInfo:
        """Return info of any agent."""
        return conversation.AgentInfo(
            id=agent_id, name="Test Agent", supports_streaming=False
        )

    mock_tts_entity.async_get_tts_audio = async_get_tts_audio
    mock_tts_entity.async_stream_tts_audio = async_stream_tts_audio
    mock_tts_entity.async_supports_streaming_input = Mock(
        return_value=supports_streaming_input
    )

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        get_agent_info,
    ):
        await pipeline_input.validate()

    return pipeline_input, WaitingPhraseRun(events, received_tts, tts_text_ended)


def _patch_converse(
    converse: Callable[..., Awaitable[conversation.ConversationResult]] | AsyncMock,
) -> AbstractContextManager[Any]:
    """Patch the conversation function the pipeline calls."""
    return patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        converse,
    )


async def _async_run_waiting_phrase_pipeline(
    hass: HomeAssistant,
    session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    converse: Callable[..., Awaitable[conversation.ConversationResult]] | AsyncMock,
    **kwargs: Any,
) -> WaitingPhraseRun:
    """Run a pipeline and return its events and what the TTS engine received."""
    pipeline_input, run = await _async_prepare_waiting_phrase_pipeline(
        hass, session, mock_tts_entity, **kwargs
    )
    with _patch_converse(converse):
        await pipeline_input.execute()
    return run


async def _async_read_tts_stream(
    hass: HomeAssistant, events: list[assist_pipeline.PipelineEvent]
) -> str:
    """Return the text of the TTS stream the run started with."""
    stream = tts.async_get_stream(hass, events[0].data["tts_output"]["token"])
    assert stream is not None
    async with asyncio.timeout(1):
        return "".join([chunk.decode() async for chunk in stream.async_stream_result()])


def _event_data(
    events: list[assist_pipeline.PipelineEvent], event_type: PipelineEventType
) -> list[dict[str, Any]]:
    """Return the data of the events of a type."""
    return [event.data for event in events if event.type == event_type]


def _started_streaming(events: list[assist_pipeline.PipelineEvent]) -> bool:
    """Return whether the response started streaming to text-to-speech."""
    return {"tts_start_streaming": True} in _event_data(
        events, PipelineEventType.INTENT_PROGRESS
    )


def _speech_of_intent_end(events: list[assist_pipeline.PipelineEvent]) -> str:
    """Return the speech in the intent end event."""
    (data,) = _event_data(events, PipelineEventType.INTENT_END)
    return data["intent_output"]["response"]["speech"]["plain"]["speech"]


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_before_streamed_answer(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test a slow agent that streams its answer gets a waiting phrase first."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_pass_waiting_phrase_delay(hass, freezer)
        await _stream_answer(chat_log, agent_id, ["It is ", "25 degrees."])
        return WAITING_ANSWER

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )
    progress = _event_data(run.events, PipelineEventType.INTENT_PROGRESS)
    assert progress.count({"tts_start_streaming": True}) == 1
    first_content = next(
        index
        for index, data in enumerate(progress)
        if data.get("chat_log_delta", {}).get("content")
    )
    assert progress.index({"tts_start_streaming": True}) < first_content
    assert _speech_of_intent_end(run.events) == WAITING_ANSWER
    (tts_start,) = _event_data(run.events, PipelineEventType.TTS_START)
    assert tts_start["tts_input"] == WAITING_ANSWER
    with conversation.async_get_chat_log(hass, mock_chat_session) as chat_log:
        assert [(c.role, c.content) for c in chat_log.content[1:]] == [
            ("user", WAITING_INPUT),
            ("assistant", WAITING_ANSWER),
        ]


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_audio_before_answer(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the audio of the phrase is there while the agent still holds its answer."""
    agent_waiting = asyncio.Event()
    release_answer = asyncio.Event()

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        agent_waiting.set()
        await release_answer.wait()
        await _stream_answer(chat_log, agent_id, ["It is ", "25 degrees."])
        return WAITING_ANSWER

    pipeline_input, run = await _async_prepare_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity
    )
    with _patch_converse(_mock_agent_converse(hass, behavior)):
        task = hass.async_create_background_task(
            pipeline_input.execute(), "waiting phrase run"
        )
        try:
            async with asyncio.timeout(1):
                await agent_waiting.wait()
            stream = tts.async_get_stream(
                hass, run.events[0].data["tts_output"]["token"]
            )
            assert stream is not None
            audio = stream.async_stream_result()

            async def read_first_chunk() -> bytes:
                return await anext(audio)

            first_chunk = hass.async_create_background_task(
                read_first_chunk(), "first audio chunk"
            )
            await _async_pass_waiting_phrase_delay(hass, freezer)
            audio_before_answer = first_chunk.done()
        finally:
            release_answer.set()
        await task

    assert audio_before_answer
    assert first_chunk.result() == f"{WAITING_PHRASE}\n\n".encode()
    assert run.received_tts[0] == f"{WAITING_PHRASE}\n\n"
    assert "".join([chunk.decode() async for chunk in audio]) == WAITING_ANSWER


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_is_picked_at_random(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the waiting phrase is one of the phrases of the pipeline."""
    phrases = (WAITING_PHRASE, "Let me check.")

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.random.choice",
        return_value=phrases[1],
    ) as mock_choice:
        run = await _async_run_waiting_phrase_pipeline(
            hass,
            mock_chat_session,
            mock_tts_entity,
            _mock_agent_converse(hass, _slow_agent(hass, freezer)),
            waiting_phrases=phrases,
        )

    mock_choice.assert_called_once_with(phrases)
    assert await _async_read_tts_stream(hass, run.events) == (
        f"{phrases[1]}\n\n{WAITING_ANSWER}"
    )


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_before_reply_without_chat_log(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the speech of a slow agent without a chat log follows the phrase."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _slow_agent(hass, freezer)),
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )
    assert _speech_of_intent_end(run.events) == WAITING_ANSWER
    with conversation.async_get_chat_log(hass, mock_chat_session) as chat_log:
        assert [(c.role, c.content) for c in chat_log.content[1:]] == [
            ("user", WAITING_INPUT),
            ("assistant", WAITING_ANSWER),
        ]


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_before_content_added_at_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test an answer added to the chat log at once is spoken once."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_pass_waiting_phrase_delay(hass, freezer)
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=agent_id, content=WAITING_ANSWER)
        )
        return WAITING_ANSWER

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )


@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase_for_fast_agent(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test an agent that answers within the delay does not get a phrase."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _stream_answer(chat_log, agent_id, ["It is ", "25 degrees."])
        return WAITING_ANSWER

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )

    assert await _async_read_tts_stream(hass, run.events) == WAITING_ANSWER
    assert run.received_tts == [WAITING_ANSWER]
    assert not _started_streaming(run.events)


def _mock_test_tool() -> AsyncMock:
    """Return a tool the agent can call."""
    mock_tool = AsyncMock()
    mock_tool.name = "test_tool"
    mock_tool.description = "Test function"
    mock_tool.parameters = probatio.Schema({})
    mock_tool.async_call.return_value = llm.ToolResult(data={"result": "Test response"})
    return mock_tool


async def _async_provide_test_tool(
    chat_log: conversation.ChatLog, agent_id: str
) -> None:
    """Give the chat log the LLM API that offers the test tool."""
    await chat_log.async_provide_llm_data(
        llm.LLMContext(
            platform="test",
            context=Context(),
            language="en",
            assistant="conversation",
            device_id=None,
            agent_id=agent_id,
        ),
        user_llm_hass_api="assist",
        user_llm_prompt=None,
    )


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_after_tool_call(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test a tool call without text does not keep a slow agent from the phrase."""
    mock_tool = _mock_test_tool()

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_provide_test_tool(chat_log, agent_id)

        async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            yield {
                "role": "assistant",
                "tool_calls": [
                    llm.ToolInput(tool_name="test_tool", tool_args={}, id="tool_id")
                ],
            }
            await _async_pass_waiting_phrase_delay(hass, freezer)
            yield {"role": "assistant"}
            yield {"content": WAITING_ANSWER}

        async for _content in chat_log.async_add_delta_content_stream(
            agent_id, deltas()
        ):
            pass
        return WAITING_ANSWER

    with patch(
        "homeassistant.components.llm.async_get_tools",
        new_callable=AsyncMock,
        return_value=LLMTools(tools=[mock_tool]),
    ):
        run = await _async_run_waiting_phrase_pipeline(
            hass,
            mock_chat_session,
            mock_tts_entity,
            _mock_agent_converse(hass, behavior),
        )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )
    mock_tool.async_call.assert_awaited_once()
    progress = _event_data(run.events, PipelineEventType.INTENT_PROGRESS)
    assert progress.count({"tts_start_streaming": True}) == 1


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_after_whitespace_and_tool_call(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test whitespace before a tool call does not keep a slow agent from the phrase."""
    mock_tool = _mock_test_tool()

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_provide_test_tool(chat_log, agent_id)

        async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            yield {"role": "assistant"}
            yield {"content": "\n\n"}
            yield {
                "tool_calls": [
                    llm.ToolInput(tool_name="test_tool", tool_args={}, id="tool_id")
                ]
            }
            await _async_pass_waiting_phrase_delay(hass, freezer)
            yield {"role": "assistant"}
            yield {"content": WAITING_ANSWER}

        async for _content in chat_log.async_add_delta_content_stream(
            agent_id, deltas()
        ):
            pass
        return WAITING_ANSWER

    with patch(
        "homeassistant.components.llm.async_get_tools",
        new_callable=AsyncMock,
        return_value=LLMTools(tools=[mock_tool]),
    ):
        run = await _async_run_waiting_phrase_pipeline(
            hass,
            mock_chat_session,
            mock_tts_entity,
            _mock_agent_converse(hass, behavior),
        )

    mock_tool.async_call.assert_awaited_once()
    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n\n\n{WAITING_ANSWER}"
    )
    progress = _event_data(run.events, PipelineEventType.INTENT_PROGRESS)
    assert progress.count({"tts_start_streaming": True}) == 1


@pytest.mark.parametrize(
    ("deltas_before_tool_result", "chunks", "streamed"),
    [
        pytest.param(
            [{"role": "assistant"}, {"content": "\n\n"}, {"tool_calls": [TOOL_CALL]}],
            [WAITING_ANSWER],
            False,
            id="whitespace_short_answer",
        ),
        pytest.param(
            [{"role": "assistant"}, {"content": "\n\n"}, {"tool_calls": [TOOL_CALL]}],
            [],
            False,
            id="whitespace_answer_in_result",
        ),
        pytest.param(
            [{"role": "assistant"}, {"content": "\n\n"}, {"tool_calls": [TOOL_CALL]}],
            [" ".join([WAITING_ANSWER] * 4)],
            True,
            id="whitespace_long_answer",
        ),
        pytest.param(
            [{"role": "assistant", "content": "\n\n", "tool_calls": [TOOL_CALL]}],
            [WAITING_ANSWER],
            False,
            id="whitespace_and_tool_call_in_one_delta",
        ),
        pytest.param(
            [{"role": "assistant"}, {"content": "Sure"}, {"tool_calls": [TOOL_CALL]}],
            [WAITING_ANSWER],
            True,
            id="text_before_tool_call",
        ),
        pytest.param(
            [{"role": "assistant", "content": "Sure", "tool_calls": [TOOL_CALL]}],
            [WAITING_ANSWER],
            False,
            id="text_and_tool_call_in_one_delta",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_whitespace_before_tool_call_without_waiting_phrase(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    deltas_before_tool_result: list[conversation.AssistantContentDeltaDict],
    chunks: list[str],
    streamed: bool,
) -> None:
    """Test only text, not whitespace, before a tool call starts the stream."""
    answer = "".join(chunks) or WAITING_ANSWER
    mock_tool = _mock_test_tool()

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_provide_test_tool(chat_log, agent_id)

        async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            for delta in deltas_before_tool_result:
                yield delta
            yield {"role": "assistant"}
            for chunk in chunks:
                yield {"content": chunk}

        async for _content in chat_log.async_add_delta_content_stream(
            agent_id, deltas()
        ):
            pass
        return answer

    with patch(
        "homeassistant.components.llm.async_get_tools",
        new_callable=AsyncMock,
        return_value=LLMTools(tools=[mock_tool]),
    ):
        run = await _async_run_waiting_phrase_pipeline(
            hass,
            mock_chat_session,
            mock_tts_entity,
            _mock_agent_converse(hass, behavior),
            waiting_phrases=(),
        )

    mock_tool.async_call.assert_awaited_once()
    assert _started_streaming(run.events) is streamed
    assert (await _async_read_tts_stream(hass, run.events)).strip().endswith(answer)


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_after_local_intents_did_not_match(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test a slow agent gets a phrase when preferred local intents do not match."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _slow_agent(hass, freezer)),
        prefer_local_intents=True,
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )


@pytest.mark.parametrize(
    ("chunks", "streaming_events"),
    [
        pytest.param(("It is ", "25 degrees."), 0, id="short_text_not_yet_spoken"),
        pytest.param(
            (
                "It is currently 25 degrees outside, with a light breeze from the west",
                ". ",
            ),
            1,
            id="text_over_streaming_threshold",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase_after_text_started(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    chunks: tuple[str, str],
    streaming_events: int,
) -> None:
    """Test an agent that streamed text before the delay does not get a phrase."""
    answer = "".join(chunks)

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            yield {"role": "assistant"}
            yield {"content": chunks[0]}
            await _async_pass_waiting_phrase_delay(hass, freezer)
            yield {"content": chunks[1]}

        async for _content in chat_log.async_add_delta_content_stream(
            agent_id, deltas()
        ):
            pass
        return answer

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )

    assert await _async_read_tts_stream(hass, run.events) == answer
    assert WAITING_PHRASE not in "".join(run.received_tts)
    progress = _event_data(run.events, PipelineEventType.INTENT_PROGRESS)
    assert progress.count({"tts_start_streaming": True}) == streaming_events


@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase_after_text_and_tool_call(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test no phrase is spoken when text and a tool call started the stream."""
    mock_tool = _mock_test_tool()

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_provide_test_tool(chat_log, agent_id)

        async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            yield {"role": "assistant"}
            yield {"content": "It is "}
            yield {
                "tool_calls": [
                    llm.ToolInput(tool_name="test_tool", tool_args={}, id="tool_id")
                ]
            }
            await _async_pass_waiting_phrase_delay(hass, freezer)
            yield {"role": "assistant"}
            yield {"content": "25 degrees."}

        async for _content in chat_log.async_add_delta_content_stream(
            agent_id, deltas()
        ):
            pass
        return WAITING_ANSWER

    with patch(
        "homeassistant.components.llm.async_get_tools",
        new_callable=AsyncMock,
        return_value=LLMTools(tools=[mock_tool]),
    ):
        run = await _async_run_waiting_phrase_pipeline(
            hass,
            mock_chat_session,
            mock_tts_entity,
            _mock_agent_converse(hass, behavior),
        )

    mock_tool.async_call.assert_awaited_once()
    assert await _async_read_tts_stream(hass, run.events) == WAITING_ANSWER
    assert WAITING_PHRASE not in "".join(run.received_tts)
    progress = _event_data(run.events, PipelineEventType.INTENT_PROGRESS)
    assert progress.count({"tts_start_streaming": True}) == 1


@pytest.mark.parametrize(
    (
        "conversation_engine",
        "continue_conversation_agent",
        "supports_streaming_input",
        "end_stage",
    ),
    [
        pytest.param(
            "test-agent",
            None,
            False,
            assist_pipeline.PipelineStage.TTS,
            id="tts_without_streaming_input",
        ),
        pytest.param(
            conversation.HOME_ASSISTANT_AGENT,
            None,
            True,
            assist_pipeline.PipelineStage.TTS,
            id="home_assistant_agent",
        ),
        pytest.param(
            "test-agent",
            None,
            True,
            assist_pipeline.PipelineStage.INTENT,
            id="no_tts_stage",
        ),
        pytest.param(
            "test-agent",
            conversation.HOME_ASSISTANT_AGENT,
            True,
            assist_pipeline.PipelineStage.TTS,
            id="home_assistant_agent_as_follow_up",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    conversation_engine: str,
    continue_conversation_agent: str | None,
    supports_streaming_input: bool,
    end_stage: assist_pipeline.PipelineStage,
) -> None:
    """Test a slow agent gets no phrase when the response is not streamed."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _slow_agent(hass, freezer)),
        conversation_engine=conversation_engine,
        continue_conversation_agent=continue_conversation_agent,
        supports_streaming_input=supports_streaming_input,
        end_stage=end_stage,
    )

    assert _speech_of_intent_end(run.events) == WAITING_ANSWER
    assert not _started_streaming(run.events)
    assert WAITING_PHRASE not in "".join(run.received_tts)


async def _async_setup_local_intent(hass: HomeAssistant) -> None:
    """Set up an intent that the default agent matches."""

    class OrderBeerIntentHandler(intent.IntentHandler):
        intent_type = "OrderBeer"

        @override
        async def async_handle(
            self, intent_obj: intent.Intent
        ) -> intent.IntentResponse:
            response = intent_obj.create_response()
            response.async_set_speech("Order confirmed")
            return response

    intent.async_register(hass, OrderBeerIntentHandler())


async def _async_setup_sentence_trigger(hass: HomeAssistant) -> None:
    """Set up an automation with a sentence trigger."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {
                    "platform": "conversation",
                    "command": ["test trigger sentence"],
                },
                "action": {"set_conversation_response": "test trigger response"},
            }
        },
    )


@pytest.mark.parametrize(
    ("setup", "prefer_local_intents", "intent_input", "speech"),
    [
        pytest.param(
            _async_setup_local_intent,
            True,
            "I'd like to order a stout please",
            "Order confirmed",
            id="local_intent",
        ),
        pytest.param(
            _async_setup_sentence_trigger,
            False,
            "test trigger sentence",
            "test trigger response",
            id="sentence_trigger",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase_for_local_answer(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    setup: Callable[[HomeAssistant], Awaitable[None]],
    prefer_local_intents: bool,
    intent_input: str,
    speech: str,
) -> None:
    """Test an answer from a local intent or a sentence trigger gets no phrase."""
    await setup(hass)
    mock_converse = AsyncMock()

    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        mock_converse,
        prefer_local_intents=prefer_local_intents,
        intent_input=intent_input,
    )

    mock_converse.assert_not_called()
    assert _speech_of_intent_end(run.events) == speech
    assert not _started_streaming(run.events)
    assert WAITING_PHRASE not in "".join(run.received_tts)


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_agent_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the text of a stream with a waiting phrase ends when the agent fails."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_pass_waiting_phrase_delay(hass, freezer)
        raise RuntimeError("The agent failed")

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )
    async with asyncio.timeout(1):
        await run.tts_text_ended.wait()

    assert run.received_tts == [f"{WAITING_PHRASE}\n\n"]
    assert _event_data(run.events, PipelineEventType.ERROR) == [
        {
            "code": "intent-failed",
            "message": "Unexpected error during intent recognition",
        }
    ]
    assert run.events[-1].type is PipelineEventType.RUN_END


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_cancelled_when_agent_fails_early(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test no phrase is spoken after the agent failed within the delay."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        raise RuntimeError("The agent failed")

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )
    await _async_pass_waiting_phrase_delay(hass, freezer)

    assert not _started_streaming(run.events)
    assert run.received_tts == []


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_before_empty_reply(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test text-to-speech runs for an empty answer after a waiting phrase."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _slow_agent(hass, freezer, speech="")),
    )

    assert await _async_read_tts_stream(hass, run.events) == f"{WAITING_PHRASE}\n\n"
    assert run.received_tts == [f"{WAITING_PHRASE}\n\n"]
    assert len(_event_data(run.events, PipelineEventType.TTS_START)) == 1
    assert len(_event_data(run.events, PipelineEventType.TTS_END)) == 1


@pytest.mark.parametrize(
    ("chunks_after_failure", "answer", "streamed"),
    [
        pytest.param([], WAITING_ANSWER, False, id="answer_in_result"),
        pytest.param(
            ["x" * STREAM_RESPONSE_CHARS, "y"],
            "x" * STREAM_RESPONSE_CHARS + "y",
            True,
            id="long_streamed_answer",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_failing_to_start_leaves_run_without_phrase(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    chunks_after_failure: list[str],
    answer: str,
    streamed: bool,
) -> None:
    """Test the answer is spoken as usual when the phrase cannot start the stream."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        with patch(
            "homeassistant.components.tts.get_engine_instance", return_value=None
        ):
            await _async_pass_waiting_phrase_delay(hass, freezer)
        if chunks_after_failure:
            await _stream_answer(chat_log, agent_id, chunks_after_failure)
        return answer

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )

    assert "Could not speak waiting phrase" in caplog.text
    assert _started_streaming(run.events) is streamed
    assert await _async_read_tts_stream(hass, run.events) == answer
    assert len(_event_data(run.events, PipelineEventType.TTS_END)) == 1


@pytest.mark.parametrize(
    ("chunks", "speech", "spoken"),
    [
        pytest.param(
            ["It", " is"],
            WAITING_ERROR,
            f"It is {WAITING_ERROR}",
            id="error_after_partial_answer",
        ),
        pytest.param(
            [f"Error: {WAITING_ERROR}"],
            WAITING_ERROR,
            f"Error: {WAITING_ERROR}",
            id="error_streamed_by_agent",
        ),
        pytest.param(
            ["It is ", "25 degrees."],
            WAITING_ANSWER,
            WAITING_ANSWER,
            id="reply_streamed_with_error_type",
        ),
        pytest.param(
            [f"{WAITING_ERROR} Let me ", "try again"],
            WAITING_ERROR,
            f"{WAITING_ERROR} Let me try again {WAITING_ERROR}",
            id="error_text_earlier_in_answer",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_before_error_of_agent_that_streamed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    chunks: list[str],
    speech: str,
    spoken: str,
) -> None:
    """Test the error of a failed agent is spoken once after its streamed text."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _async_pass_waiting_phrase_delay(hass, freezer)
        await _stream_answer(chat_log, agent_id, chunks)
        return speech

    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, behavior, error=True),
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{spoken}"
    )


@pytest.mark.usefixtures("init_components")
async def test_error_after_partial_answer_without_waiting_phrase(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the error of a failed agent is spoken without a waiting phrase."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        await _stream_answer(chat_log, agent_id, ["It", " is"])
        return WAITING_ERROR

    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, behavior, error=True),
        waiting_phrases=(),
    )

    assert not _started_streaming(run.events)
    assert await _async_read_tts_stream(hass, run.events) == WAITING_ERROR


@pytest.mark.parametrize(
    "chunks_after_delay",
    [
        pytest.param([WAITING_ANSWER], id="answer_streamed"),
        pytest.param([], id="answer_in_result"),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_after_whitespace_only_text(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    chunks_after_delay: list[str],
) -> None:
    """Test whitespace before a pause does not count as the start of the answer."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        async def deltas() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            yield {"role": "assistant"}
            yield {"content": "\n\n"}
            await _async_pass_waiting_phrase_delay(hass, freezer)
            for chunk in chunks_after_delay:
                yield {"content": chunk}

        async for _content in chat_log.async_add_delta_content_stream(
            agent_id, deltas()
        ):
            pass
        return WAITING_ANSWER

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, _mock_agent_converse(hass, behavior)
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n\n\n{WAITING_ANSWER}"
    )


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_agent_returns_before_engine_reads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the agent returning before the engine reads the phrase."""

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        freezer.tick(WAITING_PHRASE_DELAY)
        async_fire_time_changed(hass)
        return WAITING_ANSWER

    pipeline_input, run = await _async_prepare_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity
    )
    stream_tts_audio = mock_tts_entity.async_stream_tts_audio

    async def async_stream_tts_audio_late(
        request: tts.TTSAudioRequest,
    ) -> tts.TTSAudioResponse:
        """Mock an engine that needs time before it reads the text."""
        await asyncio.sleep(0)
        return await stream_tts_audio(request)

    mock_tts_entity.async_stream_tts_audio = async_stream_tts_audio_late
    with _patch_converse(_mock_agent_converse(hass, behavior)):
        await pipeline_input.execute()

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_for_follow_up_agent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test the agent that asked for a follow-up gets a phrase when it is slow."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _slow_agent(hass, freezer)),
        conversation_engine=conversation.HOME_ASSISTANT_AGENT,
        continue_conversation_agent="test-agent",
    )

    assert await _async_read_tts_stream(hass, run.events) == (
        f"{WAITING_PHRASE}\n\n{WAITING_ANSWER}"
    )


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_timer_cancelled_after_reply(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test no phrase is spoken after an agent answered within the delay."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _fast_agent),
    )
    assert await _async_read_tts_stream(hass, run.events) == WAITING_ANSWER

    await _async_pass_waiting_phrase_delay(hass, freezer)

    assert run.received_tts == [WAITING_ANSWER]
    assert not _started_streaming(run.events)


async def _async_cancel_run_of_waiting_agent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    elapsed: float,
) -> WaitingPhraseRun:
    """Cancel a run whose agent waits, after the time elapsed."""
    agent_waiting = asyncio.Event()

    async def behavior(chat_log: conversation.ChatLog, agent_id: str) -> str:
        agent_waiting.set()
        await asyncio.Event().wait()
        return WAITING_ANSWER

    pipeline_input, run = await _async_prepare_waiting_phrase_pipeline(
        hass, session, mock_tts_entity
    )
    with _patch_converse(_mock_agent_converse(hass, behavior)):
        task = hass.async_create_background_task(
            pipeline_input.execute(), "waiting phrase run"
        )
        async with asyncio.timeout(1):
            await agent_waiting.wait()
        await _async_pass_waiting_phrase_delay(hass, freezer, elapsed)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    return run


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_cancelled_run_ends_text(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test cancelling a run ends the text after the phrase."""
    run = await _async_cancel_run_of_waiting_agent(
        hass, freezer, mock_chat_session, mock_tts_entity, WAITING_PHRASE_DELAY
    )
    async with asyncio.timeout(1):
        await run.tts_text_ended.wait()
    await _async_pass_waiting_phrase_delay(hass, freezer)

    assert run.received_tts == [f"{WAITING_PHRASE}\n\n"]


@pytest.mark.usefixtures("init_components")
async def test_waiting_phrase_cancelled_run_speaks_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
) -> None:
    """Test cancelling a run within the delay stops the timer."""
    run = await _async_cancel_run_of_waiting_agent(
        hass, freezer, mock_chat_session, mock_tts_entity, 0
    )
    await _async_pass_waiting_phrase_delay(hass, freezer)

    assert run.received_tts == []
    assert not _started_streaming(run.events)


@pytest.mark.parametrize("blank_input", ["", " \n"])
@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase_for_blank_text_input(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    blank_input: str,
) -> None:
    """Test a run with blank text stops before the agent and speaks no phrase."""
    converse = AsyncMock(
        side_effect=_mock_agent_converse(hass, _slow_agent(hass, freezer))
    )

    run = await _async_run_waiting_phrase_pipeline(
        hass, mock_chat_session, mock_tts_entity, converse, intent_input=blank_input
    )
    await _async_pass_waiting_phrase_delay(hass, freezer)

    converse.assert_not_called()
    assert [event.type for event in run.events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert run.received_tts == []
    assert not _started_streaming(run.events)


@pytest.mark.parametrize("blank_transcript", ["", " \n"])
@pytest.mark.usefixtures("init_components")
async def test_no_waiting_phrase_for_blank_transcript(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    mock_stt_provider_entity: MockSTTProviderEntity,
    blank_transcript: str,
) -> None:
    """Test a blank transcript stops before the agent and speaks no phrase."""
    mock_stt_provider_entity.text = blank_transcript
    converse = AsyncMock(
        side_effect=_mock_agent_converse(hass, _slow_agent(hass, freezer))
    )

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_prepare_agent"
    ):
        run = await _async_run_waiting_phrase_pipeline(
            hass, mock_chat_session, mock_tts_entity, converse, from_speech=True
        )
    await _async_pass_waiting_phrase_delay(hass, freezer)

    converse.assert_not_called()
    assert PipelineEventType.INTENT_START not in [event.type for event in run.events]
    assert _event_data(run.events, PipelineEventType.ERROR) == [
        {"code": "stt-no-text-recognized", "message": "No text recognized"}
    ]
    assert run.received_tts == []
    assert not _started_streaming(run.events)


@pytest.mark.parametrize(
    (
        "waiting_phrases",
        "conversation_engine",
        "supports_streaming_input",
        "stream_response",
    ),
    [
        pytest.param((WAITING_PHRASE,), "test-agent", True, True, id="phrases"),
        pytest.param((), "test-agent", True, False, id="no_phrases"),
        pytest.param(
            (WAITING_PHRASE,),
            conversation.HOME_ASSISTANT_AGENT,
            True,
            False,
            id="home_assistant_agent",
        ),
        pytest.param(
            (WAITING_PHRASE,),
            "test-agent",
            False,
            False,
            id="tts_without_streaming_input",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_waiting_phrases_stream_response(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    waiting_phrases: tuple[str, ...],
    conversation_engine: str,
    supports_streaming_input: bool,
    stream_response: bool,
) -> None:
    """Test the run says the response is streamed when it may start with a phrase."""
    run = await _async_run_waiting_phrase_pipeline(
        hass,
        mock_chat_session,
        mock_tts_entity,
        _mock_agent_converse(hass, _fast_agent),
        waiting_phrases=waiting_phrases,
        conversation_engine=conversation_engine,
        supports_streaming_input=supports_streaming_input,
    )

    (run_start,) = _event_data(run.events, PipelineEventType.RUN_START)
    assert run_start["tts_output"]["stream_response"] is stream_response


@pytest.mark.parametrize(("use_satellite_entity"), [True, False])
async def test_acknowledge(
    hass: HomeAssistant,
    init_components,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    use_satellite_entity: bool,
) -> None:
    """Test that acknowledge sound is played when targets are in the same area."""
    area_1 = area_registry.async_get_or_create("area_1")

    light_1 = entity_registry.async_get_or_create(
        "light", "demo", "1234", original_name="light 1"
    )
    hass.states.async_set(
        light_1.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: "light 1"}
    )
    light_1 = entity_registry.async_update_entity(light_1.entity_id, area_id=area_1.id)

    light_2 = entity_registry.async_get_or_create(
        "light", "demo", "5678", original_name="light 2"
    )
    hass.states.async_set(
        light_2.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: "light 2"}
    )
    light_2 = entity_registry.async_update_entity(light_2.entity_id, area_id=area_1.id)

    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    satellite = entity_registry.async_get_or_create("assist_satellite", "test", "1234")
    entity_registry.async_update_entity(satellite.entity_id, area_id=area_1.id)

    satellite_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "id-1234")},
    )
    device_registry.async_update_device(satellite_device.id, area_id=area_1.id)

    events: list[assist_pipeline.PipelineEvent] = []
    turn_on = async_mock_service(hass, "light", "turn_on")

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    async def _run(text: str) -> None:
        pipeline_input = PipelineInput(
            intent_input=text,
            session=mock_chat_session,
            satellite_id=satellite.entity_id if use_satellite_entity else None,
            device_id=satellite_device.id if not use_satellite_entity else None,
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.INTENT,
                end_stage=assist_pipeline.PipelineStage.TTS,
                event_callback=events.append,
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline._DefaultPipelineProcessor.text_to_speech"
    ) as text_to_speech:

        def _reset() -> None:
            events.clear()
            text_to_speech.reset_mock()
            turn_on.clear()

        # 1. All targets in same area
        await _run("turn on the lights")

        # Acknowledgment sound should be played (same area)
        text_to_speech.assert_called_once()
        assert (
            text_to_speech.call_args.kwargs["override_media_path"] == ACKNOWLEDGE_PATH
        )
        assert len(turn_on) == 2

        # 2. One light in a different area
        area_2 = area_registry.async_get_or_create("area_2")
        light_2 = entity_registry.async_update_entity(
            light_2.entity_id, area_id=area_2.id
        )

        _reset()
        await _run("turn on light 2")

        # Acknowledgment sound should be not played (different area)
        text_to_speech.assert_called_once()
        assert text_to_speech.call_args.kwargs.get("override_media_path") is None
        assert len(turn_on) == 1

        # Restore
        light_2 = entity_registry.async_update_entity(
            light_2.entity_id, area_id=area_1.id
        )

        # 3. Remove satellite device area
        entity_registry.async_update_entity(satellite.entity_id, area_id=None)
        device_registry.async_update_device(satellite_device.id, area_id=None)

        _reset()
        await _run("turn on light 1")

        # Acknowledgment sound should be not played (no satellite area)
        text_to_speech.assert_called_once()
        assert text_to_speech.call_args.kwargs.get("override_media_path") is None
        assert len(turn_on) == 1

        # Restore
        entity_registry.async_update_entity(satellite.entity_id, area_id=area_1.id)
        device_registry.async_update_device(satellite_device.id, area_id=area_1.id)

        # 4. Check device area instead of entity area
        light_device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections=set(),
            identifiers={("demo", "id-5678")},
        )
        device_registry.async_update_device(light_device.id, area_id=area_1.id)
        light_2 = entity_registry.async_update_entity(
            light_2.entity_id, area_id=None, device_id=light_device.id
        )

        _reset()
        await _run("turn on the lights")

        # Acknowledgment sound should be played (same area)
        text_to_speech.assert_called_once()
        assert (
            text_to_speech.call_args.kwargs["override_media_path"] == ACKNOWLEDGE_PATH
        )
        assert len(turn_on) == 2

        # 5. Move device to different area
        device_registry.async_update_device(light_device.id, area_id=area_2.id)

        _reset()
        await _run("turn on Mock Title light 2")

        # Acknowledgment sound should be not played (different device area)
        text_to_speech.assert_called_once()
        assert text_to_speech.call_args.kwargs.get("override_media_path") is None
        assert len(turn_on) == 1

        # 6. No device or area
        light_2 = entity_registry.async_update_entity(
            light_2.entity_id, area_id=None, device_id=None
        )

        _reset()
        await _run("turn on light 2")

        # Acknowledgment sound should be not played (no area)
        text_to_speech.assert_called_once()
        assert text_to_speech.call_args.kwargs.get("override_media_path") is None
        assert len(turn_on) == 1

        # 7. Not in entity registry
        hass.states.async_set(
            "light.light_3", "off", {EntityStateAttribute.FRIENDLY_NAME: "light 3"}
        )

        _reset()
        await _run("turn on light 3")

        # Acknowledgment sound should be not played (not in entity registry)
        text_to_speech.assert_called_once()
        assert text_to_speech.call_args.kwargs.get("override_media_path") is None
        assert len(turn_on) == 1

    # Check TTS event
    events.clear()
    await _run("turn on light 1")

    has_acknowledge_override: bool | None = None
    for event in events:
        if event.type == PipelineEventType.TTS_START:
            assert event.data
            has_acknowledge_override = event.data["acknowledge_override"]
            break

    assert has_acknowledge_override


@pytest.mark.parametrize(("use_satellite_entity"), [True, False])
async def test_acknowledge_child_device_inherits_area(
    hass: HomeAssistant,
    init_components,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    use_satellite_entity: bool,
) -> None:
    """Test acknowledge works when satellite and target inherit area from a parent."""
    area_1 = area_registry.async_get_or_create("area_1")

    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    # Parent device carries the area; its children have no area of their own and
    # inherit the parent's.
    parent_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "parent")},
    )
    device_registry.async_update_device(parent_device.id, area_id=area_1.id)

    satellite_device = device_registry.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={("demo", "satellite-child")},
        parent_device_id=parent_device.id,
    )
    satellite = entity_registry.async_get_or_create(
        "assist_satellite", "test", "1234", device_id=satellite_device.id
    )

    light_device = device_registry.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={("demo", "light-child")},
        parent_device_id=parent_device.id,
    )
    light_1 = entity_registry.async_get_or_create(
        "light", "demo", "1234", original_name="light 1", device_id=light_device.id
    )
    hass.states.async_set(
        light_1.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: "light 1"}
    )

    turn_on = async_mock_service(hass, "light", "turn_on")

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    events: list[assist_pipeline.PipelineEvent] = []

    async def _run(text: str) -> None:
        pipeline_input = PipelineInput(
            intent_input=text,
            session=mock_chat_session,
            satellite_id=satellite.entity_id if use_satellite_entity else None,
            device_id=satellite_device.id if not use_satellite_entity else None,
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.INTENT,
                end_stage=assist_pipeline.PipelineStage.TTS,
                event_callback=events.append,
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline._DefaultPipelineProcessor.text_to_speech"
    ) as text_to_speech:
        await _run("turn on light 1")

        # Acknowledgment sound is played: the satellite and the light both inherit
        # area_1 from their parent device, so all targets are in the satellite area.
        text_to_speech.assert_called_once()
        assert (
            text_to_speech.call_args.kwargs["override_media_path"] == ACKNOWLEDGE_PATH
        )
        assert len(turn_on) == 1


async def test_acknowledge_other_agents(
    hass: HomeAssistant,
    init_components,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test acknowledge sound only plays for locally processed intents."""
    area_1 = area_registry.async_get_or_create("area_1")

    light_1 = entity_registry.async_get_or_create(
        "light", "demo", "1234", original_name="light 1"
    )
    hass.states.async_set(
        light_1.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: "light 1"}
    )
    light_1 = entity_registry.async_update_entity(light_1.entity_id, area_id=area_1.id)

    light_2 = entity_registry.async_get_or_create(
        "light", "demo", "5678", original_name="light 2"
    )
    hass.states.async_set(
        light_2.entity_id, "off", {EntityStateAttribute.FRIENDLY_NAME: "light 2"}
    )
    light_2 = entity_registry.async_update_entity(light_2.entity_id, area_id=area_1.id)

    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    satellite = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections=set(),
        identifiers={("demo", "id-1234")},
    )
    device_registry.async_update_device(satellite.id, area_id=area_1.id)

    events: list[assist_pipeline.PipelineEvent] = []
    async_mock_service(hass, "light", "turn_on")

    pipeline_store = pipeline_data.pipeline_store
    pipeline = await pipeline_store.async_create_item(
        {
            "name": "Test 1",
            "language": "en-US",
            "conversation_engine": "test agent",
            "conversation_language": "en-US",
            "tts_engine": "test tts",
            "tts_language": "en-US",
            "tts_voice": "test voice",
            "stt_engine": "test stt",
            "stt_language": "en-US",
            "wake_word_entity": None,
            "wake_word_id": None,
            "prefer_local_intents": True,
        }
    )

    with (
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
            return_value=conversation.AgentInfo(
                id="test-agent",
                name="Test Agent",
                supports_streaming=False,
            ),
        ),
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline._DefaultPipelineProcessor.prepare_text_to_speech"
        ),
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline._DefaultPipelineProcessor.text_to_speech"
        ) as text_to_speech,
        patch(
            "homeassistant.components.conversation.async_converse", return_value=None
        ) as async_converse,
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline._DefaultPipelineProcessor._get_all_targets_in_satellite_area"
        ) as get_all_targets_in_satellite_area,
    ):
        pipeline_input = PipelineInput(
            intent_input="turn on the lights",
            session=mock_chat_session,
            device_id=satellite.id,
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.INTENT,
                end_stage=assist_pipeline.PipelineStage.TTS,
                event_callback=events.append,
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

        # Processed locally
        async_converse.assert_not_called()

        # Not processed locally
        text_to_speech.reset_mock()
        get_all_targets_in_satellite_area.reset_mock()

        pipeline_input = PipelineInput(
            intent_input="not processed locally",
            session=mock_chat_session,
            device_id=satellite.id,
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.INTENT,
                end_stage=assist_pipeline.PipelineStage.TTS,
                event_callback=events.append,
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

        # The acknowledgment should not have even been checked for because the
        # default agent didn't handle the intent.
        text_to_speech.assert_not_called()
        async_converse.assert_called_once()
        get_all_targets_in_satellite_area.assert_not_called()


async def test_stt_vad_enabled_based_on_audio_processing(
    hass: HomeAssistant,
    mock_stt_provider: MockSTTProvider,
    mock_wake_word_provider_entity: MockWakeWordEntity,
    init_components,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
) -> None:
    """Test VAD enabled only when requires_external_vad is True."""

    async def audio_data():
        yield make_10ms_chunk(b"silence!")
        yield make_10ms_chunk(b"speech!")
        yield b""

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    # Test with requires_external_vad=True (default)
    # VAD should be used
    with (
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.VoiceCommandSegmenter"
        ) as mock_vad,
        patch(
            "homeassistant.components.stt.async_get_speech_to_text_engine",
            return_value=mock_stt_provider,
        ),
    ):
        # Set the audio_processing on the mock provider
        mock_stt_provider._audio_processing = stt.SpeechAudioProcessing(
            requires_external_vad=True,
            prefers_auto_gain_enabled=True,
            prefers_noise_reduction_enabled=True,
        )

        mock_vad_instance = Mock()
        mock_vad.return_value = mock_vad_instance
        mock_vad_instance.process.return_value = False  # No voice command

        pipeline_input = PipelineInput(
            session=mock_chat_session,
            device_id=None,
            stt_metadata=stt.SpeechMetadata(
                language="en-US",
                format=stt.AudioFormats.WAV,
                codec=stt.AudioCodecs.PCM,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            ),
            stt_stream=audio_data(),
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.STT,
                end_stage=assist_pipeline.PipelineStage.STT,
                event_callback=lambda _: None,
                audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=True),
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

        # VAD should be created when requires_external_vad is True
        mock_vad.assert_called_once()
        assert mock_vad_instance.process.called

    # Test with requires_external_vad=False
    # VAD should NOT be used
    with (
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.VoiceCommandSegmenter"
        ) as mock_vad,
        patch(
            "homeassistant.components.stt.async_get_speech_to_text_engine",
            return_value=mock_stt_provider,
        ),
    ):
        # Set the audio_processing on the mock provider
        mock_stt_provider._audio_processing = stt.SpeechAudioProcessing(
            requires_external_vad=False,
            prefers_auto_gain_enabled=True,
            prefers_noise_reduction_enabled=True,
        )

        mock_vad_instance = Mock()
        mock_vad.return_value = mock_vad_instance

        pipeline_input = PipelineInput(
            session=mock_chat_session,
            device_id=None,
            stt_metadata=stt.SpeechMetadata(
                language="en-US",
                format=stt.AudioFormats.WAV,
                codec=stt.AudioCodecs.PCM,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            ),
            stt_stream=audio_data(),
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.STT,
                end_stage=assist_pipeline.PipelineStage.STT,
                event_callback=lambda _: None,
                audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=True),
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

        # VAD should NOT be created when requires_external_vad is False
        mock_vad.assert_not_called()


@pytest.mark.parametrize(
    (
        "is_vad_enabled",
        "chunks_to_read",
        "speech_result",
        "expected_events",
        "expected_vad_end_data",
    ),
    [
        pytest.param(
            True,
            1,
            stt.SpeechResult("test_result", stt.SpeechResultState.SUCCESS),
            [PipelineEventType.STT_VAD_END, PipelineEventType.STT_END],
            [{"timestamp": 0}],
            id="vad_enabled",
        ),
        pytest.param(
            True,
            3,
            stt.SpeechResult("test_result", stt.SpeechResultState.SUCCESS),
            [PipelineEventType.STT_VAD_END, PipelineEventType.STT_END],
            [{"timestamp": 20}],
            id="vad_enabled_multiple_chunks",
        ),
        pytest.param(
            True,
            0,
            stt.SpeechResult("test_result", stt.SpeechResultState.SUCCESS),
            [PipelineEventType.STT_VAD_END, PipelineEventType.STT_END],
            [{"timestamp": 0}],
            id="vad_enabled_no_chunks",
        ),
        pytest.param(
            False,
            3,
            stt.SpeechResult("test_result", stt.SpeechResultState.SUCCESS),
            [PipelineEventType.STT_END],
            [],
            id="vad_disabled",
        ),
        pytest.param(
            True,
            3,
            stt.SpeechResult(None, stt.SpeechResultState.ERROR),
            [PipelineEventType.STT_VAD_END, PipelineEventType.ERROR],
            [{"timestamp": 20}],
            id="provider_error",
        ),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_stt_vad_events_for_provider_endpointing(
    hass: HomeAssistant,
    mock_stt_provider: MockSTTProvider,
    pipeline_data: PipelineData,
    mock_chat_session: chat_session.ChatSession,
    is_vad_enabled: bool,
    chunks_to_read: int,
    speech_result: stt.SpeechResult,
    expected_events: list[PipelineEventType],
    expected_vad_end_data: list[dict[str, int]],
) -> None:
    """Test VAD end is sent when the provider ends the voice command."""

    async def audio_data() -> AsyncGenerator[bytes]:
        # The microphone never stops, only the provider ends the voice command
        while True:
            yield make_10ms_chunk(b"speech!!")

    async def process_chunks(
        metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        stream_iter = aiter(stream)
        for _ in range(chunks_to_read):
            await anext(stream_iter)
        return speech_result

    pipeline_store = pipeline_data.pipeline_store
    pipeline_id = pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    events: list[assist_pipeline.PipelineEvent] = []
    stt_metadata = stt.SpeechMetadata(
        language="en-US",
        format=stt.AudioFormats.WAV,
        codec=stt.AudioCodecs.PCM,
        bit_rate=stt.AudioBitRates.BITRATE_16,
        sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
        channel=stt.AudioChannels.CHANNEL_MONO,
    )

    with (
        patch(
            "homeassistant.components.stt.async_get_speech_to_text_engine",
            return_value=mock_stt_provider,
        ),
        patch.object(
            mock_stt_provider,
            "async_get_audio_processing",
            return_value=stt.SpeechAudioProcessing(
                requires_external_vad=False,
                prefers_auto_gain_enabled=False,
                prefers_noise_reduction_enabled=False,
            ),
        ) as mock_get_audio_processing,
        patch.object(mock_stt_provider, "async_process_audio_stream", process_chunks),
    ):
        pipeline_input = PipelineInput(
            session=mock_chat_session,
            device_id=None,
            stt_metadata=stt_metadata,
            stt_stream=audio_data(),
            run=PipelineRun(
                hass,
                context=Context(),
                pipeline=pipeline,
                start_stage=assist_pipeline.PipelineStage.STT,
                end_stage=assist_pipeline.PipelineStage.STT,
                event_callback=events.append,
                audio_settings=assist_pipeline.AudioSettings(
                    is_vad_enabled=is_vad_enabled
                ),
            ),
        )
        await pipeline_input.validate()
        await pipeline_input.execute()

    mock_get_audio_processing.assert_called_once_with(stt_metadata)
    assert [
        event.type
        for event in events
        if event.type
        in (
            PipelineEventType.STT_VAD_START,
            PipelineEventType.STT_VAD_END,
            PipelineEventType.STT_END,
            PipelineEventType.ERROR,
        )
    ] == expected_events
    assert [
        event.data for event in events if event.type == PipelineEventType.STT_VAD_END
    ] == expected_vad_end_data


@pytest.mark.parametrize("cancel", [False, True])
async def test_failed_intent_ends_tts_streaming(
    hass: HomeAssistant,
    init_components,
    mock_chat_session: chat_session.ChatSession,
    mock_tts_entity: MockTTSEntity,
    cancel: bool,
) -> None:
    """Test a run that stops after text-to-speech started streaming ends its text."""
    events: list[assist_pipeline.PipelineEvent] = []

    pipeline = async_get_pipeline(hass)
    await async_update_pipeline(hass, pipeline, conversation_engine="test-agent")
    pipeline_input = PipelineInput(
        intent_input="Set a timer",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=async_get_pipeline(hass),
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
        ),
    )

    tts_text_ended = asyncio.Event()

    async def async_stream_tts_audio(
        request: tts.TTSAudioRequest,
    ) -> tts.TTSAudioResponse:
        """Mock stream TTS audio."""

        async def gen_data():
            async for msg in request.message_gen:
                yield msg.encode()
            tts_text_ended.set()

        return tts.TTSAudioResponse(extension="mp3", data_gen=gen_data())

    mock_tts_entity.async_stream_tts_audio = async_stream_tts_audio
    mock_tts_entity.async_supports_streaming_input = Mock(return_value=True)

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent", name="Test Agent", supports_streaming=True
        ),
    ):
        await pipeline_input.validate()

    streamed = asyncio.Event()

    async def mock_converse(
        hass: HomeAssistant,
        text: str,
        conversation_id: str | None,
        context: Context,
        agent_id: str,
        **kwargs: Any,
    ) -> conversation.ConversationResult:
        """Stream enough text to start text-to-speech, then stop."""

        async def stream_llm_response():
            yield {"role": "assistant"}
            yield {"content": "x" * (STREAM_RESPONSE_CHARS + 1)}

        with (
            chat_session.async_get_chat_session(
                hass, conversation_id, context=None
            ) as session,
            conversation.async_get_chat_log(
                hass,
                session,
                conversation.ConversationInput(
                    text=text,
                    context=context,
                    conversation_id=conversation_id,
                    device_id=None,
                    satellite_id=None,
                    language="en",
                    agent_id=agent_id,
                ),
            ) as chat_log,
        ):
            async for _content in chat_log.async_add_delta_content_stream(
                agent_id, stream_llm_response()
            ):
                pass
            streamed.set()
            if cancel:
                await asyncio.Event().wait()
            raise RuntimeError("The agent failed")

    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        mock_converse,
    ):
        run_task = hass.async_create_task(pipeline_input.execute())
        async with asyncio.timeout(1):
            await streamed.wait()
            if cancel:
                run_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await run_task
            else:
                await run_task
            await tts_text_ended.wait()

    assert any(event.data == {"tts_start_streaming": True} for event in events)
    assert events[-1].type is assist_pipeline.PipelineEventType.RUN_END


async def test_invalid_pipeline_does_not_create_tts_stream(
    hass: HomeAssistant,
    mock_wake_word_provider_entity: MockWakeWordEntity,
    init_components,
) -> None:
    """Test that an invalid pipeline won't create a TTS ResultStream."""
    pipeline = async_get_pipeline(hass, None)
    await async_update_pipeline(hass, pipeline, stt_engine="does-not-exist")

    async def audio_data() -> AsyncGenerator[bytes]:
        yield make_10ms_chunk(b"not used")

    with patch.object(
        mock_wake_word_provider_entity,
        "async_process_audio_stream",
        side_effect=assist_pipeline.error.WakeWordTimeoutError(
            code="timeout", message="timeout"
        ),
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=lambda event: None,
            stt_metadata=stt.SpeechMetadata(
                language="",
                format=stt.AudioFormats.WAV,
                codec=stt.AudioCodecs.PCM,
                bit_rate=stt.AudioBitRates.BITRATE_16,
                sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                channel=stt.AudioChannels.CHANNEL_MONO,
            ),
            stt_stream=audio_data(),
            start_stage=assist_pipeline.PipelineStage.STT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        )

    assert len(hass.data[tts.DATA_TTS_MANAGER].token_to_stream) == 0


async def test_pipeline_error_before_tts_does_not_leak_result_stream(
    hass: HomeAssistant,
    mock_wake_word_provider_entity: MockWakeWordEntity,
    init_components,
) -> None:
    """Test that a pipeline error before TTS will not leak a ResultStream."""

    async def audio_data() -> AsyncGenerator[bytes]:
        yield make_10ms_chunk(b"not used")

    with patch.object(
        mock_wake_word_provider_entity,
        "async_process_audio_stream",
        side_effect=assist_pipeline.error.WakeWordTimeoutError(
            code="timeout", message="timeout"
        ),
    ):
        for i in range(10):
            with patch("secrets.token_urlsafe", return_value=f"mocked-token-{i}"):
                await assist_pipeline.async_pipeline_from_audio_stream(
                    hass,
                    context=Context(),
                    event_callback=lambda event: None,
                    stt_metadata=stt.SpeechMetadata(
                        language="",
                        format=stt.AudioFormats.WAV,
                        codec=stt.AudioCodecs.PCM,
                        bit_rate=stt.AudioBitRates.BITRATE_16,
                        sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                        channel=stt.AudioChannels.CHANNEL_MONO,
                    ),
                    stt_stream=audio_data(),
                    start_stage=assist_pipeline.PipelineStage.WAKE_WORD,
                    end_stage=assist_pipeline.PipelineStage.TTS,
                    wake_word_settings=assist_pipeline.WakeWordSettings(
                        audio_seconds_to_buffer=1.5
                    ),
                    audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
                )

    assert len(hass.data[tts.DATA_TTS_MANAGER].token_to_stream) == 0


def _stt_metadata() -> stt.SpeechMetadata:
    """Return the metadata of spoken audio from a satellite."""
    return stt.SpeechMetadata(
        language="",
        format=stt.AudioFormats.WAV,
        codec=stt.AudioCodecs.PCM,
        bit_rate=stt.AudioBitRates.BITRATE_16,
        sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
        channel=stt.AudioChannels.CHANNEL_MONO,
    )


def _stt_to_intent_input(
    hass: HomeAssistant,
    session: chat_session.ChatSession,
    pipeline: assist_pipeline.Pipeline,
    *,
    end_stage: assist_pipeline.PipelineStage = assist_pipeline.PipelineStage.INTENT,
    event_callback: assist_pipeline.PipelineEventCallback = lambda event: None,
) -> PipelineInput:
    """Return input for a pipeline that runs from speech-to-text to intent."""

    async def audio_data() -> AsyncGenerator[bytes]:
        yield make_10ms_chunk(b"part1")
        yield b""

    return PipelineInput(
        session=session,
        stt_metadata=_stt_metadata(),
        stt_stream=audio_data(),
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.STT,
            end_stage=end_stage,
            event_callback=event_callback,
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        ),
    )


@pytest.mark.usefixtures("init_audio_agent")
async def test_invalid_run_keeps_follow_up_agent(
    hass: HomeAssistant, mock_chat_session: chat_session.ChatSession
) -> None:
    """Test a run that fails validation leaves the follow-up to the next run."""
    conversation_data = async_get_pipeline_conversation_data(hass, mock_chat_session)
    conversation_data.continue_conversation_agent = "test-agent"
    pipeline_input = PipelineInput(
        stt_metadata=_stt_metadata(),
        stt_stream=_audio_agent_input(),
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=async_get_pipeline(hass, AUDIO_AGENT_ID),
            start_stage=assist_pipeline.PipelineStage.STT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=Mock(),
            tts_audio_output="wav",
        ),
    )

    # The agent that asked for the follow-up can't hear the user
    with (
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
            return_value=conversation.AgentInfo(
                id="test-agent", name="Test Agent", supports_streaming=False
            ),
        ),
        pytest.raises(
            PipelineRunValidationError,
            match="does not support speech-to-text",
        ),
    ):
        await pipeline_input.validate()

    assert conversation_data.continue_conversation_agent == "test-agent"


@pytest.mark.parametrize(
    ("prefer_local_intents", "continue_conversation_agent", "prepared_intents"),
    [
        pytest.param(True, None, [call(ANY, "en-US")], id="prefer_local_intents"),
        pytest.param(False, None, [], id="no_local_intents"),
        pytest.param(True, "test-agent", [], id="intent_agent_only"),
    ],
)
@pytest.mark.usefixtures("init_components")
async def test_stt_prepares_intent_agents(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
    prefer_local_intents: bool,
    continue_conversation_agent: str | None,
    prepared_intents: list[_Call],
) -> None:
    """Test speech-to-text prepares the agents that intent recognition uses."""
    pipeline_id = pipeline_data.pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass,
        pipeline,
        conversation_engine="test-agent",
        conversation_language=MATCH_ALL,
        prefer_local_intents=prefer_local_intents,
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    async_get_pipeline_conversation_data(
        hass, mock_chat_session
    ).continue_conversation_agent = continue_conversation_agent

    pipeline_input = _stt_to_intent_input(hass, mock_chat_session, pipeline)
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_get_agent_info",
        return_value=conversation.AgentInfo(
            id="test-agent",
            name="Test Agent",
            supports_streaming=False,
        ),
    ):
        await pipeline_input.validate()

    with (
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_prepare_intents"
        ) as mock_prepare_intents,
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_prepare_agent"
        ) as mock_prepare_agent,
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
            return_value=conversation.ConversationResult(intent.IntentResponse("en")),
        ),
    ):
        await pipeline_input.execute()
        await hass.async_block_till_done(wait_background_tasks=True)

    # Recognition uses the STT language because the conversation language is '*'
    assert mock_prepare_intents.mock_calls == prepared_intents
    assert mock_prepare_agent.mock_calls == [call(hass, "test-agent", "en-US")]


@pytest.mark.usefixtures("init_components")
async def test_stt_prepares_recognition_language(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    pipeline_data: PipelineData,
) -> None:
    """Test the prepare loads the intents that recognition uses, and only those."""
    pipeline_id = pipeline_data.pipeline_store.async_get_preferred_item()
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)
    await assist_pipeline.pipeline.async_update_pipeline(
        hass, pipeline, language="en-GB", conversation_language="en"
    )
    pipeline = assist_pipeline.pipeline.async_get_pipeline(hass, pipeline_id)

    pipeline_input = _stt_to_intent_input(hass, mock_chat_session, pipeline)
    await pipeline_input.validate()

    agent = conversation.async_get_agent(hass)
    with patch.object(
        agent, "_load_intents", wraps=agent._load_intents
    ) as mock_load_intents:
        await pipeline_input.execute()
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_load_intents.assert_called_once_with("en")


async def _audio_agent_input() -> AsyncGenerator[bytes]:
    """Yield the spoken audio of the user."""
    yield make_10ms_chunk(b"part1")
    yield make_10ms_chunk(b"part2")
    yield b""


@pytest.mark.parametrize(
    ("supported_features", "expected_stt", "expected_tts"),
    [
        pytest.param(
            conversation.ConversationEntityFeature.AUDIO_INPUT
            | conversation.ConversationEntityFeature.AUDIO_OUTPUT,
            None,
            None,
            id="audio_input_and_output",
        ),
        pytest.param(
            conversation.ConversationEntityFeature.AUDIO_INPUT,
            "stt.mock_stt",
            "tts.test",
            id="audio_input",
        ),
        pytest.param(
            conversation.ConversationEntityFeature.AUDIO_OUTPUT,
            "stt.mock_stt",
            "tts.test",
            id="audio_output",
        ),
        pytest.param(
            conversation.ConversationEntityFeature(0),
            "stt.mock_stt",
            "tts.test",
            id="text",
        ),
    ],
)
@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_from_audio_agent(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    supported_features: conversation.ConversationEntityFeature,
    expected_stt: str | None,
    expected_tts: str | None,
) -> None:
    """Test the pipeline of an agent that hears and speaks has no STT or TTS."""
    mock_audio_agent._attr_supported_features = supported_features

    pipeline = async_get_pipeline(hass, AUDIO_AGENT_ID)

    assert pipeline.id == AUDIO_AGENT_ID
    assert pipeline.name == "Audio Agent"
    assert pipeline.conversation_engine == AUDIO_AGENT_ID
    assert pipeline.stt_engine == expected_stt
    assert pipeline.tts_engine == expected_tts


@pytest.mark.parametrize(
    "response_audio",
    [
        pytest.param(b"\x01\x02\x03\x04", id="response_audio"),
        pytest.param(None, id="no_response_audio"),
    ],
)
@pytest.mark.usefixtures("init_audio_agent")
@freeze_time("2025-10-31 12:00:00")
async def test_pipeline_audio_agent(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    response_audio: bytes | None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a conversation agent that receives the spoken audio."""
    mock_audio_agent.response_audio = response_audio

    events: list[assist_pipeline.PipelineEvent] = []

    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=_stt_metadata(),
        stt_stream=_audio_agent_input(),
        pipeline_id=AUDIO_AGENT_ID,
        tts_audio_output="wav",
        audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
    )

    assert process_events(events) == snapshot
    assert mock_audio_agent.received_audio == [
        make_10ms_chunk(b"part1"),
        make_10ms_chunk(b"part2"),
    ]


@pytest.mark.parametrize(
    "tts_streams_text",
    [pytest.param(False, id="tts"), pytest.param(True, id="streaming_tts")],
)
@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_response_audio(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    mock_tts_entity: MockTTSEntity,
    tts_streams_text: bool,
) -> None:
    """Test the spoken response of the agent is played instead of its text."""
    mock_tts_entity.async_supports_streaming_input = Mock(return_value=tts_streams_text)
    # Long enough to start streaming the text into TTS
    mock_audio_agent.response_text = "agent response " * 10
    events: list[assist_pipeline.PipelineEvent] = []

    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=_stt_metadata(),
        stt_stream=_audio_agent_input(),
        pipeline_id=AUDIO_AGENT_ID,
        tts_audio_output="wav",
    )

    tts_end = next(event for event in events if event.type == PipelineEventType.TTS_END)
    assert tts_end.data
    stream = tts.async_get_stream(hass, tts_end.data["tts_output"]["token"])
    assert stream is not None
    result_data = b"".join([chunk async for chunk in stream.async_stream_result()])

    with io.BytesIO(result_data) as wav_io, wave.open(wav_io, "rb") as wav_reader:
        assert wav_reader.getframerate() == 16000
        assert wav_reader.getsampwidth() == 2
        assert wav_reader.getnchannels() == 1
        assert wav_reader.readframes(wav_reader.getnframes()) == (
            mock_audio_agent.response_audio
        )


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_text_input(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    mock_chat_session: chat_session.ChatSession,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a conversation agent responds with spoken audio to text."""
    events: list[assist_pipeline.PipelineEvent] = []

    pipeline_input = PipelineInput(
        intent_input="hello",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=async_get_pipeline(hass, AUDIO_AGENT_ID),
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
            tts_audio_output="wav",
        ),
    )

    await pipeline_input.validate()
    await pipeline_input.execute()

    assert process_events(events) == snapshot
    assert not mock_audio_agent.received_audio


@pytest.mark.usefixtures("init_audio_agent")
@pytest.mark.parametrize("pipeline_id", [None, AUDIO_AGENT_ID])
@pytest.mark.parametrize("intent_input", ["", " \n"])
async def test_blank_text_input(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    pipeline_id: str | None,
    intent_input: str,
) -> None:
    """Test blank text does not reach the conversation agent."""
    events: list[assist_pipeline.PipelineEvent] = []
    pipeline_input = PipelineInput(
        intent_input=intent_input,
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=async_get_pipeline(hass, pipeline_id),
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
        ),
    )
    await pipeline_input.validate()
    await pipeline_input.execute()

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert events[1].data == {
        "code": "stt-no-text-recognized",
        "message": "No text recognized",
    }


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize("transcript", ["", " \n"])
async def test_blank_transcript(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    mock_stt_provider_entity: MockSTTProviderEntity,
    transcript: str,
) -> None:
    """Test a blank transcript does not reach the conversation agent."""
    events: list[assist_pipeline.PipelineEvent] = []
    mock_stt_provider_entity.text = transcript
    pipeline_input = _stt_to_intent_input(
        hass,
        mock_chat_session,
        async_get_pipeline(hass),
        event_callback=events.append,
    )
    await pipeline_input.validate()
    await pipeline_input.execute()

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert events[2].data == {
        "code": "stt-no-text-recognized",
        "message": "No text recognized",
    }


@pytest.mark.parametrize(
    ("start_stage", "end_stage", "pipeline_input", "message"),
    [
        pytest.param(
            assist_pipeline.PipelineStage.STT,
            assist_pipeline.PipelineStage.STT,
            {"stt_metadata": _stt_metadata(), "stt_stream": _audio_agent_input()},
            "the pipeline does not support speech-to-text",
            id="speech_to_text_only",
        ),
        pytest.param(
            assist_pipeline.PipelineStage.TTS,
            assist_pipeline.PipelineStage.TTS,
            {"tts_input": "hello"},
            "the pipeline does not support text-to-speech",
            id="text_to_speech_only",
        ),
    ],
)
@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_needs_agent(
    hass: HomeAssistant,
    mock_chat_session: chat_session.ChatSession,
    start_stage: assist_pipeline.PipelineStage,
    end_stage: assist_pipeline.PipelineStage,
    pipeline_input: dict[str, Any],
    message: str,
) -> None:
    """Test the agent can only replace STT and TTS when it is part of the run."""
    run_input = PipelineInput(
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=async_get_pipeline(hass, AUDIO_AGENT_ID),
            start_stage=start_stage,
            end_stage=end_stage,
            event_callback=lambda event: None,
        ),
        **pipeline_input,
    )

    with pytest.raises(PipelineRunValidationError, match=message):
        await run_input.validate()


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_unsupported_audio_output(
    hass: HomeAssistant, mock_chat_session: chat_session.ChatSession
) -> None:
    """Test response audio without a TTS engine only takes preferred format options."""
    pipeline_input = PipelineInput(
        intent_input="hello",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=async_get_pipeline(hass, AUDIO_AGENT_ID),
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=lambda event: None,
            tts_audio_output={tts.ATTR_VOICE: "alice"},
        ),
    )

    with (
        patch("homeassistant.components.tts.async_default_engine", return_value=None),
        pytest.raises(TextToSpeechError) as exc_info,
    ):
        await pipeline_input.validate()

    assert exc_info.value.code == "tts-not-supported"


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_reply_without_tts_engine(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test a reply without audio is not spoken when there is no TTS engine."""
    mock_audio_agent.response_audio = None
    events: list[assist_pipeline.PipelineEvent] = []

    with patch("homeassistant.components.tts.async_default_engine", return_value=None):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
        )

    event_types = [event.type for event in events]
    assert PipelineEventType.INTENT_END in event_types
    assert PipelineEventType.TTS_START not in event_types
    assert event_types[-1] == PipelineEventType.RUN_END


def _end_input(
    user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
) -> None:
    assert user_input.audio is not None
    user_input.audio.async_end_input()


def _add_response(
    user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
) -> None:
    chat_log.async_add_assistant_content_without_tools(
        conversation.AssistantContent(agent_id=user_input.agent_id, content="Sure")
    )


@pytest.mark.parametrize(
    "end_input",
    [
        pytest.param(_end_input, id="end_input"),
        # Agents that add their response without streaming it
        pytest.param(_add_response, id="response"),
    ],
)
@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_listening_end_stops_audio(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    end_input: Callable[[conversation.ConversationInput, conversation.ChatLog], None],
) -> None:
    """Test the end of the input ends the audio while the agent waits for more."""

    async def satellite_audio() -> AsyncGenerator[bytes]:
        yield make_10ms_chunk(b"audio")
        # Like a satellite that stops sending audio when listening ends
        await asyncio.Event().wait()

    audio_run = Mock(spec=voice_support.AudioRun)
    audio_run.listening = False
    audio_run.speech_ended_ms = None
    audio_run.wake_word_timed_out = False
    audio_run.async_wake_word = AsyncMock(return_value=None)
    audio_run.async_close = AsyncMock()

    async def start_run(
        hass: HomeAssistant,
        request: voice_support.AudioRunRequest,
        audio: AsyncIterable[bytes],
    ) -> voice_support.AudioRun:
        audio_run.async_stream = Mock(return_value=audio)
        return audio_run

    received_audio: list[bytes] = []
    closed_at_listening_end = False

    async def end_input_while_reading(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio is not None
        audio = aiter(user_input.audio.stream)
        received_audio.append(await anext(audio))

        async def read_rest() -> None:
            received_audio.extend([chunk async for chunk in audio])

        reader = hass.async_create_task(read_rest())
        end_input(user_input, chat_log)
        # Before the reader reads again
        nonlocal closed_at_listening_end
        closed_at_listening_end = audio_run.async_close.await_count == 1
        # An agent that reads to the end of the audio before it returns
        await reader
        chat_log.async_add_user_content(
            conversation.UserContent(content="agent transcript")
        )
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    with (
        patch(
            "homeassistant.components.voice_support.async_start_run",
            side_effect=start_run,
        ),
        patch.object(
            mock_audio_agent,
            "_async_handle_message",
            side_effect=end_input_while_reading,
        ),
    ):
        async with asyncio.timeout(5):
            await assist_pipeline.async_pipeline_from_audio_stream(
                hass,
                context=Context(),
                event_callback=Mock(),
                stt_metadata=_stt_metadata(),
                stt_stream=satellite_audio(),
                pipeline_id=AUDIO_AGENT_ID,
                tts_audio_output="wav",
                audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
            )

    assert len(received_audio) == 1
    # The run stops relaying audio as soon as listening ends
    assert closed_at_listening_end
    audio_run.async_close.assert_awaited_once()


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_cancelled_run_ends_response_audio(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test cancelling the run while the agent speaks ends its audio."""
    audio_set = asyncio.Event()
    audio_closed = asyncio.Event()

    async def response_audio() -> AsyncGenerator[bytes]:
        try:
            yield b"\x01\x02"
            # Like a relay whose producer went away with the cancelled agent
            await asyncio.Event().wait()
        finally:
            audio_closed.set()

    async def speak_then_work(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio_output is not None
        chat_log.async_add_user_content(
            conversation.UserContent(content="tell me a story")
        )
        user_input.audio_output.async_set_response_audio_stream(
            tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1),
            response_audio(),
        )
        audio_set.set()
        await asyncio.Event().wait()
        raise AssertionError("The run was not cancelled")

    with patch.object(
        mock_audio_agent, "_async_handle_message", side_effect=speak_then_work
    ):
        run_task = hass.async_create_task(
            assist_pipeline.async_pipeline_from_audio_stream(
                hass,
                context=Context(),
                event_callback=Mock(),
                stt_metadata=_stt_metadata(),
                stt_stream=_audio_agent_input(),
                pipeline_id=AUDIO_AGENT_ID,
                tts_audio_output="wav",
                audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
            )
        )
        await audio_set.wait()
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task

    async with asyncio.timeout(1):
        await audio_closed.wait()


async def test_stop_closes_partially_consumed_audio() -> None:
    """Stopping input closes the source even if the agent stops reading."""
    stop = asyncio.Event()
    closing = asyncio.Event()
    allow_close = asyncio.Event()
    closed = asyncio.Event()

    async def audio() -> AsyncGenerator[bytes]:
        try:
            yield b"first"
        finally:
            closing.set()
            await allow_close.wait()
            closed.set()

    stream = _async_stream_until_stopped(audio(), stop)
    try:
        assert await anext(stream) == b"first"
        stop.set()
        async with asyncio.timeout(1):
            await closing.wait()
        # Resume the consumer while source cleanup is still in progress.
        asyncio.get_running_loop().call_soon(allow_close.set)
        assert await anext(stream, None) is None
        assert closed.is_set()
    finally:
        allow_close.set()
        await stream.aclose()


async def test_stop_closes_audio_with_a_buffered_chunk() -> None:
    """Test a stop closes audio that already gave its next chunk."""
    stop = asyncio.Event()
    closed = asyncio.Event()
    context = ContextVar("audio_context")

    async def audio() -> AsyncGenerator[bytes]:
        token = context.set(True)
        try:
            yield b"first"
            # The stop comes while the next chunk is already given
            stop.set()
            yield b"buffered"
            await asyncio.Event().wait()
        finally:
            context.reset(token)
            closed.set()

    assert [chunk async for chunk in _async_stream_until_stopped(audio(), stop)] == [
        b"first"
    ]
    assert closed.is_set()


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_intent_start_time(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the held-back start of intent recognition has the time it is sent."""

    async def listen_then_answer(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio is not None
        async for _chunk in user_input.audio.stream:
            pass
        # The agent takes a while to hear the user
        freezer.tick(2)
        chat_log.async_add_user_content(conversation.UserContent(content="hello"))
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    events: list[assist_pipeline.PipelineEvent] = []

    with patch.object(
        mock_audio_agent, "_async_handle_message", side_effect=listen_then_answer
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        )

    stt_end = next(event for event in events if event.type is PipelineEventType.STT_END)
    intent_start = next(
        event for event in events if event.type is PipelineEventType.INTENT_START
    )
    assert intent_start.timestamp == stt_end.timestamp


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_response_audio_set_twice(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test an agent can set the audio of its response only once per turn."""

    async def set_audio_twice(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio_output is not None

        async def response_audio() -> AsyncGenerator[bytes]:
            yield b"\x01\x02"

        for _ in range(2):
            user_input.audio_output.async_set_response_audio_stream(
                tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1),
                response_audio(),
            )

        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    events: list[assist_pipeline.PipelineEvent] = []

    with patch.object(
        mock_audio_agent, "_async_handle_message", side_effect=set_audio_twice
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
        )

    assert events[-2].type == PipelineEventType.ERROR
    assert events[-2].data is not None
    assert events[-2].data["code"] == "intent-failed"
    assert (
        len(
            [
                event
                for event in events
                if event.data and event.data.get("tts_start_streaming")
            ]
        )
        == 1
    )


def _add_transcript(
    user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
) -> None:
    chat_log.async_add_user_content(
        conversation.UserContent(content="turn on the light")
    )


_STT_VAD_END_AT_40 = (PipelineEventType.STT_VAD_END, {"timestamp": 40})
_STT_END_WITH_TRANSCRIPT = (
    PipelineEventType.STT_END,
    {"stt_output": {"text": "turn on the light"}},
)
_ANY_INTENT_START = (PipelineEventType.INTENT_START, ANY)


@pytest.mark.parametrize(
    ("steps", "expected_events"),
    [
        pytest.param(
            (_end_input, _add_transcript),
            [_STT_VAD_END_AT_40, _ANY_INTENT_START, _STT_END_WITH_TRANSCRIPT],
            id="end_input_first",
        ),
        # The transcript waits for the end of the input
        pytest.param(
            (_add_transcript, _end_input),
            [_STT_VAD_END_AT_40, _STT_END_WITH_TRANSCRIPT, _ANY_INTENT_START],
            id="transcript_first",
        ),
    ],
)
@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_ends_the_command(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    steps: tuple[
        Callable[[conversation.ConversationInput, conversation.ChatLog], None], ...
    ],
    expected_events: list[tuple[PipelineEventType, Any]],
) -> None:
    """Test the agent, not voice activity detection, ends the voice command."""
    chunks_read = 0

    async def satellite_audio() -> AsyncGenerator[bytes]:
        nonlocal chunks_read
        for _ in range(20):
            chunks_read += 1
            yield make_10ms_chunk(b"audio")

    received_audio: list[bytes] = []

    async def end_after_five_chunks(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio is not None
        audio = aiter(user_input.audio.stream)
        received_audio.extend([await anext(audio) for _ in range(5)])
        for step in steps:
            step(user_input, chat_log)
        # The audio ends with the input
        received_audio.extend([chunk async for chunk in audio])
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    events: list[assist_pipeline.PipelineEvent] = []

    with (
        patch.object(
            mock_audio_agent,
            "_async_handle_message",
            side_effect=end_after_five_chunks,
        ),
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.VoiceCommandSegmenter"
        ) as mock_vad,
        patch(
            "homeassistant.components.assist_pipeline.audio_enhancer.MicroVad"
        ) as mock_micro_vad,
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=satellite_audio(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=True),
        )

    mock_vad.assert_not_called()
    mock_micro_vad.assert_not_called()
    assert len(received_audio) == 5
    assert chunks_read < 20
    # Satellites stop listening when the input ends
    assert [
        (event.type, event.data)
        for event in events
        if event.type
        in (
            PipelineEventType.STT_VAD_START,
            PipelineEventType.STT_VAD_END,
            PipelineEventType.STT_END,
            PipelineEventType.INTENT_START,
        )
    ] == expected_events


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_first_audio_ends_input(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test the first response audio ends the input, and the transcript may follow."""
    events: list[assist_pipeline.PipelineEvent] = []
    intent_started = asyncio.Event()
    event_types_when_set: list[PipelineEventType] = []

    def on_event(event: assist_pipeline.PipelineEvent) -> None:
        events.append(event)
        if event.type is PipelineEventType.INTENT_START:
            intent_started.set()

    async def audio_then_transcript(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio is not None
        assert user_input.audio_output is not None
        async for _chunk in user_input.audio.stream:
            pass

        async def response_audio() -> AsyncGenerator[bytes]:
            yield b"\x01\x02"

        user_input.audio_output.async_set_response_audio_stream(
            tts.PcmFormat(sample_rate=16000, sample_width=2, channels=1),
            response_audio(),
        )
        event_types_when_set.extend(event.type for event in events)
        async with asyncio.timeout(1):
            await intent_started.wait()
        chat_log.async_add_user_content(conversation.UserContent(content="hello"))
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content="Hi")
        )
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    with patch.object(
        mock_audio_agent,
        "_async_handle_message",
        side_effect=audio_then_transcript,
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=on_event,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        )

    # Setting the response audio alone keeps the input open
    assert event_types_when_set == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
    ]
    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
        PipelineEventType.STT_VAD_END,
        PipelineEventType.INTENT_START,
        PipelineEventType.INTENT_PROGRESS,
        PipelineEventType.STT_END,
        PipelineEventType.INTENT_END,
        PipelineEventType.TTS_START,
        PipelineEventType.TTS_END,
        PipelineEventType.RUN_END,
    ]
    assert events[4].data == {"tts_start_streaming": True}
    assert events[5].data == {"stt_output": {"text": "hello"}}


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_transcript_after_answer(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test a transcript after the answer goes to stt-end and before the answer."""
    turn_content: list[tuple[str, str | None]] = []

    async def answer_first(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        assert user_input.audio is not None
        async for _chunk in user_input.audio.stream:
            pass

        async def answer() -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
            yield {"role": "assistant"}
            yield {"content": "Hello"}

        async for _content in chat_log.async_add_delta_content_stream(
            user_input.agent_id, answer()
        ):
            pass
        chat_log.async_add_user_content(conversation.UserContent(content="hi"))
        turn_content.extend(
            (content.role, content.content)
            for content in chat_log.content[chat_log.turn_start :]
        )
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    events: list[assist_pipeline.PipelineEvent] = []

    with patch.object(
        mock_audio_agent, "_async_handle_message", side_effect=answer_first
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        )

    assert [
        (event.type, event.data)
        for event in events
        if event.type
        in (
            PipelineEventType.STT_VAD_END,
            PipelineEventType.STT_END,
            PipelineEventType.INTENT_START,
            PipelineEventType.INTENT_PROGRESS,
        )
    ] == [
        (PipelineEventType.STT_VAD_END, ANY),
        (PipelineEventType.INTENT_START, ANY),
        (
            PipelineEventType.INTENT_PROGRESS,
            {"chat_log_delta": {"role": "assistant"}},
        ),
        (
            PipelineEventType.INTENT_PROGRESS,
            {"chat_log_delta": {"content": "Hello"}},
        ),
        (PipelineEventType.STT_END, {"stt_output": {"text": "hi"}}),
    ]
    assert turn_content == [("user", "hi"), ("assistant", "Hello")]


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_skips_local_handling(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    mock_chat_session: chat_session.ChatSession,
) -> None:
    """Test the agent handles text when only it can speak the response."""
    events: list[assist_pipeline.PipelineEvent] = []
    pipeline = replace(
        async_get_pipeline(hass, AUDIO_AGENT_ID), prefer_local_intents=True
    )
    local_response = intent.IntentResponse("en")
    local_response.async_set_speech("Handled locally")

    pipeline_input = PipelineInput(
        intent_input="turn on the kitchen light",
        session=mock_chat_session,
        run=PipelineRun(
            hass,
            context=Context(),
            pipeline=pipeline,
            start_stage=assist_pipeline.PipelineStage.INTENT,
            end_stage=assist_pipeline.PipelineStage.TTS,
            event_callback=events.append,
            tts_audio_output="wav",
        ),
    )

    # Local handling would answer without any way to speak the response
    with (
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_handle_sentence_triggers",
            return_value="Triggered",
        ) as mock_triggers,
        patch(
            "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_handle_intents",
            return_value=local_response,
        ) as mock_intents,
    ):
        await pipeline_input.validate()
        await pipeline_input.execute()

    mock_triggers.assert_not_called()
    mock_intents.assert_not_called()

    intent_end = next(
        event for event in events if event.type == PipelineEventType.INTENT_END
    )
    assert intent_end.data
    assert intent_end.data["processed_locally"] is False
    assert any(event.type == PipelineEventType.TTS_END for event in events)


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_error_before_transcript(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """Test an error of the agent before its transcript is spoken."""
    events: list[assist_pipeline.PipelineEvent] = []

    with patch.object(
        mock_audio_agent,
        "_async_handle_message",
        side_effect=HomeAssistantError("Provider is down"),
    ):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
        )

    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
        PipelineEventType.STT_VAD_END,
        PipelineEventType.INTENT_START,
        PipelineEventType.INTENT_END,
        PipelineEventType.TTS_START,
        PipelineEventType.TTS_END,
        PipelineEventType.RUN_END,
    ]
    response = events[4].data["intent_output"]["response"]
    assert response["response_type"] == "error"
    assert response["speech"]["plain"]["speech"] == "Provider is down"
    assert events[5].data["tts_input"] == "Provider is down"


@pytest.mark.usefixtures("init_audio_agent")
async def test_pipeline_audio_agent_no_transcript(
    hass: HomeAssistant, mock_chat_session: chat_session.ChatSession
) -> None:
    """Test a turn of spoken audio fails when the agent gives no transcript."""
    events: list[assist_pipeline.PipelineEvent] = []
    pipeline_input = _stt_to_intent_input(
        hass,
        mock_chat_session,
        async_get_pipeline(hass, AUDIO_AGENT_ID),
        event_callback=events.append,
    )
    await pipeline_input.validate()

    response = intent.IntentResponse(language=hass.config.language)
    response.async_set_speech("Agent response")
    with patch(
        "homeassistant.components.assist_pipeline.default_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(response=response),
    ):
        await pipeline_input.execute()

    # The input still ends when the agent does not read the audio
    assert [event.type for event in events] == [
        PipelineEventType.RUN_START,
        PipelineEventType.STT_START,
        PipelineEventType.STT_VAD_END,
        PipelineEventType.INTENT_START,
        PipelineEventType.ERROR,
        PipelineEventType.RUN_END,
    ]
    assert events[4].data == {
        "code": "stt-no-text-recognized",
        "message": "No text recognized",
    }
    with conversation.async_get_chat_log(hass, mock_chat_session) as chat_log:
        assert [(c.role, c.content) for c in chat_log.content[1:]] == [
            ("assistant", "(no response)"),
        ]


@pytest.mark.usefixtures("init_audio_agent")
@pytest.mark.parametrize("with_tools_api", [False, True])
async def test_review_direct_response_ends_input(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    with_tools_api: bool,
) -> None:
    """Direct assistant responses close input before the agent returns."""
    events: list[assist_pipeline.PipelineEvent] = []
    ended_after_response: list[bool] = []

    async def respond(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        chat_log.async_add_user_content(conversation.UserContent(content="hello"))
        response = conversation.AssistantContent(
            agent_id=user_input.agent_id, content="Hi"
        )
        if with_tools_api:
            async for _ in chat_log.async_add_assistant_content(response):
                pass
        else:
            chat_log.async_add_assistant_content_without_tools(response)
        ended_after_response.append(
            any(event.type == PipelineEventType.STT_VAD_END for event in events)
        )
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    with patch.object(mock_audio_agent, "_async_handle_message", side_effect=respond):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
            tts_audio_output="wav",
            audio_settings=assist_pipeline.AudioSettings(is_vad_enabled=False),
        )
    assert ended_after_response == [True]


@pytest.mark.parametrize("transcript", ["", "   "])
@pytest.mark.usefixtures("init_audio_agent")
async def test_audio_agent_empty_transcript(
    hass: HomeAssistant,
    mock_audio_agent: MockAudioConversationEntity,
    transcript: str,
) -> None:
    """Empty transcripts must not complete speech recognition."""
    events: list[assist_pipeline.PipelineEvent] = []

    async def respond(
        user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        chat_log.async_add_user_content(conversation.UserContent(content=transcript))
        return conversation.ConversationResult(
            response=intent.IntentResponse(language=user_input.language),
            conversation_id=chat_log.conversation_id,
        )

    with patch.object(mock_audio_agent, "_async_handle_message", side_effect=respond):
        await assist_pipeline.async_pipeline_from_audio_stream(
            hass,
            context=Context(),
            event_callback=events.append,
            stt_metadata=_stt_metadata(),
            stt_stream=_audio_agent_input(),
            pipeline_id=AUDIO_AGENT_ID,
        )

    assert PipelineEventType.STT_END not in [event.type for event in events]
    assert next(
        event.data for event in events if event.type == PipelineEventType.ERROR
    ) == {
        "code": "stt-no-text-recognized",
        "message": "No text recognized",
    }


async def test_audio_iterator_preserves_context() -> None:
    """Source completion and iteration use the same context."""
    context = ContextVar("audio_context")

    async def audio() -> AsyncGenerator[bytes]:
        token = context.set(True)
        try:
            yield b"one"
            yield b"two"
        finally:
            context.reset(token)

    assert [
        chunk async for chunk in _async_stream_until_stopped(audio(), asyncio.Event())
    ] == [
        b"one",
        b"two",
    ]


async def test_audio_iterator_propagates_error() -> None:
    """Source errors reach the consumer."""

    async def audio() -> AsyncGenerator[bytes]:
        yield b"one"
        raise ValueError("source failed")

    with pytest.raises(ValueError, match="source failed"):
        _ = [
            chunk
            async for chunk in _async_stream_until_stopped(audio(), asyncio.Event())
        ]


@pytest.mark.usefixtures("init_audio_agent")
async def test_audio_agent_returned_error_history(
    hass: HomeAssistant, mock_chat_session: chat_session.ChatSession
) -> None:
    """Error speech is recorded even when no transcript exists."""
    pipeline_input = _stt_to_intent_input(
        hass, mock_chat_session, async_get_pipeline(hass, AUDIO_AGENT_ID)
    )
    await pipeline_input.validate()
    response = intent.IntentResponse(language=hass.config.language)
    response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, "Provider is down")
    response.async_set_speech("Provider is down")
    with patch(
        "homeassistant.components.assist_pipeline.agent_pipeline.conversation.async_converse",
        return_value=conversation.ConversationResult(response=response),
    ):
        await pipeline_input.execute()

    with conversation.async_get_chat_log(hass, mock_chat_session) as chat_log:
        assert [
            (content.role, content.content) for content in chat_log.content[1:]
        ] == [
            ("assistant", "Provider is down"),
        ]


@pytest.mark.usefixtures("init_audio_agent")
async def test_audio_agent_requires_response_transcript(
    hass: HomeAssistant, mock_audio_agent: MockAudioConversationEntity
) -> None:
    """A spoken reply needs a transcript even if playback already started."""
    mock_audio_agent.response_text = " "
    events: list[assist_pipeline.PipelineEvent] = []
    await assist_pipeline.async_pipeline_from_audio_stream(
        hass,
        context=Context(),
        event_callback=events.append,
        stt_metadata=_stt_metadata(),
        stt_stream=_audio_agent_input(),
        pipeline_id=AUDIO_AGENT_ID,
    )

    assert any(event.data == {"tts_start_streaming": True} for event in events)
    error = next(event for event in events if event.type == PipelineEventType.ERROR)
    assert error.data["code"] == "intent-missing-response-transcript"
