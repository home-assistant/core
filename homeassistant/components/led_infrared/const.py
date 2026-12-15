"""Constants for the LED Infrared integration."""

from enum import StrEnum

DOMAIN = "led_infrared"
CONF_INFRARED_ENTITY_ID = "infrared_entity_id"
CONF_INFRARED_RECEIVER_ENTITY_ID = "infrared_receiver_entity_id"
CONF_DEVICE_TYPE = "device_type"

SIGNAL_LIGHT_EFFECT = "led_infrared_light_effect_{}"


class LEDIrDeviceType(StrEnum):
    """LED Infrared device types."""

    GENERIC_6_KEY = "generic_6_key"
    GENERIC_10_KEY = "generic_10_key"
    GENERIC_10_KEY_B708 = "generic_10_key_b708"
    GENERIC_13_KEY = "generic_13_key"
    GENERIC_21_KEY = "generic_21_key"
    GENERIC_21_KEY_2 = "generic_21_key_2"
    GENERIC_24_KEY = "generic_24_key"
    GENERIC_40_KEY = "generic_40_key"
    GENERIC_44_KEY = "generic_44_key"
