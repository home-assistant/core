"""Constants for the Miele integration."""

from enum import IntEnum

from pymiele import MieleEnum

DOMAIN = "miele"
MANUFACTURER = "Miele"

ACTIONS = "actions"
POWER_ON = "powerOn"
POWER_OFF = "powerOff"
PROCESS_ACTION = "processAction"
PROGRAM_ID = "programId"
VENTILATION_STEP = "ventilationStep"
TARGET_TEMPERATURE = "targetTemperature"
AMBIENT_LIGHT = "ambientLight"
LIGHT = "light"
LIGHT_ON = 1
LIGHT_OFF = 2

# API "no reading" sentinels. Most temperatures use centidegrees (-32768 -> -327.68 °C).
# Some devices report the int16 minimum already in degrees
# after scaling (-3276800 raw -> -32768 C).
DISABLED_TEMP_ENTITIES = (
    -32768 / 100,
    -32766 / 100,
    -32768.0,
    -32766.0,
)


class MieleAppliance(IntEnum):
    """Define appliance types."""

    WASHING_MACHINE = 1
    TUMBLE_DRYER = 2
    WASHING_MACHINE_SEMI_PROFESSIONAL = 3
    TUMBLE_DRYER_SEMI_PROFESSIONAL = 4
    WASHING_MACHINE_PROFESSIONAL = 5
    DRYER_PROFESSIONAL = 6
    DISHWASHER = 7
    DISHWASHER_SEMI_PROFESSIONAL = 8
    DISHWASHER_PROFESSIONAL = 9
    OVEN = 12
    OVEN_MICROWAVE = 13
    HOB_HIGHLIGHT = 14
    STEAM_OVEN = 15
    MICROWAVE = 16
    COFFEE_SYSTEM = 17
    HOOD = 18
    FRIDGE = 19
    FREEZER = 20
    FRIDGE_FREEZER = 21
    ROBOT_VACUUM_CLEANER = 23
    WASHER_DRYER = 24
    DISH_WARMER = 25
    HOB_INDUCTION = 27
    STEAM_OVEN_COMBI = 31
    WINE_CABINET = 32
    WINE_CONDITIONING_UNIT = 33
    WINE_STORAGE_CONDITIONING_UNIT = 34
    STEAM_OVEN_MICRO = 45
    DIALOG_OVEN = 67
    WINE_CABINET_FREEZER = 68
    STEAM_OVEN_MK2 = 73
    HOB_INDUCT_EXTR = 74


DEVICE_TYPE_TAGS = {
    MieleAppliance.WASHING_MACHINE: "washing_machine",
    MieleAppliance.TUMBLE_DRYER: "tumble_dryer",
    MieleAppliance.WASHING_MACHINE_SEMI_PROFESSIONAL: "washing_machine",
    MieleAppliance.TUMBLE_DRYER_SEMI_PROFESSIONAL: "tumble_dryer",
    MieleAppliance.WASHING_MACHINE_PROFESSIONAL: "washing_machine",
    MieleAppliance.DRYER_PROFESSIONAL: "tumble_dryer",
    MieleAppliance.DISHWASHER: "dishwasher",
    MieleAppliance.DISHWASHER_SEMI_PROFESSIONAL: "dishwasher",
    MieleAppliance.DISHWASHER_PROFESSIONAL: "dishwasher",
    MieleAppliance.OVEN: "oven",
    MieleAppliance.OVEN_MICROWAVE: "oven_microwave",
    MieleAppliance.HOB_HIGHLIGHT: "hob",
    MieleAppliance.STEAM_OVEN: "steam_oven",
    MieleAppliance.MICROWAVE: "microwave",
    MieleAppliance.COFFEE_SYSTEM: "coffee_system",
    MieleAppliance.HOOD: "hood",
    MieleAppliance.FRIDGE: "refrigerator",
    MieleAppliance.FREEZER: "freezer",
    MieleAppliance.FRIDGE_FREEZER: "fridge_freezer",
    MieleAppliance.ROBOT_VACUUM_CLEANER: "robot_vacuum_cleaner",
    MieleAppliance.WASHER_DRYER: "washer_dryer",
    MieleAppliance.DISH_WARMER: "warming_drawer",
    MieleAppliance.HOB_INDUCTION: "hob",
    MieleAppliance.STEAM_OVEN_COMBI: "steam_oven_combi",
    MieleAppliance.WINE_CABINET: "wine_cabinet",
    MieleAppliance.WINE_CONDITIONING_UNIT: "wine_conditioning_unit",
    MieleAppliance.WINE_STORAGE_CONDITIONING_UNIT: "wine_unit",
    MieleAppliance.STEAM_OVEN_MICRO: "steam_oven_micro",
    MieleAppliance.DIALOG_OVEN: "dialog_oven",
    MieleAppliance.WINE_CABINET_FREEZER: "wine_cabinet_freezer",
    MieleAppliance.STEAM_OVEN_MK2: "steam_oven",
    MieleAppliance.HOB_INDUCT_EXTR: "hob_extraction",
}


class StateStatus(MieleEnum, missing_to_none=True):
    """Define appliance states."""

    reserved = 0
    off = 1
    on = 2, 148
    programmed = 3
    waiting_to_start = 4
    in_use = 5
    pause = 6
    program_ended = 7
    failure = 8
    program_interrupted = 9
    idle = 10
    rinse_hold = 11
    service = 12
    superfreezing = 13
    supercooling = 14
    superheating = 15
    supercooling_superfreezing = 146
    autocleaning = 147
    not_connected = 255


class MieleActions(IntEnum):
    """Define appliance actions."""

    START = 1
    STOP = 2
    PAUSE = 3
    START_SUPERFREEZE = 4
    STOP_SUPERFREEZE = 5
    START_SUPERCOOL = 6
    STOP_SUPERCOOL = 7


# Possible actions
PROCESS_ACTIONS = {
    "start": MieleActions.START,
    "stop": MieleActions.STOP,
    "pause": MieleActions.PAUSE,
    "start_superfreezing": MieleActions.START_SUPERFREEZE,
    "stop_superfreezing": MieleActions.STOP_SUPERFREEZE,
    "start_supercooling": MieleActions.START_SUPERCOOL,
    "stop_supercooling": MieleActions.STOP_SUPERCOOL,
}


class ProgramPhaseWashingMachine(MieleEnum, missing_to_none=True):
    """Program phase codes for washing machines."""

    not_running = 0, 256, 65535
    pre_wash = 257, 259
    soak = 258
    main_wash = 260, 11004
    rinse = 261, 11005
    rinse_hold = 262
    cleaning = 263
    cooling_down = 264
    drain = 265
    spin = 266, 11010
    anti_crease = 267, 11029
    finished = 268, 11012
    venting = 269
    starch_stop = 270
    freshen_up_and_moisten = 271
    steam_smoothing = 272, 295
    hygiene = 279
    drying = 280
    disinfecting = 285
    flex_load_active = 11047
    automatic_start = 11044
    paused = 11052
    cancelled = 11053


class ProgramPhaseTumbleDryer(MieleEnum, missing_to_none=True):
    """Program phase codes for tumble dryers."""

    not_running = 0, 512, 535, 536, 537, 65535
    program_running = 513
    drying = 514, 11018
    machine_iron = 515
    hand_iron_2 = 516
    normal = 517
    normal_plus = 518
    cooling_down = 519
    hand_iron_1 = 520
    anti_crease = 521, 11029
    finished = 522, 11012
    extra_dry = 523
    hand_iron = 524
    hygiene_drying = 525
    moisten = 526
    thermo_spin = 527
    timed_drying = 528
    warm_air = 529
    steam_smoothing = 530
    comfort_cooling = 531, 11055
    rinse_out_lint = 532
    rinses = 533
    smoothing = 534
    slightly_dry = 538
    safety_cooling = 539
    automatic_start = 11044
    perfect_dry_active = 11054


class ProgramPhaseWasherDryer(MieleEnum, missing_to_none=True):
    """Program phase codes for washer/dryer machines."""

    not_running = 0, 256, 512, 535, 536, 537, 65535
    pre_wash = 257, 259
    soak = 258
    main_wash = 260
    rinse = 261
    rinse_hold = 262
    cleaning = 263
    cooling_down = 264, 519
    drain = 265
    spin = 266
    anti_crease = 267, 521
    finished = 268, 522
    venting = 269
    starch_stop = 270
    freshen_up_and_moisten = 271
    steam_smoothing = 272, 295, 530
    hygiene = 279
    drying = 280, 514
    disinfecting = 285

    program_running = 513
    machine_iron = 515
    hand_iron_2 = 516
    normal = 517
    normal_plus = 518
    hand_iron_1 = 520
    extra_dry = 523
    hand_iron = 524
    moisten = 526
    thermo_spin = 527
    timed_drying = 528
    warm_air = 529
    comfort_cooling = 531
    rinse_out_lint = 532
    rinses = 533
    smoothing = 534
    slightly_dry = 538
    safety_cooling = 539


class ProgramPhaseDishwasher(MieleEnum, missing_to_none=True):
    """Program phase codes for dishwashers."""

    not_running = 0, 1792, 65535
    reactivating = 1793
    pre_dishwash = 1794, 1801
    main_dishwash = 1795
    rinse = 1796
    interim_rinse = 1797
    final_rinse = 1798
    drying = 1799
    finished = 1800


class ProgramPhaseOven(MieleEnum, missing_to_none=True):
    """Program phase codes for ovens."""

    not_running = 0, 65535
    heating_up = 3073
    process_running = 3074
    process_finished = 3078
    searing = 3080
    roasting = 3081
    cooling_down = 3083
    energy_save = 3084
    pre_heating = 3099


class ProgramPhaseWarmingDrawer(MieleEnum, missing_to_none=True):
    """Program phase codes for warming drawers."""

    not_running = 0, 65535
    heating_up = 3073
    door_open = 3075
    keeping_warm = 3094
    cooling_down = 3088


class ProgramPhaseMicrowave(MieleEnum, missing_to_none=True):
    """Program phase for microwave units."""

    not_running = 0, 65535
    heating = 3329
    process_running = 3330
    process_finished = 3334
    energy_save = 3340


class ProgramPhaseCoffeeSystem(MieleEnum, missing_to_none=True):
    """Program phase codes for coffee systems."""

    not_running = 0, 4352, 65535
    heating_up = 3073
    espresso = 4353
    hot_milk = 4354
    milk_foam = 4355
    dispensing = 4361, 4404
    pre_brewing = 4369
    grinding = 4377
    second_espresso = 4385
    second_pre_brewing = 4393
    second_grinding = 4401
    rinse = 4405


class ProgramPhaseRobotVacuumCleaner(MieleEnum, missing_to_none=True):
    """Program phase codes for robot vacuum cleaner."""

    not_running = 0, 65535
    vacuum_cleaning = 5889
    returning = 5890
    vacuum_cleaning_paused = 5891
    going_to_target_area = 5892
    wheel_lifted = 5893  # F1
    dirty_sensors = 5894  # F2
    dust_box_missing = 5895  # F3
    blocked_drive_wheels = 5896  # F4
    blocked_brushes = 5897  # F5
    motor_overload = 5898  # F6
    internal_fault = 5899  # F7
    blocked_front_wheel = 5900  # F8
    docked = 5903, 5904
    remote_controlled = 5910


class ProgramPhaseMicrowaveOvenCombo(MieleEnum, missing_to_none=True):
    """Program phase codes for microwave oven combo."""

    not_running = 0, 65535
    steam_reduction = 3863
    process_running = 3330, 7938
    waiting_for_start = 7939
    heating_up_phase = 3329, 7940
    process_finished = 3334, 7942
    cooling_phase = 3339
    energy_save = 3340


class ProgramPhaseSteamOven(MieleEnum, missing_to_none=True):
    """Program phase codes for steam ovens."""

    not_running = 0, 65535
    steam_reduction = 3863
    process_running = 7938
    waiting_for_start = 7939
    heating_up_phase = 7940
    process_finished = 7942


class ProgramPhaseSteamOvenCombi(MieleEnum, missing_to_none=True):
    """Program phase codes for steam oven combi."""

    not_running = 0, 65535
    heating_up = 3073
    process_running = 3074, 7938
    process_finished = 3078, 7942
    searing = 3080
    roasting = 3081
    energy_save = 3084
    pre_heating = 3099

    steam_reduction = 3863, 7959
    waiting_for_start = 7939
    heating_up_phase = 7940
    drying = 7961
    rinse = 7962


class ProgramPhaseSteamOvenMicro(MieleEnum, missing_to_none=True):
    """Program phase codes for steam oven micro."""

    not_running = 0, 65535

    heating = 3329
    process_running = 3330, 7938, 7942
    process_finished = 3334
    energy_save = 3340

    steam_reduction = 3863
    waiting_for_start = 7939
    heating_up_phase = 7940


PROGRAM_PHASE: dict[int, type[MieleEnum]] = {
    MieleAppliance.WASHING_MACHINE: ProgramPhaseWashingMachine,
    MieleAppliance.WASHING_MACHINE_SEMI_PROFESSIONAL: ProgramPhaseWashingMachine,
    MieleAppliance.WASHING_MACHINE_PROFESSIONAL: ProgramPhaseWashingMachine,
    MieleAppliance.TUMBLE_DRYER: ProgramPhaseTumbleDryer,
    MieleAppliance.DRYER_PROFESSIONAL: ProgramPhaseTumbleDryer,
    MieleAppliance.TUMBLE_DRYER_SEMI_PROFESSIONAL: ProgramPhaseTumbleDryer,
    MieleAppliance.WASHER_DRYER: ProgramPhaseWasherDryer,
    MieleAppliance.DISHWASHER: ProgramPhaseDishwasher,
    MieleAppliance.DISHWASHER_SEMI_PROFESSIONAL: ProgramPhaseDishwasher,
    MieleAppliance.DISHWASHER_PROFESSIONAL: ProgramPhaseDishwasher,
    MieleAppliance.OVEN: ProgramPhaseOven,
    MieleAppliance.OVEN_MICROWAVE: ProgramPhaseMicrowaveOvenCombo,
    MieleAppliance.STEAM_OVEN: ProgramPhaseSteamOven,
    MieleAppliance.STEAM_OVEN_COMBI: ProgramPhaseSteamOvenCombi,
    MieleAppliance.STEAM_OVEN_MK2: ProgramPhaseSteamOvenCombi,
    MieleAppliance.STEAM_OVEN_MICRO: ProgramPhaseSteamOvenMicro,
    MieleAppliance.DIALOG_OVEN: ProgramPhaseOven,
    MieleAppliance.MICROWAVE: ProgramPhaseMicrowave,
    MieleAppliance.COFFEE_SYSTEM: ProgramPhaseCoffeeSystem,
    MieleAppliance.ROBOT_VACUUM_CLEANER: ProgramPhaseRobotVacuumCleaner,
    MieleAppliance.DISH_WARMER: ProgramPhaseWarmingDrawer,
}


class StateProgramType(MieleEnum, missing_to_none=True):
    """Defines program types."""

    normal_operation_mode = 0
    own_program = 1
    automatic_program = 2, 3
    maintenance_program = 4


class StateDryingStep(MieleEnum, missing_to_none=True):
    """Defines drying steps."""

    extra_dry = 0
    normal_plus = 1
    normal = 2
    slightly_dry = 3
    hand_iron_1 = 4
    hand_iron_2 = 5
    machine_iron = 6
    smoothing = 7


class ProgramId(MieleEnum):
    """Program with one or more IDs that can be overridden independently."""

    def __init__(self, *ids: int) -> None:
        """Retain aliases, which MieleEnum.keys() does not expose."""
        self.ids = ids

    @classmethod
    def by_id(cls) -> dict[int, str]:
        """Map every ID, including aliases, to its program state."""
        return {
            program_id: program.name
            for program in cls
            if program.name is not None
            for program_id in program.ids
        }


class WashingMachineProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for washing machines."""

    no_program = 0, -1
    cottons = 1, 10001
    normal = 2
    minimum_iron = 3
    delicates = 4, 10022
    woollens = 8, 10040
    silks = 9, 10042
    starch = 17
    rinse = 18, 10058
    drain_spin = 21, 10036
    curtains = 22, 10055
    shirts = 23, 10038
    denim = 24, 123
    proofing = 27, 10057
    sportswear = 29, 10052
    automatic_plus = 31
    table_linen = 33
    outerwear = 37
    pillows = 39
    towels = 44
    cool_air = 45  # washer-dryer
    warm_air = 46  # washer-dryer
    rinse_out_lint = 48  # washer-dryer
    express = 49
    dark_garments = 50
    separate_rinse_starch = 52
    first_wash = 53, 10053
    whites = 56
    cottons_hygiene = 69
    steam_care = 75  # washer-dryer
    freshen_up = 76  # washer-dryer
    trainers = 77, 10056
    clean_machine = 91, 10067
    down_duvets = 95, 10050
    express_20 = 122, 10029
    baby_clothes = 127
    down_filled_items = 129
    cottons_eco = 133
    quick_power_wash = 146, 10031
    quick_intense = 177
    hand_wash = 178
    eco_40_60 = 190, 10007
    bed_linen = 10047
    easy_care = 10016
    dark_jeans = 10048
    outdoor_garments = 10049
    game_pieces = 10070
    stuffed_toys = 10069
    pre_ironing = 10059
    trainers_refresh = 10066
    smartmatic = 10068
    cottonrepair = 10065
    powerfresh = 10075


class DishWasherProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for dishwashers."""

    no_program = 0, -1
    intensive = 1, 26, 205
    maintenance = 2, 27, 214
    eco = 3, 22, 28, 200
    automatic = 6, 7, 31, 32, 201, 202
    solar_save = 9, 34, 208
    gentle = 10, 35, 210
    extra_quiet = 11, 36, 207
    hygiene = 12, 37, 206
    quick_power_wash = 13, 38, 216
    pasta_paela = 14, 212
    glasses = 213
    tall_items = 17, 42, 211
    glasses_warm = 19
    quick_intense = 21, 46
    normal = 5, 23, 30, 48, 217
    pre_wash = 24
    pot_rests_and_filters = 25
    power_wash = 44, 204
    comfort_wash = 203
    comfort_wash_plus = 209
    rinse_salt = 215
    rinse_and_hold = 219


class TumbleDryerProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for tumble dryers."""

    no_program = 0, -1
    automatic_plus = 1
    cottons = 2, 20, 90, 10001
    minimum_iron = 3, 30, 10016
    woollens_handcare = 4, 40, 10081
    woollens = 10040
    delicates = 5, 50, 10022
    warm_air = 6, 60, 10025
    cool_air = 7, 70, 10027
    express = 8, 80, 10028
    cottons_eco = 9, 99003
    proofing = 12, 120, 10057
    denim = 13, 130, 10039
    shirts = 14, 99004, 10038
    sportswear = 15, 150, 10052
    outerwear = 16, 160, 10049
    silks_handcare = 17, 170, 10082
    standard_pillows = 19, 190
    basket_program = 22, 220, 10072
    cottons_hygiene = 11, 23
    smoothing = 24, 240, 10073
    bed_linen = 31, 99002, 10047
    table_linen = 42
    eco = 66, 10079
    gentle_smoothing = 10, 100
    gentle_denim = 131
    wash2dry = 301
    steam_smoothing = 99001
    large_pillows = 99005
    downs_duvets = 10050
    curtains = 10055
    quick_power_dry = 10032
    automatic = 10044
    quick_hygiene = 10076
    hygiene = 10080
    powerfresh = 10075
    pillows_sanitize = 10092
    custom_program_1 = 13901
    custom_program_2 = 13902
    custom_program_3 = 13903
    custom_program_4 = 13904
    custom_program_5 = 13905
    custom_program_6 = 13906
    custom_program_7 = 13907
    custom_program_8 = 13908
    custom_program_9 = 13909
    custom_program_10 = 13910
    custom_program_11 = 13911
    custom_program_12 = 13912
    custom_program_13 = 13913
    custom_program_14 = 13914
    custom_program_15 = 13915
    custom_program_16 = 13916
    custom_program_17 = 13917
    custom_program_18 = 13918
    custom_program_19 = 13919
    custom_program_20 = 13920


class OvenProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for ovens."""

    no_program = 0, -1, 17003
    defrost = 1, 356
    eco_fan_heat = 6
    auto_roast = 7
    grill = 9
    full_grill = 10
    economy_grill = 11
    fan_plus = 13
    intensive_bake = 14
    combi_grill = 15
    combi_fan_plus = 16
    combi_conventional = 17
    cake_plus = 18
    microwave = 19
    microwave_auto_roast = 20
    microwave_grill = 21
    microwave_fan_plus = 22
    microwave_fan_grill = 23
    conventional_heat = 24
    top_heat = 25
    booster = 27
    fan_grill = 29
    bottom_heat = 31
    moisture_plus_auto_roast = 35, 48
    moisture_plus_fan_plus = 40, 49
    moisture_plus_intensive_bake = 50, 74
    moisture_plus_conventional_heat = 51, 76
    popcorn = 53
    quick_microwave = 54
    airfry = 95
    custom_program_1 = 97
    custom_program_2 = 98
    custom_program_3 = 99
    custom_program_4 = 100
    custom_program_5 = 101
    custom_program_6 = 102
    custom_program_7 = 103
    custom_program_8 = 104
    custom_program_9 = 105
    custom_program_10 = 106
    custom_program_11 = 107
    custom_program_12 = 108
    custom_program_13 = 109
    custom_program_14 = 110
    custom_program_15 = 111
    custom_program_16 = 112
    custom_program_17 = 113
    custom_program_18 = 114
    custom_program_19 = 115
    custom_program_20 = 116
    pyrolytic = 323
    descale = 326
    evaporate_water = 327
    rinse = 333
    shabbat_program = 335
    yom_tov = 336
    hydroclean = 341, 340
    drying = 357, 2028, 2024
    heat_crockery = 358, 2025
    prove_dough = 359, 2023
    low_temperature_cooking = 360
    steam_cooking = 8, 361
    keeping_warm = 362, 2026
    apple_sponge = 364, 2403
    apple_pie = 365, 2404
    sponge_base = 367
    swiss_roll = 368, 2406
    butter_cake = 369, 2408
    marble_cake = 373, 2413
    fruit_streusel_cake = 374, 2414
    madeira_cake = 375, 2415
    chocolate_roll = 2416
    blueberry_muffins = 378, 2420
    cheese_biscuits = 2422
    almond_macaroons = 2423
    walnut_muffins = 379, 2669
    baguettes = 382, 2381
    flat_bread = 383, 2384
    plaited_loaf = 384, 2385
    seeded_loaf = 385, 2387
    white_bread_baking_tin = 386, 2392
    white_bread_on_tray = 387, 2391
    duck = 394, 2946
    duck_stuffed = 2947
    chicken_whole = 396, 2949
    chicken_thighs = 397, 2305
    chicken_pilau = 2307
    ostrich_roast_with_moisture = 2308
    turkey_whole = 401, 2945
    turkey_drumsticks = 402, 2297
    shanghai_duck_breast = 2300
    veal_fillet_roast = 406
    veal_fillet_low_temperature_cooking = 407
    veal_knuckle = 408
    saddle_of_veal_roast = 409
    saddle_of_veal_low_temperature_cooking = 410
    braised_veal = 411
    leg_of_lamb = 415
    saddle_of_lamb_roast = 419
    saddle_of_lamb_low_temperature_cooking = 420
    beef_fillet_roast = 422
    beef_fillet_low_temperature_cooking = 423
    braised_beef = 427
    roast_beef_roast = 428
    roast_beef_low_temperature_cooking = 429
    pork_smoked_ribs_roast = 435
    pork_smoked_ribs_low_temperature_cooking = 436
    ham_roast = 443
    pork_fillet_roast = 449
    pork_fillet_low_temperature_cooking = 450
    saddle_of_venison = 454
    rabbit = 455
    saddle_of_roebuck = 456
    salmon_fillet = 461
    potato_cheese_gratin = 464, 2443
    cheese_and_chive_souffle = 2444
    pasta_bake = 2445
    ham_and_pasta_bake = 2446
    lasagne = 2447
    trout = 486, 2224
    carp = 491, 2233
    salmon_trout = 492, 2241
    springform_tin_15cm = 496
    springform_tin_20cm = 497
    springform_tin_25cm = 498
    fruit_flan_puff_pastry = 499, 2409
    fruit_flan_short_crust_pastry = 500, 2411
    sachertorte = 501
    chocolate_hazlenut_cake_one_large = 502
    chocolate_hazlenut_cake_several_small = 503
    stollen = 504, 2417
    drop_cookies_1_tray = 505, 2670
    drop_cookies_2_trays = 506
    linzer_augen_1_tray = 507
    linzer_augen_2_trays = 508
    almond_macaroons_1_tray = 509
    almond_macaroons_2_trays = 510
    biscuits_short_crust_pastry_1_tray = 512, 2667
    biscuits_short_crust_pastry_2_trays = 513
    vanilla_biscuits_1_tray = 514, 2672
    vanilla_biscuits_2_trays = 515
    choux_buns = 516, 2428
    spelt_bread = 518, 2383
    walnut_bread = 519, 2380
    mixed_rye_bread = 520, 2386
    dark_mixed_grain_bread = 522, 2393
    croissants = 2394
    multigrain_rolls = 525, 2395
    rye_rolls = 526, 2396
    sweet_rolls_yeast_dough = 2397
    sweet_rolls_oil_cheese_dough = 2398
    butter_brioche = 2399
    apple_strudel = 2402
    white_rolls = 527, 2665
    tart_flambe = 528, 2432
    salmon_tart = 2433
    pizza_yeast_dough_baking_tray = 529, 2434
    pizza_yeast_dough_round_baking_tine = 530, 2674
    pizza_oil_cheese_dough_baking_tray = 531, 2436
    pizza_oil_cheese_dough_round_baking_tine = 532, 2675
    quiche_lorraine = 533, 2676
    savoury_flan_puff_pastry = 534, 2439
    savoury_flan_short_crust_pastry = 535, 2440
    chicory_gratin = 2441
    osso_buco = 536
    beef_hash = 539
    pork_with_crackling = 543
    potato_gratin = 550, 2442
    cheese_souffle = 551
    baiser_one_large = 554
    baiser_several_small = 555
    lemon_meringue_pie = 556
    viennese_apple_strudel = 557
    prove_15_min = 621
    prove_30_min = 622
    prove_45_min = 623
    belgian_sponge_cake = 624, 2405
    goose_unstuffed = 625, 2948
    rack_of_lamb_with_vegetables = 634
    yorkshire_pudding = 635, 2352
    meat_loaf = 636
    defrost_meat = 647
    defrost_vegetables = 654
    heating_bakes_gratins = 661
    heating_vegetables = 671
    swiss_farmhouse_bread = 695, 2382
    plaited_swiss_loaf = 696, 2389
    tiger_bread = 697, 2388
    ginger_loaf = 698, 2390
    goose_stuffed = 699
    beef_wellington = 700
    pork_belly = 701
    pikeperch_fillet_with_vegetables = 702
    steam_bake = 99001
    sous_vide = 72
    eco_steam_cooking = 75
    rapid_steam_cooking = 77
    menu_cooking = 330
    reheating_with_steam = 2018
    defrosting_with_steam = 2019
    blanching = 2020
    bottling = 2021
    sterilize_crockery = 2022
    soak = 2027
    reheating_with_microwave = 2029
    defrosting_with_microwave = 2030
    artichokes_small = 2031
    artichokes_medium = 2032
    artichokes_large = 2033
    eggplant_sliced = 2034
    eggplant_diced = 2035
    cauliflower_whole_small = 2036
    cauliflower_whole_medium = 2039
    cauliflower_whole_large = 2042
    cauliflower_florets_small = 2046
    cauliflower_florets_medium = 2048
    cauliflower_florets_large = 2049
    green_beans_whole = 2051
    green_beans_cut = 2052
    yellow_beans_whole = 2053
    yellow_beans_cut = 2054
    broad_beans = 2055
    common_beans = 2056
    runner_beans_whole = 2057
    runner_beans_pieces = 2058
    runner_beans_sliced = 2059
    broccoli_whole_small = 2060
    broccoli_whole_medium = 2061
    broccoli_whole_large = 2062
    broccoli_florets_small = 2064
    broccoli_florets_medium = 2066
    broccoli_florets_large = 2068
    endive_halved = 2069
    endive_quartered = 2070
    endive_strips = 2071
    chinese_cabbage_cut = 2072
    peas = 2073
    fennel_halved = 2074
    fennel_quartered = 2075
    fennel_strips = 2076
    kale_cut = 2077
    potato_wedges = 2078
    potatoes_in_the_skin_waxy_small_steam_cooking = 2080
    potatoes_in_the_skin_waxy_small_rapid_steam_cooking = 2081
    potatoes_in_the_skin_waxy_medium_steam_cooking = 2083
    potatoes_in_the_skin_waxy_medium_rapid_steam_cooking = 2084
    potatoes_in_the_skin_waxy_large_steam_cooking = 2086
    potatoes_in_the_skin_waxy_large_rapid_steam_cooking = 2087
    potatoes_in_the_skin_floury_small = 2088
    potatoes_in_the_skin_floury_medium = 2091
    potatoes_in_the_skin_floury_large = 2094
    potatoes_in_the_skin_mainly_waxy_small = 2097
    potatoes_in_the_skin_mainly_waxy_medium = 2100
    potatoes_in_the_skin_mainly_waxy_large = 2103
    potatoes_waxy_whole_small = 2106
    potatoes_waxy_whole_medium = 2109
    potatoes_waxy_whole_large = 2112
    potatoes_waxy_halved = 2115
    potatoes_waxy_quartered = 2116
    potatoes_waxy_diced = 2117
    potatoes_mainly_waxy_small = 2118
    potatoes_mainly_waxy_medium = 2119
    potatoes_mainly_waxy_large = 2120
    potatoes_mainly_waxy_halved = 2121
    potatoes_mainly_waxy_quartered = 2122
    potatoes_mainly_waxy_diced = 2123
    potatoes_floury_whole_small = 2124
    potatoes_floury_whole_medium = 2125
    potatoes_floury_whole_large = 2126
    potatoes_floury_halved = 2127
    potatoes_floury_quartered = 2128
    potatoes_floury_diced = 2129
    german_turnip_sliced = 2130
    german_turnip_cut_into_batons = 2131
    german_turnip_diced = 2132
    pumpkin_diced = 2133
    corn_on_the_cob = 2134
    mangel_cut = 2135
    bunched_carrots_whole_small = 2136
    bunched_carrots_whole_medium = 2137
    bunched_carrots_whole_large = 2138
    bunched_carrots_halved = 2139
    bunched_carrots_quartered = 2140
    bunched_carrots_diced = 2141
    bunched_carrots_cut_into_batons = 2142
    bunched_carrots_sliced = 2143
    parisian_carrots_small = 2144
    parisian_carrots_medium = 2145
    parisian_carrots_large = 2146
    carrots_whole_small = 2147
    carrots_whole_medium = 2148
    carrots_whole_large = 2149
    carrots_halved = 2150
    carrots_quartered = 2151
    carrots_diced = 2152
    carrots_cut_into_batons = 2153
    carrots_sliced = 2155
    pepper_halved = 2156
    pepper_quartered = 2157
    pepper_strips = 2158
    pepper_diced = 2159
    parsnip_sliced = 2160
    parsnip_diced = 2161
    parsnip_cut_into_batons = 2162
    parsley_root_sliced = 2163
    parsley_root_diced = 2164
    parsley_root_cut_into_batons = 2165
    leek_pieces = 2166
    leek_rings = 2167
    romanesco_whole_small = 2168
    romanesco_whole_medium = 2169
    romanesco_whole_large = 2170
    romanesco_florets_small = 2171
    romanesco_florets_medium = 2172
    romanesco_florets_large = 2173
    brussels_sprout = 2175
    beetroot_whole_small = 2176
    beetroot_whole_medium = 2177
    beetroot_whole_large = 2178
    red_cabbage_cut = 2179
    black_salsify_thin = 2180
    black_salsify_medium = 2181
    black_salsify_thick = 2182
    celery_pieces = 2183
    celery_sliced = 2184
    celeriac_sliced = 2185
    celeriac_cut_into_batons = 2186
    celeriac_diced = 2187
    white_asparagus_thin = 2188
    white_asparagus_medium = 2189
    white_asparagus_thick = 2190
    green_asparagus_thin = 2192
    green_asparagus_medium = 2194
    green_asparagus_thick = 2196
    spinach = 2197
    pointed_cabbage_cut = 2198
    yam_halved = 2199
    yam_quartered = 2200
    yam_strips = 2201
    swede_diced = 2202
    swede_cut_into_batons = 2203
    teltow_turnip_sliced = 2204
    teltow_turnip_diced = 2205
    jerusalem_artichoke_sliced = 2206
    jerusalem_artichoke_diced = 2207
    green_cabbage_cut = 2208
    savoy_cabbage_cut = 2209
    courgette_sliced = 2210
    courgette_diced = 2211
    snow_pea = 2212
    perch_whole = 2214
    perch_fillet_2_cm = 2215
    perch_fillet_3_cm = 2216
    gilt_head_bream_whole = 2217
    gilt_head_bream_fillet = 2220
    codfish_piece = 2221, 2232
    codfish_fillet = 2222, 2231
    pike_fillet = 2225
    pike_piece = 2226
    halibut_fillet_2_cm = 2227
    halibut_fillet_3_cm = 2230
    salmon_fillet_2_cm = 2234
    salmon_fillet_3_cm = 2235
    salmon_steak_2_cm = 2238
    salmon_steak_3_cm = 2239
    salmon_piece = 2240
    iridescent_shark_fillet = 2244
    red_snapper_fillet_2_cm = 2245
    red_snapper_fillet_3_cm = 2248
    redfish_fillet_2_cm = 2249
    redfish_fillet_3_cm = 2250
    redfish_piece = 2251
    char = 2252
    plaice_whole_2_cm = 2253
    plaice_whole_3_cm = 2254
    plaice_whole_4_cm = 2255
    plaice_fillet_1_cm = 2256
    plaice_fillet_2_cm = 2259
    coalfish_fillet_2_cm = 2260
    coalfish_fillet_3_cm = 2261
    coalfish_piece = 2262
    sea_devil_fillet_3_cm = 2263
    sea_devil_fillet_4_cm = 2266
    common_sole_fillet_1_cm = 2267
    common_sole_fillet_2_cm = 2270
    atlantic_catfish_fillet_1_cm = 2271
    atlantic_catfish_fillet_2_cm = 2272
    turbot_fillet_2_cm = 2273
    turbot_fillet_3_cm = 2276
    tuna_steak = 2277
    tuna_fillet_2_cm = 2278
    tuna_fillet_3_cm = 2279
    tilapia_fillet_1_cm = 2280
    tilapia_fillet_2_cm = 2281
    nile_perch_fillet_2_cm = 2282
    nile_perch_fillet_3_cm = 2283
    zander_fillet = 2285
    soup_hen = 2288
    poularde_whole = 2291
    poularde_breast = 2292
    turkey_breast = 2294
    turkey_breast_steam_cooking = 2295
    turkey_breast_roast = 2296
    chicken_tikka_masala_with_rice = 2302
    chicken_breast = 2304
    veal_fillet_whole = 2312
    veal_fillet_medaillons_1_cm = 2313
    veal_fillet_medaillons_2_cm = 2315
    veal_fillet_medaillons_3_cm = 2317
    goulash_soup = 2324
    dutch_hash = 2327
    stuffed_cabbage = 2328
    beef_tenderloin = 2330
    beef_tenderloin_medaillons_1_cm_steam_cooking = 2333
    beef_tenderloin_medaillons_2_cm_steam_cooking = 2334
    beef_tenderloin_medaillons_3_cm_steam_cooking = 2335
    silverside_5_cm = 2339
    silverside_7_5_cm = 2342
    silverside_10_cm = 2345
    meat_for_soup_back_or_top_rib = 2348
    meat_for_soup_leg_steak = 2349
    meat_for_soup_brisket = 2350
    viennese_silverside = 2353
    whole_ham_steam_cooking = 2354
    whole_ham_reheating = 2355
    kasseler_piece = 2359
    kasseler_slice = 2361
    knuckle_of_pork_fresh = 2363
    knuckle_of_pork_cured = 2364
    pork_tenderloin_medaillons_3_cm = 2367
    pork_tenderloin_medaillons_4_cm = 2368
    pork_tenderloin_medaillons_5_cm = 2369
    pumpkin_soup = 2429
    meat_with_rice = 2430
    beef_casserole = 2431
    pumpkin_risotto = 2450
    risotto = 2451
    rice_pudding_steam_cooking = 2453
    rice_pudding_rapid_steam_cooking = 2454
    amaranth = 2461
    bulgur = 2462
    spelt_whole = 2463
    spelt_cracked = 2464
    green_spelt_whole = 2465
    green_spelt_cracked = 2466
    oats_whole = 2467
    oats_cracked = 2468
    millet = 2469
    quinoa = 2470
    polenta_swiss_style_fine_polenta = 2471
    polenta_swiss_style_medium_polenta = 2472
    polenta_swiss_style_coarse_polenta = 2473
    polenta = 2474
    rye_whole = 2475
    rye_cracked = 2476
    wheat_whole = 2477
    wheat_cracked = 2478
    gnocchi_fresh = 2480
    yeast_dumplings_fresh = 2481
    potato_dumplings_raw_boil_in_bag = 2482
    potato_dumplings_raw_deep_frozen = 2483
    potato_dumplings_half_half_boil_in_bag = 2484
    potato_dumplings_half_half_deep_frozen = 2485
    bread_dumplings_boil_in_the_bag = 2486
    bread_dumplings_fresh = 2487
    ravioli_fresh = 2488
    spaetzle_fresh = 2489
    tagliatelli_fresh = 2490
    schupfnudeln_potato_noodels = 2491
    tortellini_fresh = 2492
    red_lentils = 2493
    brown_lentils = 2494
    beluga_lentils = 2495
    green_split_peas = 2496
    yellow_split_peas = 2497
    chick_peas = 2498
    white_beans = 2499
    pinto_beans = 2500
    red_beans = 2501
    black_beans = 2502
    hens_eggs_size_s_soft = 2503
    hens_eggs_size_s_medium = 2504
    hens_eggs_size_s_hard = 2505
    hens_eggs_size_m_soft = 2506
    hens_eggs_size_m_medium = 2507
    hens_eggs_size_m_hard = 2508
    hens_eggs_size_l_soft = 2509
    hens_eggs_size_l_medium = 2510
    hens_eggs_size_l_hard = 2511
    hens_eggs_size_xl_soft = 2512
    hens_eggs_size_xl_medium = 2513
    hens_eggs_size_xl_hard = 2514
    swiss_toffee_cream_100_ml = 2515
    swiss_toffee_cream_150_ml = 2516
    toffee_date_dessert_several_small = 2518
    cheesecake_several_small = 2520
    cheesecake_one_large = 2521
    christmas_pudding_cooking = 2522
    christmas_pudding_heating = 2523
    treacle_sponge_pudding_several_small = 2524
    treacle_sponge_pudding_one_large = 2525
    sweet_cheese_dumplings = 2526
    apples_whole = 2527
    apples_halved = 2528
    apples_quartered = 2529
    apples_sliced = 2530
    apples_diced = 2531
    apricots_halved_steam_cooking = 2532
    apricots_halved_skinning = 2533
    apricots_quartered = 2534
    apricots_wedges = 2535
    pears_halved = 2536
    pears_quartered = 2537
    pears_wedges = 2538
    sweet_cherries = 2539
    sour_cherries = 2540
    pears_to_cook_small_whole = 2541
    pears_to_cook_small_halved = 2542
    pears_to_cook_small_quartered = 2543
    pears_to_cook_medium_whole = 2544
    pears_to_cook_medium_halved = 2545
    pears_to_cook_medium_quartered = 2546
    pears_to_cook_large_whole = 2547
    pears_to_cook_large_halved = 2548
    pears_to_cook_large_quartered = 2549
    mirabelles = 2550
    nectarines_peaches_halved_steam_cooking = 2551
    nectarines_peaches_halved_skinning = 2552
    nectarines_peaches_quartered = 2553
    nectarines_peaches_wedges = 2554
    plums_whole = 2555
    plums_halved = 2556
    cranberries = 2557
    quinces_diced = 2558
    greenage_plums = 2559
    rhubarb_chunks = 2560
    gooseberries = 2561
    mushrooms_whole = 2562
    mushrooms_halved = 2563
    mushrooms_sliced = 2564
    mushrooms_quartered = 2565
    mushrooms_diced = 2566
    cep = 2567
    chanterelle = 2568
    oyster_mushroom_whole = 2569
    oyster_mushroom_strips = 2570
    oyster_mushroom_diced = 2571
    saucisson = 2572
    bruehwurst_sausages = 2573
    bologna_sausage = 2574
    veal_sausages = 2575
    crevettes = 2577
    prawns = 2579
    king_prawns = 2581
    small_shrimps = 2583
    large_shrimps = 2585
    mussels = 2587
    scallops = 2589
    venus_clams = 2591
    goose_barnacles = 2592
    cockles = 2593
    razor_clams_small = 2594
    razor_clams_medium = 2595
    razor_clams_large = 2596
    mussels_in_sauce = 2597
    bottling_soft = 2598
    bottling_medium = 2599
    bottling_hard = 2600
    melt_chocolate = 2601
    dissolve_gelatine = 2602
    sweat_onions = 2603
    cook_bacon = 2604
    heating_damp_flannels = 2605
    decrystallise_honey = 2606
    make_yoghurt = 2607
    toffee_date_dessert_one_large = 2687
    crispy_cooking = 2689
    gentle_cooking = 2690
    crispy_reheating = 2691
    gentle_reheating = 2692
    beef_tenderloin_medaillons_1_cm_low_temperature_cooking = 2694
    beef_tenderloin_medaillons_2_cm_low_temperature_cooking = 2695
    beef_tenderloin_medaillons_3_cm_low_temperature_cooking = 2696
    wild_rice = 3373
    wholegrain_rice = 3376
    parboiled_rice_steam_cooking = 3380
    parboiled_rice_rapid_steam_cooking = 3381
    basmati_rice_steam_cooking = 3382, 3383
    basmati_rice_rapid_steam_cooking = 3384
    jasmine_rice_steam_cooking = 3386
    jasmine_rice_rapid_steam_cooking = 3387
    huanghuanian_steam_cooking = 3389
    huanghuanian_rapid_steam_cooking = 3390
    simiao_steam_cooking = 3392
    simiao_rapid_steam_cooking = 3393
    long_grain_rice_general_steam_cooking = 3394, 3395
    long_grain_rice_general_rapid_steam_cooking = 3396
    chongming_steam_cooking = 3398
    chongming_rapid_steam_cooking = 3399
    wuchang_steam_cooking = 3401
    wuchang_rapid_steam_cooking = 3402
    uonumma_koshihikari_steam_cooking = 3404
    uonumma_koshihikari_rapid_steam_cooking = 3405
    sheyang_steam_cooking = 3407
    sheyang_rapid_steam_cooking = 3408
    round_grain_rice_general_steam_cooking = 3410
    round_grain_rice_general_rapid_steam_cooking = 3411
    seed_bread = 15003


class DishWarmerProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for dish warmers."""

    no_program = 0, -1
    warm_cups_glasses = 1
    warm_dishes_plates = 2
    keep_warm = 3
    slow_roasting = 4


class RobotVacuumCleanerProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for robot vacuum cleaners."""

    no_program = 0, -1
    auto = 1
    spot = 2
    turbo = 3
    silent = 4


class CoffeeSystemProgramId(ProgramId, missing_to_none=True):
    """Program Id codes for coffee systems."""

    no_program = 0, -1

    check_appliance = 17004

    # profile 1
    ristretto = 24000, 24032, 24064, 24096, 24128
    espresso = 24001, 24033, 24065, 24097, 24129
    coffee = 24002, 24034, 24066, 24098, 24130
    long_coffee = 24003, 24035, 24067, 24099, 24131
    cappuccino = 24004, 24036, 24068, 24100, 24132
    cappuccino_italiano = 24005, 24037, 24069, 24101, 24133
    latte_macchiato = 24006, 24038, 24070, 24102, 24134
    espresso_macchiato = 24007, 24039, 24071, 24135
    cafe_au_lait = 24008, 24040, 24072, 24104, 24136
    caffe_latte = 24009, 24041, 24073, 24105, 24137
    caffe_americano = 24010
    long_black = 24011
    flat_white = 24012, 24044, 24076, 24108, 24140
    very_hot_water = 24013, 24045, 24077, 24109, 24141
    hot_water = 24014, 24046, 24078, 24110, 24142
    hot_milk = 24015, 24047, 24079, 24111, 24143
    milk_foam = 24016, 24048, 24080, 24112, 24144
    black_tea = 24017, 24049, 24081, 24113, 24145
    herbal_tea = 24018, 24050, 24082, 24114, 24146
    fruit_tea = 24019, 24051, 24083, 24115, 24147
    green_tea = 24020, 24052, 24084, 24116, 24148
    white_tea = 24021, 24053, 24085, 24117, 24149
    japanese_tea = 24022, 24054, 24086, 24118, 24150, 29054
    chai_latte = 24023
    black_tea_pot = 24024
    herbal_tea_pot = 24025
    fruit_tea_pot = 24026
    green_tea_pot = 24027
    white_tea_pot = 24028
    japanese_tea_pot = 24029
    coffee_pot = 24030, 24400
    # special programs
    barista_assistant = 24407
    # machine settings menu
    appliance_settings = (
        16016,  # display brightness
        16018,  # volume
        16019,  # buttons volume
        16020,  # child lock
        16021,  # water hardness
        16027,  # welcome sound
        16033,  # connection status
        16035,  # remote control
        16037,  # remote update
        24500,  # total dispensed
        24502,  # lights appliance on
        24503,  # lights appliance off
        24504,  # turn off lights after
        24506,  # altitude
        24513,  # performance mode
        24516,  # turn off after
        24537,  # advanced mode
        24542,  # tea timer
        24549,  # total coffee dispensed
        24550,  # total tea dispensed
        24551,  # total ristretto
        24552,  # total cappuccino
        24553,  # total espresso
        24554,  # total coffee
        24555,  # total long coffee
        24556,  # total italian cappuccino
        24557,  # total latte macchiato
        24558,  # total caffe latte
        24560,  # total espresso macchiato
        24562,  # total flat white
        24563,  # total coffee with milk
        24564,  # total black tea
        24565,  # total herbal tea
        24566,  # total fruit tea
        24567,  # total green tea
        24568,  # total white tea
        24569,  # total japanese tea
        24571,  # total milk foam
        24572,  # total hot milk
        24573,  # total hot water
        24574,  # total very hot water
        24575,  # counter to descaling
        24576,  # counter to brewing unit degreasing
        24800,  # maintenance
        24801,  # profiles settings menu
        24813,  # add profile
    )
    appliance_rinse = 24750, 24759, 24773, 24787, 24788
    intermediate_rinsing = 24758
    automatic_maintenance = 24778
    descaling = 24751
    brewing_unit_degrease = 24753
    milk_pipework_rinse = 24754
    milk_pipework_clean = 24789


PROGRAM_IDS: dict[int, type[ProgramId]] = {
    MieleAppliance.WASHING_MACHINE: WashingMachineProgramId,
    MieleAppliance.TUMBLE_DRYER: TumbleDryerProgramId,
    MieleAppliance.DISHWASHER: DishWasherProgramId,
    MieleAppliance.DISH_WARMER: DishWarmerProgramId,
    MieleAppliance.OVEN: OvenProgramId,
    MieleAppliance.OVEN_MICROWAVE: OvenProgramId,
    MieleAppliance.STEAM_OVEN_MK2: OvenProgramId,
    MieleAppliance.STEAM_OVEN: OvenProgramId,
    MieleAppliance.STEAM_OVEN_COMBI: OvenProgramId,
    MieleAppliance.STEAM_OVEN_MICRO: OvenProgramId,
    MieleAppliance.WASHER_DRYER: WashingMachineProgramId,
    MieleAppliance.ROBOT_VACUUM_CLEANER: RobotVacuumCleanerProgramId,
    MieleAppliance.COFFEE_SYSTEM: CoffeeSystemProgramId,
}


class Dop1WasherProgramId(ProgramId):
    """Program IDs specific to older washers and washer-dryers."""

    cottons = 2
    automatic_plus = 6
    express_20 = 7
    trainers = 28
    baby_towelling = 35, 127
    gentle_smoothing = 47
    bed_linen = 61
    towels = 66


class Dop2WasherProgramId(ProgramId):
    """Program IDs specific to newer washers and washer-dryers."""

    drain_only = 19
    spin_only = 20
    pillows_hygiene = 30
    baby_sleep_bags = 32
    towels = 35
    clean_machine_short = 43
    down_duvets = 61
    minimum_iron_hygiene = 70
    soft_toys = 78
    kids_quick_wash = 124
    baby_sensitive = 125
    baby_towels = 128
    toy_building_blocks = 130
    steam_care = 149
    power_steam = 195
    clean_machine_plus = 196
    shirts_blouses = 213
    single_wash = 214
    sneaker_wash = 215
    powerfresh = 217
    pre_ironing_only = 218
    mobile_start = 255


class Dop1DryerProgramId(ProgramId):
    """Program IDs specific to older dryers."""

    automatic_plus = 10
    cottons = 21, 25
    cottons_eco = 26
    minimum_iron = 31
    shirts = 140
    large_pillows = 200
    extra_quiet = 250


class Dop2DryerProgramId(ProgramId):
    """Program IDs specific to newer dryers."""

    pre_ironing = 10, 38
    large_pillows = 20
    basket_program = 23
    steam_care = 24, 43
    extra_quiet = 25
    minimum_iron_hygiene = 40
    warm_air_hygiene = 41
    dry_fresh = 60


class Dop1DishwasherProgramId(ProgramId):
    """Program IDs specific to older dishwashers."""

    quick_wash = 4
    solar_save = 8
    automatic = 9, 33
    quick_wash_40_c = 29
    pasta_paela = 39
    glasses_warm = 44
    eco = 47, 56, 62, 63
    pre_wash = 49
    pot_rests_and_filters = 50
    short = 51
    universal = 52
    intensive = 53
    glasses = 54
    hygiene = 55
    plastics = 57
    cold_pre_wash = 61


class Dop2DishwasherProgramId(ProgramId):
    """Program IDs specific to newer dishwashers."""

    automatic = 8, 41, 222
    short = 26
    universal = 27
    intensive = 28, 43, 225
    glasses = 29
    hygiene = 30
    eco = 31, 34, 35, 220
    plastics = 32
    cold_pre_wash = 33
    eco_care = 40, 221
    rice_special = 42, 224
    quick_intense = 216
    pot_rests_and_filters = 218
    quick_power_wash = 223
    normal = 226


class Dop1OvenProgramId(ProgramId):
    """Heating functions on older ovens."""

    auto_roast = 2, 27
    gentle_bake = 3, 26
    full_grill = 4, 30
    economy_grill = 5, 29
    fan_plus = 6, 7, 14, 17, 31
    intensive_bake = 8, 32
    top_heat = 9, 37
    conventional_heat = 10, 15, 16, 25, 38, 39
    pyrolytic = 11
    bottom_heat = 12, 41
    fan_grill = 13, 40
    moisture_plus = 19, 20, 21, 22, 33, 34, 35, 36
    rotisserie = 23
    convection_bake = 24, 28


class Dop1OvenClass1ProgramId(ProgramId):
    """Heating functions on older class 1 ovens."""

    auto_roast = 2
    full_grill = 3
    economy_grill = 4
    fan_plus = 5, 16
    intensive_bake = 6
    conventional_heat = 7
    pyrolytic = 8
    bottom_heat = 9
    fan_grill = 10, 11
    rapid_heat_up = 12
    convection_bake = 13
    gentle_bake = 14


class Dop1OvenMicrowaveProgramId(ProgramId):
    """Heating functions on older microwave combination ovens."""

    auto_roast = 2
    grill = 3
    fan_plus = 4
    intensive_bake = 5
    conventional_heat = 6, 20
    bottom_heat = 7
    fan_grill = 8
    rapid_heat_up = 9
    microwave_auto_roast = 10, 21
    microwave_grill = 11, 22
    microwave_fan_plus = 12, 23
    microwave_fan_grill = 13, 24
    microwave = 14, 25
    gentle_bake = 15
    quick_microwave = 17
    popcorn = 18
    convection_bake = 19


class Dop1SteamOvenProgramId(ProgramId):
    """Heating functions on older steam ovens."""

    steam_cooking = 1
    keeping_warm = 2
    descale = 3
    cook_fish = 5
    cook_vegetables = 6
    cook_meat = 7
    reheat = 8
    defrost = 9
    prove_dough = 10
    bottling = 11
    blanching = 12
    sterilize_crockery = 13
    sous_vide = 14


class Dop1SteamOvenCombiProgramId(ProgramId):
    """Heating functions on older steam combination ovens."""

    fan_plus = 1, 10
    cake_plus = 2
    conventional_heat = 3, 11
    top_heat = 4
    bottom_heat = 5
    full_grill = 6, 12
    economy_grill = 7
    fan_grill = 8
    intensive_bake = 9
    steam_cooking = 13
    keeping_warm = 14
    descale = 15
    rinse = 16
    gentle_bake = 17
    reheat = 19
    defrost = 20
    prove_dough = 21
    bottling = 22
    blanching = 23
    drying = 24, 28
    pizza = 25
    sterilize_crockery = 26
    soak = 27
    sous_vide = 29
    combination_mode = 61


class Dop1SteamOvenMicroProgramId(ProgramId):
    """Heating functions on older steam ovens with microwave."""

    steam_cooking = 1
    microwave = 2
    keeping_warm = 3
    descale = 4
    cook_fish = 6
    cook_vegetables = 7
    cook_meat = 8
    reheat = 9, 10
    defrost = 11, 12
    quick_microwave = 13
    popcorn = 14
    prove_dough = 15
    sous_vide = 16
    blanching = 17
    sterilize_crockery = 18
    soak = 19
    bottling = 20


class Dop2OvenProgramId(ProgramId):
    """Additional program IDs shared by newer ovens and combination ovens."""

    rinse = 28, 334
    keeping_warm = 32
    fan_plus = 36
    airfry = 37
    microwave_fan_plus_baking = 38
    microwave_fan_plus_roasting = 39
    moisture_plus_fan_bake = 47
    moisture_plus_fan_roast = 52
    large_rotisserie = 78
    small_rotisserie = 79
    rotisserie_fan_plus = 80
    pyrolytic_cancelled = 324, 325
    evaporate_water = 328, 329
    conventional_heat = 331
    bottom_heat = 332
    sabbath_bottom_heat = 337
    yom_tov_bottom_heat = 338
    hydroclean = 342, 343, 344, 345, 346, 347
    belgian_sponge_cake = 366, 1959, 2869, 3208
    ginger_and_plum_pudding = 370, 1613
    lemon_drizzle_loaf = 371, 1615
    orange_and_yoghurt_cake = 372, 1617
    biscuits = 376, 1610, 1958
    almond_macaroons = 377, 1605
    drop_cookies = 380, 1621
    vanilla_biscuits = 381, 1604
    ginger_loaf = 388, 1267, 1568, 1891
    pizza_yeast_dough_glass_tray = 389, 1406
    pizza_yeast_dough_round_baking_tine = 390, 1407, 1428
    pizza_quark_dough_glass_tray = 391, 1685
    pizza_quark_dough_round_baking_tin = 392, 1686
    quiche_lorraine = 393, 1408, 1429
    goose = 395, 1412
    mustard_chicken = 398, 1630, 1683
    chicken_breast_and_aubergine = 400, 1627
    beef_hash = 421, 1450, 1591, 1719, 3178
    fillet_of_beef_roast_rare = 424, 1679
    fillet_of_beef_roast_medium = 425, 1680
    fillet_of_beef_roast_well_done = 426, 1681
    sirloin_joint_roast_rare = 430
    sirloin_joint_roast_medium = 431
    sirloin_joint_roast_well_done = 432
    pork_tenderloin_with_roquefort = 452, 1682
    haunch_of_hare = 453, 1272, 1601
    fish_curry = 457, 1572
    chicory_gratin = 462, 548, 1557, 1723, 2897
    courgette_moussaka = 463, 1562
    lasagne = 465, 617, 1017, 1230, 1558, 3031
    chicken_and_mushroom_pie = 466, 1556
    pasta_bake = 467, 1232, 1560
    paella = 468, 1528, 1559, 1955
    beans_in_thyme_sauce = 469, 1413
    jacket_potatoes = 470, 1409
    carrots_in_chervil_cream = 475, 1414
    rice = 476, 1415
    egg_royale = 478, 1417
    pumpkin_soup = 479, 1419
    minestrone = 480, 1418
    tomato_soup = 481, 1420
    white_cabbage_stew = 482, 1421
    quark_souffle = 483, 1619
    bread_and_butter_pudding = 484, 1622
    fruit_crumble = 485, 1611
    meatballs_in_caper_sauce = 490
    peeled_potatoes = 493, 1410
    unpeeled_potatoes = 494, 1411
    tomato_risotto = 495, 1416
    christmas_ham = 545, 1901
    swedish_potato_gratin = 549
    moussaka = 552, 1231
    shepherds_pie = 553, 1233, 1423
    tarte_tatin = 558
    far_breton = 559
    yeast_dough_prove_for_15_minutes = 560
    yeast_dough_prove_for_30_minutes = 561
    yeast_dough_prove_for_45_minutes = 562
    yoghurt_cake = 563
    savoury_cakes = 564
    french_madeira_cake = 565
    chocolate_cake = 566
    madeleines = 567
    brioche = 568, 1912
    fish_terrine = 569
    french_pizza = 571
    duck_breast = 603, 3013
    sea_bream = 607
    scallops = 610, 2588, 2941
    french_salmon_fillet = 611
    red_mullet = 613
    vegetable_flan = 614
    dauphinois_potatoes = 615
    french_cheese_souffle = 616
    stuffed_tomatoes = 618
    apple_crumble = 619
    clafoutis = 620
    roast_chicken = 626
    french_turkey_drumsticks = 627
    veal_roast = 628
    french_leg_of_lamb = 629
    roast_beef_rare = 630
    roast_beef_medium = 631
    pork_roast = 632
    rabbit_with_mustard = 633
    meat_loaf = 638, 1596, 1720, 1902, 2357, 2850
    defrost_bakes_and_gratins = 639, 1641
    reheat_plated_meals = 676, 1671
    defrost_bread = 678, 1688
    defrost_casserole = 679, 1689
    defrost_fish = 680, 1690
    defrost_meat = 681, 1692
    defrost_poultry = 682, 1693
    defrost_vegetables = 683, 1695
    defrost_fruit = 684, 1691
    defrost_soup = 685, 1694
    reheat_casserole = 687, 1697
    reheat_fish = 688, 1698
    reheat_meat = 689, 1699
    reheat_poultry = 690, 1701
    reheat_vegetables = 691, 1703
    reheat_soup = 692, 1702
    tiger_bread = 694, 1262, 1565, 1885
    seeded_rolls_frozen = 704
    white_rolls_frozen = 705
    lasagne_homemade = 706
    lasagne_frozen = 707
    pork_roast_with_crackling_homemade = 708
    fish_fingers_frozen = 709
    chicken_thighs_homemade = 710
    chicken_homemade = 711
    jacket_potatoes_homemade = 712
    potato_wedges_fresh = 713
    potato_wedges_frozen = 714
    chips_thick = 715
    chips_thin = 716
    chips_steakhouse = 717
    chips_sweet_potato = 718
    chips_crinkle_cut = 719
    oven_vegetables_homemade = 720
    mediterranean_oven_vegetables_homemade = 721
    pizza_baking_tray = 722
    pizza_chilled = 724
    pizza_pre_baked_frozen = 725
    pizza_round_baking_tray = 726
    fruit_streusel_cake_springform = 727
    fruit_streusel_cake_baking_tray = 728
    muffins_with_fruit = 729
    muffins_with_chocolate = 730
    muffins_without_fruit = 731
    part_baked_rolls = 732
    fish_pie_frozen = 733
    pizza_frozen = 734
    pizza_universal_fresh = 936, 1404
    pizza_universal_pre_baked = 937
    apple_pie_homemade = 938
    biscuits_homemade = 940
    baguette_with_herb_butter_chilled = 941
    dutch_meatballs_frozen = 942
    boiled_bratwurst_chilled = 943
    bread_and_butter_pudding_homemade = 944
    brownies_homemade = 945
    austrian_sweet_rolls_homemade = 946
    butternut_squash_homemade = 947
    chicken_nuggets_frozen = 948
    chicken_wings_homemade = 949
    chicory_gratin_homemade = 950
    chocolate_chip_cookies_homemade = 951
    croissants_frozen = 952
    crumble_homemade = 953
    tart_flambe_homemade = 954
    meat_croquettes_frozen = 955
    dutch_frikandel_frozen = 956
    rissoles_homemade = 957
    bacon_homemade = 958
    fruit_pie_large_homemade = 959
    fruit_pie_small_homemade = 960
    meat_loaf_homemade = 961
    potato_rosti_frozen = 962
    crispy_diced_potatoes_homemade = 963
    croquettes_frozen = 964
    salmon_fillet_homemade = 965
    leg_of_lamb_on_the_bone_homemade = 967
    boned_leg_of_lamb_homemade = 968
    lamb_cutlets_homemade = 969
    lime_cheesecake_homemade = 970
    macaroni_cheese_homemade = 971
    marble_cake_homemade = 972
    bearded_mussels_homemade = 973
    fruit_flan_homemade = 974
    stuffed_peppers_homemade = 975
    meat_pie_puff_pastry_frozen = 976
    meat_pie_puff_pastry_homemade = 977
    meat_pie_savoury_large_homemade = 978
    meat_pie_savoury_small_homemade = 979
    plum_pudding_homemade = 980
    turkey_whole_homemade = 981
    turkey_breast_homemade = 982
    turkey_drumsticks_homemade = 983
    roulades_homemade = 984
    pot_roast_homemade = 985
    pork_tenderloin_homemade = 986
    shepherds_pie_homemade = 987
    sunday_roast_homemade = 988
    drop_cookies_homemade = 989
    strudel_savoury_homemade = 990
    strudel_sweet_homemade = 991
    tater_tots_frozen = 992
    cheese_toast_homemade = 993
    vanilla_biscuits_homemade = 994
    savoury_flan_homemade = 995
    yorkshire_pudding = 996, 1455, 1961
    onion_tart = 997
    apple_sponge = 998, 1424, 1606, 2867, 3206
    sponge_base = 999, 1299, 1620, 2407, 2872, 3211
    marble_cake = 1000, 1294, 1616, 2879, 3213
    fruit_streusel_cake = 1001, 1290, 1612, 2882, 3215
    biscuits_short_crust_pastry_1_tray = 1002, 1234
    biscuits_short_crust_pastry_2_trays = 1003, 1235, 2668
    drop_cookies_1_tray = 1004, 1300
    drop_cookies_2_trays = 1005, 1301, 2671
    walnut_muffins = 1006, 1304, 1623
    pizza_yeast_dough_baking_tray = 1007, 1427
    pizza_quark_dough_baking_tray = 1008
    program_1009 = 1009
    fillet_of_beef_rare = 1010
    fillet_of_beef_medium = 1011
    fillet_of_beef_well_done = 1012
    trout = 1013, 1325, 1551, 1575, 2223, 2800, 3058, 3059, 3060
    salmon_fillet = 1014, 1321, 1574, 1897
    salmon_trout = 1015, 1573, 1896, 2242, 2807, 3073
    potato_cheese_gratin = 1016, 1422, 1561
    apple_pie_frozen = 1019
    vegetable_bake_chilled = 1020
    vegetable_bake_homemade = 1021
    potato_bake_chilled = 1022
    potato_bake_homemade = 1023
    potato_gratin_chilled = 1024
    potato_gratin_homemade = 1025
    pasta_bake_chilled = 1026
    pasta_bake_homemade = 1027
    baguette_with_herb_butter_frozen = 1028
    chicken_wings_frozen = 1029
    tart_flambe_chilled = 1030
    tart_flambe_frozen = 1031
    rissoles_chilled = 1032
    fruit_pie_large_frozen = 1033
    fruit_pie_small_frozen = 1034
    stuffed_peppers_frozen = 1035
    meat_pie_savoury_large_frozen = 1036
    meat_pie_savoury_small_frozen = 1037
    strudel_savoury_frozen = 1038
    strudel_sweet_frozen = 1039
    drying = 1225
    cupcakes = 1236
    muffins = 1237
    american_scones = 1238
    savoury_flan_puff_pastry = 1239, 1430
    savoury_flan_short_crust_pastry = 1240, 1431
    idaho_potatoes_au_gratin = 1241
    idaho_potatoes_baked = 1242
    idaho_potatoes_roasted_wedges = 1243
    russet_potatoes_baked = 1244
    sweet_potatoes_roasted_wedges = 1245
    yukon_gold_potatoes_baked = 1246
    broccoli_florets = 1247, 1639, 1911
    brussels_sprouts_halved = 1248, 1640, 1938
    cauliflower_florets = 1249, 1939
    program_1250 = 1250
    pepper_halved = 1251, 1941, 3309
    program_1252 = 1252
    acorn_squash_halved = 1253
    butternut_squash_2_5_cm_pieces = 1254
    pumpkin_diced = 1255, 1783, 2653, 3286, 3287
    spaghetti_squash_halved = 1256, 1943
    program_1257 = 1257
    cheese_souffle = 1258
    plaited_swiss_loaf = 1261, 1884, 2863
    swiss_farmhouse_bread = 1268, 1892
    rabbit = 1273, 1602, 2376
    saddle_of_venison = 1274, 1405
    vanilla_biscuits_1_tray = 1275
    vanilla_biscuits_2_trays = 1276, 2673
    apple_pie = 1279, 1343, 1607, 2868, 3207
    blueberry_muffins = 1280, 1608, 2884, 3217
    butter_cake = 1281, 1609, 2880, 3214
    madeira_cake = 1297, 1618
    stollen = 1302, 2883, 3216
    pheasant = 1316
    branzino = 1318
    halibut = 1319
    red_snapper = 1320, 1537
    salmon_steak = 1322
    salmon_whole = 1323, 1538
    seabass = 1324
    brisket = 1326, 2840
    london_broil = 1327, 1587, 2962
    club_steak = 1328, 1588, 2963
    rib_eye = 1329, 1589, 2965
    fillet_of_beef = 1330
    lamb_cutlets = 1331, 2857
    saddle_of_lamb = 1332
    leg_of_lamb_on_the_bone = 1333
    blade_roast = 1334
    pork_tenderloin = 1338
    veal_cutlets = 1339
    veal_prime_rib = 1340
    veal_roulade = 1341
    veal_fillet_roast = 1342, 1580
    cheesecake_small = 1344
    cake_with_fresh_fruit_pie = 1345
    sponge_cake = 1346
    sweet_potatoes_roasted_whole = 1349
    chicken_thighs = 1352, 1629, 1951
    program_1353 = 1353
    program_1354 = 1354
    cornish_game_hens_whole_stuffed = 1355
    cornish_game_hens_whole_unstuffed = 1356
    quail = 1359
    turkey_whole = 1360, 1634, 1937
    scallops_coquilles_st_jacques = 1363
    scallops_bay = 1364, 1543, 3196
    scallops_sea = 1365, 1545, 3195
    prime_rib = 1370, 2961
    layer_cake_several_layers = 1371
    beef_fajitas_with_mixed_peppers = 1372, 1635, 2935
    chicken_breast_with_vegetables = 1373, 1531, 1636, 2930
    meatballs_and_sausages = 1374, 1532, 2933
    lamb_half_shank = 1390
    salmon_with_vegetables = 1394, 1533, 1638, 2931
    cake_with_fresh_fruit_plain = 1396
    pizza_fresh_crispy_base = 1402, 1435
    pizza_fresh_soft_base = 1403, 1436
    pavlova_one_large = 1425, 1964
    pavlova_several_small = 1426, 1726
    new_potatoes_halved = 1432, 1624, 3002
    sweet_potatoes_wedges = 1433, 1626
    sweet_potatoes_whole = 1434, 1625, 3003
    new_potatoes_roasted_halves = 1437
    carp = 1443, 1571
    sirloin_joint_roast = 1446, 1585, 2967, 3163
    sirloin_joint_low_temperature_cooking = 1447, 1586
    london_broil_roast = 1448
    london_broil_low_temperature_cooking = 1449
    beef_fillet_roast = 1451, 1592, 2960
    beef_fillet_low_temperature_cooking = 1452, 1593
    beef_wellington = 1453, 1718
    braised_beef = 1454, 1594, 2336
    saddle_of_roebuck = 1456, 1603
    saddle_of_lamb_roast = 1457, 1583
    saddle_of_lamb_low_temperature_cooking = 1458, 1584
    leg_of_lamb = 1459, 1582
    pork_tenderloin_roast = 1466, 1597
    pork_tenderloin_low_temperature_cooking = 1467, 1598
    gammon_joint_low_temperature_cooking = 1469, 1600
    braised_veal = 1470, 1576, 2321, 3160
    osso_buco = 1471, 1716
    veal_knuckle = 1472, 1579, 2322, 3161
    loin_of_veal_roast = 1473, 1577
    loin_of_veal_low_temperature_cooking = 1474, 1578
    veal_fillet_low_temperature_cooking = 1475, 1581
    almond_macaroons_1_tray = 1476, 1713
    almond_macaroons_2_trays = 1477, 1714
    chocolate_hazlenut_cake_one_large = 1478, 1709
    chocolate_hazlenut_cake_several_small = 1479, 1710
    springform_tin_15cm = 1480, 1704
    springform_tin_20cm = 1481, 1705
    springform_tin_25cm = 1482, 1960
    fruit_flan_puff_pastry = 1483, 1706, 2870, 3209
    fruit_flan_short_crust_pastry = 1484, 1707, 2871, 3210
    lemon_meringue_pie = 1485, 1727
    linzer_augen_1_tray = 1486, 1711
    linzer_augen_2_trays = 1487, 1712
    sachertorte = 1488, 1708
    viennese_apple_strudel = 1489, 1725
    tart_flambe = 1490
    chicken_whole = 1491, 1631, 1684
    turkey_drumsticks = 1492, 1633
    banana_bread = 1496
    sabbath_bread = 1497
    t_bone = 1501, 1590, 2964
    roast_beef = 1502
    beef_short_ribs = 1503, 2842
    roebuck_prime_rib = 1504
    crown_roast = 1505
    lamb_shanks = 1506, 2371, 2855
    bacon = 1508, 2854
    pork_crown_roast = 1509
    spare_ribs_st_louis = 1510
    apple_pie_plain = 1511
    brownies = 1512
    chocolate_cake_small = 1513
    layer_cake_one_layer = 1514
    pumpkin_pie = 1515
    round_cake_25_cm_round_tin = 1516
    round_cake_several_round_tins = 1517
    apple_turnovers = 1519
    coq_au_vin = 1520, 3021
    turkey_breast_stuffed = 1521, 1935, 3008
    turkey_breast_unstuffed = 1522
    prawns_and_courgettes = 1525, 1950
    lobster_tails = 1526
    crevettes_small = 1529, 3023
    crevettes_medium = 1534, 3024
    crevettes_extra_large = 1535, 3026
    rack_of_lamb = 1536, 2856
    ham = 1539
    duck = 1541, 1632, 3009, 3225
    goose_stuffed = 1542, 1715
    crevettes_large = 1546, 3025
    crevettes_size_xxl = 1547, 3027
    crevettes_size_xxxl = 1548, 3243
    king_crab_legs = 1552
    mussels_and_clams = 1553
    baguettes = 1563, 1882, 3033
    plaited_loaf = 1564, 1883, 3036
    flat_bread = 1566, 1886, 3035
    seeded_loaf = 1567, 1889, 3038
    white_bread_baking_tin = 1569, 1894
    white_bread_on_tray = 1570, 1895
    ham_roast = 1595, 1900, 2365
    gammon_joint_roast = 1599, 1904
    swiss_roll = 1614
    chicken_breast = 1628
    pork_tenderloin_with_vegetables = 1637, 1953, 2932
    heating_bakes_gratins = 1663
    rack_of_lamb_with_vegetables = 1717, 1898
    pork_belly = 1721, 1903
    pikeperch_fillet_with_vegetables = 1722
    potato_gratin = 1724, 2898
    cauliflower_whole_small = 1728, 3258
    cauliflower_whole_medium = 1729, 3259
    cauliflower_whole_large = 1730, 3260
    cauliflower_florets_small = 1731, 2045
    cauliflower_florets_medium = 1732, 2047, 2644
    cauliflower_florets_large = 1733
    green_beans_whole = 1734, 2050, 2645
    green_beans_cut = 1735, 3262
    yellow_beans_whole = 1736, 3263
    yellow_beans_cut = 1737, 3264
    broad_beans = 1738, 3265
    french_beans = 1739, 3266
    runner_beans_whole = 1740, 3267
    runner_beans_pieces = 1741, 3268
    runner_beans_finely_sliced = 1742, 3269
    broccoli_whole_small = 1743, 3270
    broccoli_whole_medium = 1744, 3271
    broccoli_whole_large = 1745, 3272
    broccoli_florets_small = 1746, 2063
    broccoli_florets_medium = 1747, 2065, 2646
    broccoli_florets_large = 1748
    peas = 1749, 2648, 3278
    fennel_halved = 1750, 3279
    fennel_quartered = 1751, 3280
    fennel_strips = 1752, 2649, 3281
    unpeeled_potatoes_firm_small = 1753, 2079, 3412
    unpeeled_potatoes_firm_medium = 1754, 2082, 2650, 3413
    unpeeled_potatoes_firm_large = 1755, 2085, 3414
    potatoes_in_the_skin_floury_small = 1756
    potatoes_in_the_skin_floury_medium = 1757
    potatoes_in_the_skin_floury_large = 1758
    potatoes_in_the_skin_mainly_waxy_small = 1759
    potatoes_in_the_skin_mainly_waxy_medium = 1760
    potatoes_in_the_skin_mainly_waxy_large = 1761
    potatoes_waxy_whole_small = 1762
    potatoes_waxy_whole_medium = 1763
    potatoes_waxy_whole_large = 1764
    potatoes_waxy_halved = 1765
    potatoes_waxy_quartered = 1766, 2651
    potatoes_waxy_diced = 1767
    potatoes_mainly_waxy_small = 1768
    potatoes_mainly_waxy_medium = 1769
    potatoes_mainly_waxy_large = 1770
    potatoes_mainly_waxy_halved = 1771
    potatoes_mainly_waxy_quartered = 1772
    potatoes_mainly_waxy_diced = 1773
    potatoes_floury_whole_small = 1774
    potatoes_floury_whole_medium = 1775
    potatoes_floury_whole_large = 1776
    potatoes_floury_halved = 1777
    potatoes_floury_quartered = 1778
    potatoes_floury_diced = 1779
    german_turnip_sliced = 1780, 3283
    german_turnip_cut_into_batons = 1781, 2652, 3284
    german_turnip_diced = 1782, 3285
    chantenay_carrots_whole_small = 1784, 3291
    chantenay_carrots_whole_medium = 1785, 3292
    chantenay_carrots_whole_large = 1786, 3293
    chantenay_carrots_small_pieces_halved = 1787, 3294
    chantenay_carrots_small_pieces_quartered = 1788, 3295
    chantenay_carrots_small_pieces_diced = 1789, 3296
    chantenay_carrots_small_pieces_batons = 1790, 3297
    chantenay_carrots_small_pieces_sliced = 1791, 3298
    baby_carrots_small = 1792, 3299
    baby_carrots_medium = 1793, 3300
    baby_carrots_large = 1794, 3301
    main_crop_carrots_whole_small = 1795, 3302
    main_crop_carrots_whole_medium = 1796, 3303
    main_crop_carrots_whole_large = 1797, 3304
    carrots_halved = 1798, 3305
    carrots_quartered = 1799, 3306
    carrots_diced = 1800, 2655, 3307
    carrots_batons = 1801, 3308
    carrots_sliced = 1802, 2154
    leek_pieces = 1803, 3319
    leek_rings = 1804, 2657, 3320
    romanesco_whole_small = 1805, 3321
    romanesco_whole_medium = 1806, 3322
    romanesco_whole_large = 1807, 3323
    romanesco_florets_small = 1808, 3324
    romanesco_florets_medium = 1809, 2658, 3325
    romanesco_florets_large = 1810, 3326
    brussels_sprout = 1811, 2659
    beetroot_whole_small = 1812, 3328
    beetroot_whole_medium = 1813, 3329
    beetroot_whole_large = 1814, 3330
    red_cabbage_cut = 1815, 3331
    celery_pieces = 1816, 3335
    celery_sliced = 1817, 3336
    celeriac_sliced = 1818, 3337
    celeriac_cut_into_batons = 1819, 3338
    celeriac_diced = 1820, 3339
    white_asparagus_thin = 1821, 3340
    white_asparagus_medium = 1822, 2660, 3341
    white_asparagus_thick = 1823, 3342
    green_asparagus_thin = 1824, 3343
    green_asparagus_medium = 1825, 2193, 2661
    green_asparagus_thick = 1826, 2195
    spinach = 1827, 2662, 3344
    savoy_cabbage_cut = 1828, 3353
    courgette_sliced = 1829, 3354, 3355
    courgette_diced = 1830, 3356
    sugar_snap_peas = 1831, 2663, 3357
    ling_piece = 1832, 3056
    ling_fillet = 1833, 3057
    codfish_fillet = 1834
    codfish_piece = 1835
    salmon_fillet_steam_cooking_2_cm = 1836
    salmon_fillet_steam_cooking_3_cm = 1837
    salmon_steak_2_cm = 1838
    salmon_steak_3_cm = 1839
    salmon_piece = 1840
    coley_fillet = 1842, 2243
    redfish_fillet_2_cm = 1843, 3078
    redfish_fillet_3_cm = 1844, 3079
    redfish_piece = 1845
    char = 1846, 3080
    plaice_whole_2_cm = 1847
    plaice_whole_3_cm = 1848
    plaice_whole_4_cm = 1849
    plaice_fillet_1_cm = 1850, 2257
    plaice_fillet_2_cm = 1851, 2258
    coalfish_fillet_2_cm = 1852, 3081
    coalfish_fillet_3_cm = 1853, 3082
    coalfish_piece = 1854, 3083
    tilapia_fillet_1_cm = 1855, 3099
    tilapia_fillet_2_cm = 1856, 3100
    nile_perch_fillet_2_cm = 1857, 3101
    nile_perch_fillet_3_cm = 1858, 3102
    zander_fillet = 1859, 2284, 3103, 3104
    poularde_whole = 1860
    poularde_breast = 1861
    turkey_breast = 1862
    chicken_tikka_masala_with_rice = 1863, 3015, 3227
    brown_rice = 1864, 2449, 3232
    rice_pudding = 1865
    parboiled_rice = 1866, 2455, 3236, 3379, 3415
    basmati_rice = 1867, 2458, 3237, 3416
    potato_dumplings_raw_deep_frozen = 1868, 2907, 3201
    potato_dumplings_half_half_boil_in_bag = 1869, 2908, 3202
    potato_dumplings_half_half_deep_frozen = 1870, 2909, 3203
    bread_dumplings_boil_in_the_bag = 1871, 2910
    bread_dumplings_fresh = 1872, 2911
    creme_caramel_100_ml = 1873
    creme_caramel_150_ml = 1874
    soak = 1875
    dark_mixed_grain_bread = 1887
    mixed_rye_bread = 1888, 3037
    spelt_bread = 1890, 3034
    walnut_bread = 1893, 3032
    pork_with_crackling = 1899, 2370
    choux_buns = 1905, 2885, 3218
    goose_unstuffed = 1906
    multigrain_rolls = 1908
    rye_rolls = 1909
    white_rolls = 1910
    ciabatta = 1913
    cinnamon_raisin_bread = 1914
    french_farmers_bread = 1915
    italian_farmers_bread = 1916
    jalapeno_cheese_bread = 1917
    multigrain_bread = 1918
    rolls = 1919
    rye_bread = 1920
    san_francisco_sourdough = 1921
    white_bread = 1922
    wholegrain_bread = 1923
    cod = 1924
    beef_bourguignon = 1925
    cooked_ham = 1927
    pork_chops = 1928
    chicken_breast_halves = 1931
    chicken_escalopes = 1932
    program_1933 = 1933
    program_1934 = 1934
    aubergines_5_cm_pieces = 1940
    summer_squash_5_cm_pieces = 1942
    courgettes_5_cm_pieces = 1944
    pot_roast = 1947
    souffles = 1952
    scallops_with_vegetables = 1954
    oysters_rockefeller = 1956
    croissants = 1957, 3238
    trout_moisture_plus = 1962
    salmon_trout_moisture_plus = 1963
    trout_steam_cooking = 1965, 2801, 3061
    salmon_trout_steam_cooking = 1966, 2806, 3072
    pork_loin_with_side_dishes = 1969, 1972, 3418
    prawns_and_green_beans = 1970, 1971, 3419
    salmon_fillet_moisture_plus = 1973
    pizza_yeast_dough = 1974
    pizza_quark_dough = 1975
    chicken = 1976
    cauliflower_whole_small_steam_cooking = 2037
    cauliflower_whole_small_rapid_steam_cooking = 2038
    cauliflower_whole_medium_steam_cooking = 2040
    cauliflower_whole_medium_rapid_steam_cooking = 2041
    cauliflower_whole_large_steam_cooking = 2043
    cauliflower_whole_large_rapid_steam_cooking = 2044
    unpeeled_potatoes_floury_small_steam_cooking = 2089
    unpeeled_potatoes_floury_small_rapid_steam_cooking = 2090
    unpeeled_potatoes_floury_medium_steam_cooking = 2092
    unpeeled_potatoes_floury_medium_rapid_steam_cooking = 2093
    unpeeled_potatoes_floury_large_steam_cooking = 2095
    unpeeled_potatoes_floury_large_rapid_steam_cooking = 2096
    unpeeled_potatoes_fairly_firm_small_steam_cooking = 2098
    unpeeled_potatoes_fairly_firm_small_rapid_steam_cooking = 2099
    unpeeled_potatoes_fairly_firm_medium_steam_cooking = 2101
    unpeeled_potatoes_fairly_firm_medium_rapid_steam_cooking = 2102
    unpeeled_potatoes_fairly_firm_large_steam_cooking = 2104
    unpeeled_potatoes_fairly_firm_large_rapid_steam_cooking = 2105
    peeled_potatoes_firm_whole_small_steam_cooking = 2107
    peeled_potatoes_firm_whole_small_rapid_steam_cooking = 2108
    peeled_potatoes_firm_whole_medium_steam_cooking = 2110
    peeled_potatoes_firm_whole_medium_rapid_steam_cooking = 2111
    peeled_potatoes_firm_whole_large_steam_cooking = 2113
    peeled_potatoes_firm_whole_large_rapid_steam_cooking = 2114
    gourmet_salmon_fillet = 2213, 3051
    sea_bream_whole = 2218, 3052, 3053
    sea_bream_fillet = 2219, 3054, 3055
    halibut_fillet_2_cm = 2228, 3062, 3063
    halibut_fillet_3_cm = 2229, 3064, 3065
    salmon_en_croute = 2236, 3068
    red_snapper_fillet_2_cm = 2246
    red_snapper_fillet_3_cm = 2247
    sea_devil_fillet_3_cm = 2264, 3084, 3085
    sea_devil_fillet_4_cm = 2265, 3086, 3087
    common_sole_fillet_1_cm = 2268, 3088, 3089
    common_sole_fillet_2_cm = 2269, 2819, 3090
    turbot_fillet_2_cm = 2274, 3092, 3093
    turbot_fillet_3_cm = 2275, 3094, 3095
    boiling_chicken_steam_cooking = 2289
    boiling_chicken_rapid_steam_cooking = 2290
    spice_crusted_chicken = 2303, 3016, 3228
    fillet_of_veal_whole_roast_with_moisture = 2309, 3157
    fillet_of_veal_whole_roast = 2310
    fillet_of_veal_whole_steam_cooking = 2311
    veal_fillet_medaillons_1_cm = 2314
    veal_fillet_medaillons_2_cm = 2316
    veal_fillet_medaillons_3_cm = 2318
    loin_of_veal_piece_roast = 2319, 3158
    loin_of_veal_piece_roast_with_moisture = 2320, 3159
    beef_hash_roast = 2325
    beef_hash_steam_cooking = 2326
    fillet_of_beef_piece_steam_cooking = 2329
    fillet_of_beef_piece_roast_with_moisture = 2331
    fillet_of_beef_piece_roast = 2332
    sirloin_joint_piece_roast_with_moisture = 2337
    sirloin_joint_piece_roast = 2338
    silverside_5_cm_steam_cooking = 2340
    silverside_5_cm_rapid_steam_cooking = 2341
    silverside_7_5_cm_steam_cooking = 2343
    silverside_7_5_cm_rapid_steam_cooking = 2344
    silverside_10_cm_steam_cooking = 2346
    silverside_10_cm_rapid_steam_cooking = 2347
    beef_roulades = 2351, 3164
    gourmet_baby_back_ribs = 2356
    gammon_joint_piece_roast = 2358
    gammon_joint_piece = 2360
    pork_tenderloin_piece = 2366, 3165
    saddle_of_lamb_roast_with_moisture = 2372, 3170
    leg_of_lamb_roast_with_moisture = 2373, 3171
    saddle_of_venison_roast_with_moisture = 2374, 3172
    venison_rump_roast_with_moisture = 2375, 3173
    roebuck_rump_roast_with_moisture = 2377, 3174
    roebuck_saddle_roast_with_moisture = 2378, 3175
    wild_boar_rump_cut_roast_with_moisture = 2379, 3176
    wild_rice = 2448, 3231
    round_grain_rice_pudding = 2452, 3234, 3417
    parboiled_rice_steam_cooking = 2456
    parboiled_rice_rapid_steam_cooking = 2457
    basmati_rice_steam_cooking = 2459
    basmati_rice_rapid_steam_cooking = 2460
    baked_cheese_dumplings = 2479
    kaiserschmarrn = 2517
    crevettes = 2576
    prawns = 2578, 3244, 3245
    king_prawns = 2580
    small_shrimps = 2582
    shrimps = 2584
    bearded_mussels = 2586, 3193, 3194
    venus_mussels = 2590
    chinese_cabbage_cut = 2647, 3277
    corn_on_the_cob = 2654, 3288, 3289
    pepper_strips = 2656, 3311
    gammon_joint_piece_rapid_steam_cooking = 2664
    white_rolls_2_trays = 2666
    wild_rice_steam_cooking = 2677
    wild_rice_rapid_steam_cooking = 2678
    brown_rice_steam_cooking = 2679
    brown_rice_rapid_steam_cooking = 2680
    round_grain_rice_risotto_steam_cooking = 2681
    round_grain_rice_risotto_rapid_steam_cooking = 2682
    fillet_slow_cooked = 2693, 3069
    aubergines_sliced_steam_cooking = 2697, 3256
    aubergines_sliced_roasted = 2698
    aubergines_whole_steam_cooking = 2699
    aubergines_whole_roast = 2700
    aubergines_halved_steam_cooking = 2701
    aubergines_halved_roast = 2702
    cauliflower_florets_large_steam_cooking = 2703, 3261
    cauliflower_florets_large_roast = 2704
    cauliflower_florets_coarsely_chopped = 2705
    purple_cauliflower_whole_small = 2706
    purple_cauliflower_whole_medium = 2707
    purple_cauliflower_whole_large = 2708
    purple_cauliflower_florets_small = 2709
    purple_cauliflower_florets_medium = 2710
    purple_cauliflower_florets_large_steam_cooking = 2711
    purple_cauliflower_florets_large_roast = 2712
    purple_cauliflower_florets_coarsely_chopped = 2713
    broccoli_florets_large_steam_cooking = 2714, 3273
    broccoli_florets_large_roast = 2715
    purple_broccoli_whole_small = 2716
    purple_broccoli_whole_medium = 2717
    purple_broccoli_whole_large = 2718
    purple_broccoli_florets_small = 2719
    purple_broccoli_florets_medium = 2720
    purple_broccoli_florets_large = 2721
    chinese_cabbage_whole = 2722
    gherkins = 2723
    pumpkin_diced_steam_cooking = 2760
    pumpkin_diced_roasted = 2761
    acorn_squash_halved_roasted = 2762
    butternut_squash_2_5_cm_pieces_roasted = 2763
    spaghetti_squash_halved_steam_cooking = 2764
    spaghetti_squash_halved_roasted = 2765
    corn_on_the_cob_steam_cooking = 2766
    corn_on_the_cob_grill = 2767
    chantenay_carrots_small_pieces_julienne = 2768
    carrots_julienne = 2769
    peppers_whole_steam_cooking = 2770
    peppers_whole_roasted = 2771
    peppers_halved_steam_cooking = 2772
    peppers_halved_skinning = 2773
    peppers_halved_roasted = 2774
    brussels_sprouts_whole_steam_cooking = 2775, 3327
    brussels_sprouts_halved_roasted = 2776
    beetroot_quartered_small = 2777
    beetroot_quartered_medium = 2778
    beetroot_quartered_large = 2779
    white_asparagus_thin_steam_cooking = 2780
    white_asparagus_thin_roasted = 2781
    purple_asparagus_thin_steam_cooking = 2782
    purple_asparagus_thin_roasted = 2783
    purple_asparagus_medium = 2784
    purple_asparagus_thick = 2785
    green_asparagus_thin_steam_cooking = 2786
    green_asparagus_thin_roasted = 2787
    tomatoes_whole_skinning = 2789
    white_cabbage_whole = 2790
    courgettes_sliced_steam_cooking = 2791
    courgettes_sliced_roast = 2792
    courgettes_halved_steam_cooking = 2793
    courgettes_halved_roast = 2794
    summer_squash_sliced_steam_cooking = 2795
    summer_squash_sliced_roast = 2796
    summer_squash_halved_steam_cooking = 2797
    summer_squash_halved_roast = 2798
    summer_squash_diced = 2799
    trout_grill = 2802
    cod_fillet_2_cm = 2803
    cod_fillet_3_cm = 2804
    cod_piece_roast = 2805
    salmon_trout_roast = 2808
    mackerel_fillet = 2809
    mackerel_fillet_grill = 2810
    haddock_fillet_2_cm = 2817
    haddock_fillet_3_cm = 2818
    sole_fillet_2_cm_steam_cooking = 2820, 3091
    sole_fillet_2_cm_roast = 2821
    rolled_flank_steak = 2841
    meatballs = 2843
    braising_cuts_back_or_top_rib = 2844
    braising_cuts_pot_roast = 2845
    braising_cuts_beef_short_ribs = 2846
    burger_patties = 2847
    whole_ham_steam_cooking = 2848
    whole_ham_reheating = 2849
    pork_en_croute = 2851
    spare_ribs = 2852
    pulled_pork = 2853
    haunch_of_rabbit = 2858
    saddle_of_wild_boar = 2859
    challah = 2860
    focaccia = 2861
    potato_bread = 2862
    butter_brioche = 2864
    apple_strudel = 2866, 3205
    angel_food_cake = 2873
    bread_pudding = 2874
    chocolate_lava_cake = 2875
    new_york_cheesecake = 2876
    chocolate_cheesecake = 2877
    cheese_biscuits = 2878, 3212
    honey_cake = 2881
    lemon_cake = 2886
    creamed_soup = 2887
    chilli = 2888
    chicken_curry = 2890
    pizza_yeast_dough_1_shelf_level = 2891
    pizza_yeast_dough_2_shelf_levels = 2892
    pizza_quark_dough_1_shelf_level = 2893
    pizza_quark_dough_2_shelf_levels = 2894
    quiche_lorraine_1_shelf_level = 2895, 3220
    quiche_lorraine_2_shelf_levels = 2896
    cheese_and_chive_souffle = 2899
    round_grain_rice_risotto_variations = 2900
    fine_couscous = 2901
    large_pearl_couscous = 2902
    spaghetti_dry = 2903
    penne_dry = 2904
    gnocchi_fresh = 2905
    potato_dumplings_raw_boil_in_bag = 2906, 3200
    ravioli_fresh = 2912
    spaetzle_fresh = 2913
    tagliatelli_fresh = 2914
    tortellini_fresh = 2915
    polenta_fine = 2916, 3140
    polenta_medium = 2917, 3141
    polenta_coarse = 2918, 3142
    oyster_mushrooms_chopped_sliced = 2919
    bratwurst = 2920
    lobster_tail = 2926
    spider_crab_king_crab_legs = 2927
    spider_crab_crab_cakes = 2928
    oysters = 2929, 3199
    lemon_garlic_prawns_green_beans_tomato = 2934
    taro = 2940
    queen_scallops = 2942
    venus_mussels_cockles = 2943, 3197
    venus_mussels_steamer_clams = 2944, 3198
    salmon_piece_2_cm = 2951, 3070
    salmon_piece_3_cm = 2952, 3071
    red_snapper_fillet_steam_cooking = 2953, 3074
    red_snapper_fillet = 2954, 3075
    red_snapper_fillet_roast = 2955
    fillet_of_veal_1_cm = 2956
    fillet_of_veal_2_cm = 2957
    fillet_of_veal_3_cm = 2958
    fillet_of_beef_roast_with_moisture = 2959
    sirloin_joint_roast_with_moisture = 2966, 3162
    yukon_gold_potatoes_not_peeled_small = 2968
    yukon_gold_potatoes_not_peeled_medium = 2969
    yukon_gold_potatoes_not_peeled_large = 2970
    yukon_gold_potatoes_peeled_whole_small = 2971
    yukon_gold_potatoes_peeled_whole_medium = 2972
    yukon_gold_potatoes_peeled_whole_large = 2973
    yukon_gold_potatoes_peeled_pieces_halved = 2974
    yukon_gold_potatoes_peeled_pieces_quartered = 2975
    yukon_gold_potatoes_peeled_pieces_diced = 2976
    russet_potatoes_not_peeled = 2977
    russet_potatoes_peeled_whole = 2978
    russet_potatoes_peeled_pieces_halved = 2979
    russet_potatoes_peeled_pieces_quartered = 2980
    russet_potatoes_peeled_pieces_diced = 2981
    white_potatoes_not_peeled_small = 2982
    white_potatoes_not_peeled_large = 2983
    white_potatoes_peeled_whole_small = 2984
    white_potatoes_peeled_whole_large = 2985
    white_potatoes_peeled_pieces_halved = 2986
    white_potatoes_peeled_pieces_quartered = 2987
    white_potatoes_peeled_pieces_diced = 2988
    idaho_potatoes_not_peeled = 2989
    idaho_potatoes_peeled_whole = 2990
    idaho_potatoes_peeled_pieces_halved = 2991
    idaho_potatoes_peeled_pieces_quartered = 2992
    idaho_potatoes_peeled_pieces_diced = 2993
    red_new_potatoes_not_peeled_small = 2994
    red_new_potatoes_not_peeled_large = 2995
    red_new_potatoes_peeled_whole_small = 2996
    red_new_potatoes_peeled_whole_large = 2997
    red_new_potatoes_peeled_pieces_halved = 2998
    red_new_potatoes_peeled_pieces_quartered = 2999
    red_new_potatoes_peeled_pieces_diced = 3000
    new_potatoes_whole = 3001
    sweet_potatoes_halved = 3004, 3222
    sweet_potatoes_quartered = 3005, 3223
    sweet_potatoes_cut_into_strips = 3006, 3224
    gourmet_turkey = 3007
    duck_stuffed = 3010, 3226
    shanghai_duck_breast = 3011
    shanghai_duck_whole = 3012
    gourmet_chicken = 3014
    chicken_roulade = 3017
    steam_cooking = 3018
    program_3020 = 3020
    ostrich_roast_with_moisture = 3022, 3230
    hens_eggs_size_s_soft = 3039
    hens_eggs_size_s_medium = 3040
    hens_eggs_size_s_hard = 3041
    hens_eggs_size_m_soft = 3042
    hens_eggs_size_m_medium = 3043
    hens_eggs_size_m_hard = 3044
    hens_eggs_size_l_soft = 3045
    hens_eggs_size_l_medium = 3046
    hens_eggs_size_l_hard = 3047
    hens_eggs_size_xl_soft = 3048
    hens_eggs_size_xl_medium = 3049
    hens_eggs_size_xl_hard = 3050
    salmon_fillet_2_cm = 3066
    salmon_fillet_3_cm = 3067
    program_3076 = 3076
    program_3077 = 3077
    tuna_steak = 3096
    tuna_fillet_2_cm = 3097
    tuna_fillet_3_cm = 3098
    apples_whole = 3105
    apples_halved = 3106
    apples_quartered = 3107
    apples_sliced = 3108
    apples_diced = 3109
    apricots_halved_steam_cooking = 3110
    apricots_halved_skinning = 3111
    apricots_quartered = 3112
    apricots_wedges = 3113
    pears_halved = 3114
    pears_quartered = 3115
    pears_wedges = 3116
    sweet_cherries = 3117
    sour_cherries = 3118
    mirabelle_plums = 3119
    nectarines_peaches_halved_steam_cooking = 3120
    nectarines_peaches_skinning = 3121
    nectarines_peaches_quartered = 3122
    nectarines_peaches_wedges = 3123
    plums_whole = 3124
    plums_halved = 3125
    cranberries = 3126
    quinces_diced = 3127
    rhubarb_chunks = 3128
    gooseberries = 3129
    amaranth = 3130
    bulgur = 3131
    spelt_whole = 3132
    spelt_cracked = 3133
    green_spelt_whole = 3134
    green_spelt_cracked = 3135
    oats_whole = 3136
    oats_cracked = 3137
    millet = 3138
    quinoa = 3139
    rye_whole = 3143
    rye_cracked = 3144
    wheat_whole = 3145
    wheat_cracked = 3146
    red_lentils = 3147
    brown_lentils = 3148
    beluga_lentils = 3149
    green_split_peas = 3150
    yellow_split_peas = 3151
    chick_peas = 3152
    haricot_beans = 3153
    pinto_beans = 3154
    kidney_beans = 3155
    black_beans = 3156
    pork_tenderloin_medaillons_3_cm = 3166
    pork_tenderloin_medaillons_4_cm = 3167
    pork_tenderloin_medaillons_5_cm = 3168
    rack_of_lamb_roast_with_moisture = 3169
    saddle_of_wild_boar_roast_with_moisture = 3177
    crispy_cooking = 3179
    gentle_cooking = 3180
    crispy_reheating = 3181
    gentle_reheating = 3182
    mushrooms_whole = 3183
    mushrooms_halved = 3184
    mushrooms_sliced = 3185
    mushrooms_quartered = 3186
    mushrooms_diced = 3187
    porcini_mushrooms = 3188
    chanterelle_mushrooms = 3189
    oyster_mushroom_whole = 3190
    oyster_mushroom_strips = 3191
    oyster_mushroom_diced = 3192
    ravioli_frozen = 3204
    salmon_tart = 3219
    new_potatoes_halved_roasted = 3221
    program_3229 = 3229
    risotto = 3233
    round_grain_rice_sushi = 3235
    sweet_rolls_yeast_dough = 3239
    rolls_sweet_rolls_quark_dough = 3240
    bruehwurst_sausages = 3241
    bologna_sausage = 3242
    melt_chocolate = 3246
    dissolve_gelatine = 3247
    sweat_onions = 3248
    render_fat = 3249
    heating_damp_flannels = 3250
    decrystallise_honey = 3251
    make_yoghurt = 3252
    artichokes_small = 3253
    artichokes_medium = 3254
    artichokes_large = 3255
    eggplant_diced = 3257
    chicory_halved = 3274
    chicory_quartered = 3275
    chicory_cut_into_strips = 3276
    kale_cut = 3282
    chard_chopped = 3290
    pepper_quartered = 3310
    pepper_diced = 3312
    parsnip_sliced = 3313
    parsnip_diced = 3314
    parsnip_cut_into_batons = 3315
    hamburg_parsley_sliced = 3316
    hamburg_parsley_diced = 3317
    hamburg_parsley_batons = 3318
    black_salsify_thin = 3332
    black_salsify_medium = 3333
    black_salsify_thick = 3334
    spring_cabbage_chopped = 3345
    swede_diced = 3346
    swede_cut_into_batons = 3347
    baby_turnips_sliced = 3348
    baby_turnips_diced = 3349
    jerusalem_artichoke_sliced = 3350
    jerusalem_artichoke_diced = 3351
    white_cabbage_chopped = 3352
    jasmine_rice = 3385
    huanghuanian = 3388
    simiao = 3391
    round_grain_rice_chongming = 3397
    round_grain_rice_wuchang = 3400
    round_grain_rice_uonuma_koshihikari = 3403
    round_grain_rice_sheyang = 3406
    round_grain_rice_general = 3409


DOP1_PROGRAM_IDS: dict[int, type[ProgramId]] = {
    MieleAppliance.WASHING_MACHINE: Dop1WasherProgramId,
    MieleAppliance.WASHER_DRYER: Dop1WasherProgramId,
    MieleAppliance.TUMBLE_DRYER: Dop1DryerProgramId,
    MieleAppliance.DISHWASHER: Dop1DishwasherProgramId,
    MieleAppliance.OVEN: Dop1OvenProgramId,
    MieleAppliance.OVEN_MICROWAVE: Dop1OvenMicrowaveProgramId,
    MieleAppliance.STEAM_OVEN: Dop1SteamOvenProgramId,
    MieleAppliance.STEAM_OVEN_COMBI: Dop1SteamOvenCombiProgramId,
    MieleAppliance.STEAM_OVEN_MICRO: Dop1SteamOvenMicroProgramId,
}

DOP2_PROGRAM_IDS: dict[int, type[ProgramId]] = {
    MieleAppliance.WASHING_MACHINE: Dop2WasherProgramId,
    MieleAppliance.WASHER_DRYER: Dop2WasherProgramId,
    MieleAppliance.TUMBLE_DRYER: Dop2DryerProgramId,
    MieleAppliance.DISHWASHER: Dop2DishwasherProgramId,
    MieleAppliance.OVEN: Dop2OvenProgramId,
    MieleAppliance.OVEN_MICROWAVE: Dop2OvenProgramId,
    MieleAppliance.STEAM_OVEN: Dop2OvenProgramId,
    MieleAppliance.STEAM_OVEN_COMBI: Dop2OvenProgramId,
    MieleAppliance.STEAM_OVEN_MICRO: Dop2OvenProgramId,
    MieleAppliance.STEAM_OVEN_MK2: Dop2OvenProgramId,
    MieleAppliance.DIALOG_OVEN: Dop2OvenProgramId,
}

COFFEE_SYSTEM_PROFILE: dict[range, str] = {
    range(24000, 24032): "profile_1",
    range(24032, 24064): "profile_2",
    range(24064, 24096): "profile_3",
    range(24096, 24128): "profile_4",
    range(24128, 24160): "profile_5",
}


class PlatePowerStep(MieleEnum, missing_to_none=True):
    """Plate power settings."""

    plate_step_0 = 0
    plate_step_warming = 110, 220
    plate_step_1 = 1
    plate_step_2 = 2
    plate_step_3 = 3
    plate_step_4 = 4
    plate_step_5 = 5
    plate_step_6 = 6
    plate_step_7 = 7
    plate_step_8 = 8
    plate_step_9 = 9
    plate_step_10 = 10
    plate_step_11 = 11
    plate_step_12 = 12
    plate_step_13 = 13
    plate_step_14 = 14
    plate_step_15 = 15
    plate_step_16 = 16
    plate_step_17 = 17
    plate_step_18 = 18
    plate_step_boost = 117, 118, 218
    plate_step_boost_2 = 217
