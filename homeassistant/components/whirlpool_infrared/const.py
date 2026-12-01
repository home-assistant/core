"""Constants for the Whirlpool Infrared integration."""

from infrared_protocols.commands.whirlpool_wlp import (
    WhirlpoolWlpConvert,
    WhirlpoolWlpMode,
    WhirlpoolWlpSwingV,
)

from homeassistant.components.climate import HVACMode

DOMAIN = "whirlpool_infrared"
CONF_INFRARED_EMITTER_ENTITY_ID = "infrared_emitter_entity_id"
CONF_INFRARED_RECEIVER_ENTITY_ID = "infrared_receiver_entity_id"
CONF_HVAC_MODES = "hvac_modes"

DEFAULT_HVAC_MODES = [
    HVACMode.HEAT_COOL,
    HVACMode.COOL,
    HVACMode.DRY,
    HVACMode.FAN_ONLY,
]

HA_MODE_TO_LIB: dict[HVACMode, WhirlpoolWlpMode] = {
    HVACMode.HEAT_COOL: WhirlpoolWlpMode.AUTO,
    HVACMode.COOL: WhirlpoolWlpMode.COOL,
    HVACMode.DRY: WhirlpoolWlpMode.DRY,
    HVACMode.FAN_ONLY: WhirlpoolWlpMode.FAN_ONLY,
}
LIB_MODE_TO_HA: dict[WhirlpoolWlpMode, HVACMode] = {
    v: k for k, v in HA_MODE_TO_LIB.items()
}

CONVERT_OPTIONS: dict[str, WhirlpoolWlpConvert] = {
    "off": WhirlpoolWlpConvert.OFF,
    "c1": WhirlpoolWlpConvert.C1,
    "c2": WhirlpoolWlpConvert.C2,
    "c3": WhirlpoolWlpConvert.C3,
    "c4": WhirlpoolWlpConvert.C4,
}
LIB_CONVERT_TO_OPTION: dict[WhirlpoolWlpConvert, str] = {
    v: k for k, v in CONVERT_OPTIONS.items()
}

SWING_POSITION_OPTIONS: dict[str, WhirlpoolWlpSwingV] = {
    "off": WhirlpoolWlpSwingV.OFF,
    "swing": WhirlpoolWlpSwingV.SWING,
    "position_1": WhirlpoolWlpSwingV.POSITION_1,
    "position_2": WhirlpoolWlpSwingV.POSITION_2,
    "position_3": WhirlpoolWlpSwingV.POSITION_3,
    "position_4": WhirlpoolWlpSwingV.POSITION_4,
    "position_5": WhirlpoolWlpSwingV.POSITION_5,
}
LIB_SWING_TO_OPTION: dict[WhirlpoolWlpSwingV, str] = {
    v: k for k, v in SWING_POSITION_OPTIONS.items()
}
