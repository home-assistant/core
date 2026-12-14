"""Constants for the NAD Infrared integration."""

from enum import StrEnum

DOMAIN = "nad_infrared"
CONF_DEVICE_TYPE = "device_type"
CONF_INFRARED_ENTITY_ID = "infrared_entity_id"
CONF_INFRARED_RECEIVER_ENTITY_ID = "infrared_receiver_entity_id"


class NADDeviceType(StrEnum):
    """NAD device types."""

    RECEIVER = "receiver"
    AMPLIFIER = "amplifier"
    TUNER = "tuner"
    CD_PLAYER = "cd_player"
    CASSETTE_DECK = "cassette_deck"


DEVICE_NAMES: dict[NADDeviceType, str] = {
    NADDeviceType.RECEIVER: "NAD receiver",
    NADDeviceType.AMPLIFIER: "NAD amplifier",
    NADDeviceType.TUNER: "NAD tuner",
    NADDeviceType.CD_PLAYER: "NAD CD player",
    NADDeviceType.CASSETTE_DECK: "NAD cassette deck",
}

# Device types whose media player can follow the device's own remote through an
# infrared receiver. A tuner has no media player, so it has nothing to follow.
INFRARED_RECEIVER_DEVICE_TYPES: frozenset[NADDeviceType] = frozenset(
    {
        NADDeviceType.RECEIVER,
        NADDeviceType.AMPLIFIER,
        NADDeviceType.CD_PLAYER,
        NADDeviceType.CASSETTE_DECK,
    }
)
