"""Constants for the AlarmDecoder component."""

from alarmdecoder.messages import ExpanderMessage, Message, RFMessage

from homeassistant.util.signal_type import SignalTypeFormat

CONF_ALT_NIGHT_MODE = "alt_night_mode"
CONF_AUTO_BYPASS = "auto_bypass"
CONF_CODE_ARM_REQUIRED = "code_arm_required"
CONF_DEVICE_BAUD = "device_baudrate"
CONF_DEVICE_PATH = "device_path"
CONF_RELAY_ADDR = "zone_relayaddr"
CONF_RELAY_CHAN = "zone_relaychan"
CONF_ZONE_LOOP = "zone_loop"
CONF_ZONE_NAME = "zone_name"
CONF_ZONE_NUMBER = "zone_number"
CONF_ZONE_RFID = "zone_rfid"
CONF_ZONE_TYPE = "zone_type"

DEFAULT_ALT_NIGHT_MODE = False
DEFAULT_AUTO_BYPASS = False
DEFAULT_CODE_ARM_REQUIRED = True
DEFAULT_DEVICE_BAUD = 115200
DEFAULT_DEVICE_HOST = "alarmdecoder"
DEFAULT_DEVICE_PATH = "/dev/ttyUSB0"
DEFAULT_DEVICE_PORT = 10000
DEFAULT_ZONE_TYPE = "window"

DEFAULT_ARM_OPTIONS = {
    CONF_ALT_NIGHT_MODE: DEFAULT_ALT_NIGHT_MODE,
    CONF_AUTO_BYPASS: DEFAULT_AUTO_BYPASS,
    CONF_CODE_ARM_REQUIRED: DEFAULT_CODE_ARM_REQUIRED,
}
DEFAULT_ZONE_OPTIONS: dict = {}

DOMAIN = "alarmdecoder"

OPTIONS_ARM = "arm_options"
OPTIONS_ZONES = "zone_options"

PROTOCOL_SERIAL = "serial"
PROTOCOL_SOCKET = "socket"

# Formatted with the config entry ID, so each entry only hears its own interface
SIGNAL_PANEL_MESSAGE: SignalTypeFormat[Message] = SignalTypeFormat(
    "alarmdecoder.panel_message_{}"
)
SIGNAL_REL_MESSAGE: SignalTypeFormat[ExpanderMessage] = SignalTypeFormat(
    "alarmdecoder.rel_message_{}"
)
SIGNAL_RFX_MESSAGE: SignalTypeFormat[RFMessage] = SignalTypeFormat(
    "alarmdecoder.rfx_message_{}"
)
SIGNAL_ZONE_FAULT: SignalTypeFormat[int | None] = SignalTypeFormat(
    "alarmdecoder.zone_fault_{}"
)
SIGNAL_ZONE_RESTORE: SignalTypeFormat[int | None] = SignalTypeFormat(
    "alarmdecoder.zone_restore_{}"
)
