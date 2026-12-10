"""Conversation agent selection and session data for Assist pipelines."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
import logging

from homeassistant.components import conversation
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import chat_session
from homeassistant.util.hass_dict import HassKey

from .controller import PipelineController
from .error import IntentRecognitionError
from .models import Pipeline

_LOGGER = logging.getLogger(__name__)

KEY_PIPELINE_CONVERSATION_DATA: HassKey[dict[str, PipelineConversationData]] = HassKey(
    "pipeline_conversation_data"
)


@dataclass
class PipelineConversationData:
    """Hold data for the duration of a conversation."""

    continue_conversation_agent: str | None = None
    """The agent that requested the conversation to be continued."""


@callback
def async_get_intent_agent(
    host: PipelineController, conversation_data: PipelineConversationData
) -> tuple[conversation.AgentInfo, bool]:
    """Return the agent of the run, and True if it continues a conversation."""
    if (continue_agent := conversation_data.continue_conversation_agent) is not None:
        agent_info = conversation.async_get_agent_info(host.hass, continue_agent)
        if agent_info is None:
            conversation_data.continue_conversation_agent = None
            raise IntentRecognitionError(
                code="intent-agent-not-found",
                message=(
                    f"Intent recognition engine {continue_agent}"
                    " asked for follow-up but is no longer found"
                ),
            )
        return (agent_info, True)

    agent_info = conversation.async_get_agent_info(
        host.hass,
        host.pipeline.conversation_engine or conversation.HOME_ASSISTANT_AGENT,
    )
    if agent_info is None:
        engine = host.pipeline.conversation_engine or "default"
        raise IntentRecognitionError(
            code="intent-not-supported",
            message=f"Intent recognition engine {engine} is not found",
        )
    return (agent_info, False)


def intent_input_language(pipeline: Pipeline) -> str:
    """Return the language that intent recognition uses."""
    if pipeline.conversation_language == MATCH_ALL:
        # LLMs support all languages ('*') so use languages from the
        # pipeline for intent fallback.
        #
        # We prioritize the STT and TTS languages because they may be more
        # specific, such as "zh-CN" instead of just "zh". This is necessary
        # for languages whose intents are split out by region when
        # preferring local intent matching.
        return pipeline.stt_language or pipeline.tts_language or pipeline.language
    return pipeline.conversation_language


@callback
def async_get_pipeline_conversation_data(
    hass: HomeAssistant, session: chat_session.ChatSession
) -> PipelineConversationData:
    """Get the pipeline data for a specific conversation."""
    all_conversation_data = hass.data.get(KEY_PIPELINE_CONVERSATION_DATA)
    if all_conversation_data is None:
        all_conversation_data = {}
        hass.data[KEY_PIPELINE_CONVERSATION_DATA] = all_conversation_data

    data = all_conversation_data.get(session.conversation_id)
    if data is not None:
        return data

    @callback
    def do_cleanup() -> None:
        """Handle cleanup."""
        all_conversation_data.pop(session.conversation_id)

    session.async_on_cleanup(do_cleanup)
    data = all_conversation_data[session.conversation_id] = PipelineConversationData()
    return data


@contextmanager
def convert_intent_errors() -> Generator[None]:
    """Raise the errors of a conversation agent as intent recognition errors."""
    try:
        yield
    except conversation.ConversationBusyError as src_error:
        raise IntentRecognitionError(
            code="intent-busy",
            message=str(src_error),
        ) from src_error
    except Unauthorized as src_error:
        raise IntentRecognitionError(
            code="intent-unauthorized",
            message="Not allowed to continue this conversation",
        ) from src_error
    except Exception as src_error:
        _LOGGER.exception("Unexpected error during intent recognition")
        raise IntentRecognitionError(
            code="intent-failed",
            message="Unexpected error during intent recognition",
        ) from src_error
