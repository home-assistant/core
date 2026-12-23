"""Constants for the Assist pipeline integration."""

from pathlib import Path

DOMAIN = "assist_pipeline"

DATA_CONFIG = f"{DOMAIN}.config"

DEFAULT_PIPELINE_TIMEOUT = 60 * 5  # seconds

DEFAULT_WAKE_WORD_TIMEOUT = 3  # seconds

CONF_DEBUG_RECORDING_DIR = "debug_recording_dir"
CONF_DEBUG_RECORDING_MAX_SIZE = "debug_recording_max_size"
CONF_DEBUG_RECORDING_MAX_AGE = "debug_recording_max_age"

DATA_LAST_WAKE_UP = f"{DOMAIN}.last_wake_up"
WAKE_WORD_COOLDOWN = 2  # seconds
SATELLITE_ABORT = "satellite_abort"

EVENT_RECORDING = f"{DOMAIN}_recording"

SAMPLE_RATE = 16000  # hertz
SAMPLE_WIDTH = 2  # bytes
SAMPLE_CHANNELS = 1  # mono
MS_PER_CHUNK = 10
SAMPLES_PER_CHUNK = SAMPLE_RATE // (1000 // MS_PER_CHUNK)  # 10 ms @ 16Khz
BYTES_PER_CHUNK = SAMPLES_PER_CHUNK * SAMPLE_WIDTH * SAMPLE_CHANNELS  # 16-bit

OPTION_PREFERRED = "preferred"

ACKNOWLEDGE_PATH = Path(__file__).parent / "acknowledge.mp3"
PAUSE_PROMPT_PATH = Path(__file__).parent / "pause_prompt.mp3"
"""Played to ask for the command when nobody speaks after the wake word.

The sound is followed by 250 ms of silence: a satellite hears a reply as done
once it is decoded, a little before it has played, and listens again as soon
as it is. Without the silence, it would hear the end of its own prompt.

An MP3, as the acknowledgement sound is: for a satellite that asks for no
format, the reply is named an MP3 and the file is sent as it is."""
