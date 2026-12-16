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
    # special programs
    coffee_pot = 24400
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

    towels = 35
    down_duvets = 61
    minimum_iron_hygiene = 70
    steam_care = 149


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

    large_pillows = 20
    basket_program = 23
    steam_care = 24, 43
    extra_quiet = 25
    gentle_smoothing = 38
    minimum_iron_hygiene = 40
    warm_air_hygiene = 41
    dry_fresh = 60


class Dop1DishwasherProgramId(ProgramId):
    """Program IDs specific to older dishwashers."""

    solar_save = 8
    automatic = 9, 33
    glasses_warm = 44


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
