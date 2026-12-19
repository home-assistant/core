"""Constants for Nanoleaf integration."""

from homeassistant.components.event import ButtonEventType

DOMAIN = "nanoleaf"

NANOLEAF_EVENT = f"{DOMAIN}_event"

TOUCH_MODELS = {"NL29", "NL42", "NL52"}

TOUCH_GESTURE_TRIGGER_MAP = {
    0: "single_tap",
    1: "double_tap",
    2: "swipe_up",
    3: "swipe_down",
    4: "swipe_left",
    5: "swipe_right",
}

PANEL_GESTURE_EVENT_TYPES = {"single_tap": ButtonEventType.SINGLE_PRESS}

# Payload (panel_id, gesture); format with serial_no
SIGNAL_PANEL_TAP = "nanoleaf_panel_tap_{}"
