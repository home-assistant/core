"""Constants for the Google Generative AI Conversation integration."""

import logging

from homeassistant.const import CONF_LLM_HASS_API, CONF_PROMPT
from homeassistant.helpers import llm

LOGGER = logging.getLogger(__package__)

DOMAIN = "google_generative_ai_conversation"
DEFAULT_TITLE = "Google Generative AI"

DEFAULT_CONVERSATION_NAME = "Google AI Conversation"
DEFAULT_EVALUATION_NAME = "Google AI Evaluation"
DEFAULT_STT_NAME = "Google AI STT"
DEFAULT_TTS_NAME = "Google AI TTS"
DEFAULT_AI_TASK_NAME = "Google AI Task"
DEFAULT_LIVE_NAME = "Google AI Live"

SIGNAL_USAGE = f"{DOMAIN}_usage_{{}}"

DEFAULT_STT_PROMPT = "Transcribe the attached audio"

CONF_RECOMMENDED = "recommended"
CONF_CHAT_MODEL = "chat_model"
RECOMMENDED_CHAT_MODEL = "models/gemini-3.1-flash-lite"
RECOMMENDED_EVALUATION_MODEL = "models/gemini-decision-2"
# Gemini rejects requests with more than 100 MB of inline data, and attachments
# grow by about a third when base64-encoded into the JSON request.
# See https://ai.google.dev/gemini-api/docs/file-input-methods
MAX_EVALUATION_ATTACHMENT_BYTES = 75_000_000
RECOMMENDED_STT_MODEL = RECOMMENDED_CHAT_MODEL
RECOMMENDED_TTS_MODEL = "models/gemini-3.8-flash-tts"
RECOMMENDED_IMAGE_MODEL = "models/gemini-2.5-flash-image"
LIVE_MODEL = "models/gemini-4-live"
CONF_TEMPERATURE = "temperature"
RECOMMENDED_TEMPERATURE = 1.0
CONF_TOP_P = "top_p"
RECOMMENDED_TOP_P = 0.95
CONF_TOP_K = "top_k"
RECOMMENDED_TOP_K = 64
CONF_MAX_TOKENS = "max_tokens"
RECOMMENDED_MAX_TOKENS = 3000
# Input 5000, output 19400 = 0.05 USD
RECOMMENDED_AI_TASK_MAX_TOKENS = 19400
CONF_HARASSMENT_BLOCK_THRESHOLD = "harassment_block_threshold"
CONF_HATE_BLOCK_THRESHOLD = "hate_block_threshold"
CONF_SEXUAL_BLOCK_THRESHOLD = "sexual_block_threshold"
CONF_DANGEROUS_BLOCK_THRESHOLD = "dangerous_block_threshold"
RECOMMENDED_HARM_BLOCK_THRESHOLD = "BLOCK_MEDIUM_AND_ABOVE"
CONF_USE_GOOGLE_SEARCH_TOOL = "enable_google_search_tool"
RECOMMENDED_USE_GOOGLE_SEARCH_TOOL = False
CONF_THINKING_BUDGET = "thinking_budget"
RECOMMENDED_THINKING_BUDGET = -1
CONF_THINKING_LEVEL = "thinking_level"
RECOMMENDED_THINKING_LEVEL = "auto"
CONF_VOICE = "voice"
RECOMMENDED_VOICE = "zephyr"

TIMEOUT_MILLIS = 10000
FILE_POLLING_INTERVAL_SECONDS = 0.05

RECOMMENDED_CONVERSATION_OPTIONS = {
    CONF_PROMPT: llm.DEFAULT_INSTRUCTIONS_PROMPT,
    CONF_LLM_HASS_API: [llm.LLM_API_ASSIST],
    CONF_RECOMMENDED: True,
}

RECOMMENDED_STT_OPTIONS = {
    CONF_PROMPT: DEFAULT_STT_PROMPT,
    CONF_RECOMMENDED: True,
}

RECOMMENDED_TTS_OPTIONS = {
    CONF_RECOMMENDED: True,
}

RECOMMENDED_AI_TASK_OPTIONS = {
    CONF_RECOMMENDED: True,
}

RECOMMENDED_EVALUATION_OPTIONS = {
    CONF_CHAT_MODEL: RECOMMENDED_EVALUATION_MODEL,
}

RECOMMENDED_LIVE_OPTIONS = {
    CONF_PROMPT: llm.DEFAULT_INSTRUCTIONS_PROMPT,
    CONF_LLM_HASS_API: [llm.LLM_API_ASSIST],
    CONF_VOICE: RECOMMENDED_VOICE,
}

# See https://ai.google.dev/gemini-api/docs/speech-generation#voices
VOICES = (
    "Zephyr (Bright)",
    "Puck (Upbeat)",
    "Charon (Informative)",
    "Kore (Firm)",
    "Fenrir (Excitable)",
    "Leda (Youthful)",
    "Orus (Firm)",
    "Aoede (Breezy)",
    "Callirrhoe (Easy-going)",
    "Autonoe (Bright)",
    "Enceladus (Breathy)",
    "Iapetus (Clear)",
    "Umbriel (Easy-going)",
    "Algieba (Smooth)",
    "Despina (Smooth)",
    "Erinome (Clear)",
    "Algenib (Gravelly)",
    "Rasalgethi (Informative)",
    "Laomedeia (Upbeat)",
    "Achernar (Soft)",
    "Alnilam (Firm)",
    "Schedar (Even)",
    "Gacrux (Mature)",
    "Pulcherrima (Forward)",
    "Achird (Friendly)",
    "Zubenelgenubi (Casual)",
    "Vindemiatrix (Gentle)",
    "Sadachbia (Lively)",
    "Sadaltager (Knowledgeable)",
    "Sulafat (Warm)",
)
