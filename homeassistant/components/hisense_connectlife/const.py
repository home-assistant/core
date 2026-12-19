"""Constants for the Hisense ConnectLife integration."""

DOMAIN = "hisense_connectlife"

UPDATE_INTERVAL = 30

MIN_TEMP = 16
MAX_TEMP = 30

FAN_ULTRA_LOW = "ultra_low"
FAN_MEDIUM_LOW = "medium_low"
FAN_ULTRA_HIGH = "ultra_high"
FAN_MEDIUM_HIGH = "medium_high"


class StatusKey:
    """Status keys for device properties."""

    POWER = "t_power"
    MODE = "t_work_mode"
    FAN_SPEED = "t_fan_speed"
    TEMPERATURE = "f_temp_in"
    T_TEMP_TYPE = "t_temp_type"
    TARGET_TEMP = "t_temp"
    SWING = "t_up_down"
    HORIZONTAL_SWING = "t_left_right"
