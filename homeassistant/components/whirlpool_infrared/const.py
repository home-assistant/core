"""Constants for the Whirlpool Infrared integration."""

from infrared_protocols.commands.whirlpool_wlp import WhirlpoolWlpMode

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
