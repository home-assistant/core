"""Alexa Devices tests const."""

from datetime import UTC, datetime

from aioamazondevices.const.devices import (
    DEVICE_TYPE_AQM,
    DEVICE_TYPE_GLOW,
    DEVICE_TYPE_THERMOSTAT,
)
from aioamazondevices.const.schedules import (
    NOTIFICATION_ALARM,
    NOTIFICATION_REMINDER,
    NOTIFICATION_TIMER,
    TIMER_STATUS_PAUSED,
    TIMER_STATUS_RUNNING,
)
from aioamazondevices.structures import (
    AmazonDevice,
    AmazonDeviceFeature,
    AmazonDeviceSensor,
    AmazonSchedule,
    AmazonTimer,
    AmazonVocalRecord,
)

TEST_CODE = "023123"
TEST_PASSWORD = "fake_password"
TEST_USERNAME = "fake_email@gmail.com"
TEST_USER_ID = "amzn1.account.fake_user_id"

TEST_DEVICE_1_SN = "echo_test_serial_number"
TEST_DEVICE_1_ID = "echo_test_device_id"
TEST_DEVICE_1 = AmazonDevice(
    account_name="Echo Test",
    capabilities=["AUDIO_PLAYER", "MICROPHONE", "ALEXA_DEVICE_REBOOT"],
    device_family="mine",
    device_type="echo",
    primary_display_category="ALEXA_VOICE_ENABLED",
    household_device=False,
    device_owner_customer_id="amazon_ower_id",
    device_cluster_members={TEST_DEVICE_1_SN: TEST_DEVICE_1_ID},
    parent_clusters={},
    online=True,
    serial_number=TEST_DEVICE_1_SN,
    manufacturer="Test manufacturer",
    model="Test model",
    hardware_version="1.0",
    software_version="echo_test_software_version",
    entity_id="11111111-2222-3333-4444-555555555555",
    endpoint_id="G1234567890123456789012345678A",
    notifications_supported=True,
    media_player_supported=True,
    communication_settings={
        "announcements": "ON",
        "communications": "ON",
        "dropin": "All",
    },
    voice_control_supported=True,
    network_info=None,
    features={
        "temperatureSensor": {
            "1": AmazonDeviceFeature(
                properties=["temperature"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"temperature": "temperature"},
            )
        },
        "motionSensor": {
            "2": AmazonDeviceFeature(
                properties=["detectionState"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"detectionState": "detectionState"},
            )
        },
    },
    unsupported_features={
        "toggle": {
            "11": AmazonDeviceFeature(
                properties=["toggleState"],
                supported_operations=["turnOn", "turnOff"],
                supported_modes=[],
                friendly_name="Enable LED Indicator",
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={
                    "__typename": "ToggleConfiguration",
                    "friendlyName": {"value": {"text": "Enable LED Indicator"}},
                },
                sensor_keys={},
            )
        },
    },
)

TEST_NOTIFICATIONS: dict[str, dict[str, AmazonSchedule]] = {
    TEST_DEVICE_1_SN: {
        NOTIFICATION_ALARM: AmazonSchedule(
            type=NOTIFICATION_ALARM,
            status="ON",
            label="Morning Alarm",
            next_occurrence=datetime(2023, 10, 1, 7, 0, 0, tzinfo=UTC),
        ),
        NOTIFICATION_REMINDER: AmazonSchedule(
            type=NOTIFICATION_REMINDER,
            status="ON",
            label="Take out the trash",
            next_occurrence=None,
        ),
        NOTIFICATION_TIMER: AmazonSchedule(
            type=NOTIFICATION_TIMER,
            status="OFF",
            label="",
            next_occurrence=None,
        ),
    },
}

TEST_TIMER_RUNNING_ID = "timer_running_id"
TEST_TIMER_PAUSED_ID = "timer_paused_id"
TEST_TIMERS: dict[str, list[AmazonTimer]] = {
    TEST_DEVICE_1_SN: [
        AmazonTimer(
            id=TEST_TIMER_RUNNING_ID,
            status=TIMER_STATUS_RUNNING,
            label="Pasta",
            original_duration=600,
            created_at=datetime(2023, 10, 1, 7, 0, 0, tzinfo=UTC),
            finishes_at=datetime(2023, 10, 1, 7, 10, 0, tzinfo=UTC),
            remaining_duration=None,
        ),
        AmazonTimer(
            id=TEST_TIMER_PAUSED_ID,
            status=TIMER_STATUS_PAUSED,
            label=None,
            original_duration=300,
            created_at=datetime(2023, 10, 1, 7, 1, 0, tzinfo=UTC),
            finishes_at=None,
            remaining_duration=120,
        ),
    ],
}

TEST_DEVICE_2_SN = "echo_test_2_serial_number"
TEST_DEVICE_2 = AmazonDevice(
    account_name="Echo Test 2",
    capabilities=["AUDIO_PLAYER", "MICROPHONE", "ALEXA_DEVICE_REBOOT"],
    device_family="mine",
    device_type="echo",
    primary_display_category="ALEXA_VOICE_ENABLED",
    household_device=True,
    device_owner_customer_id="amazon_ower_id",
    device_cluster_members={TEST_DEVICE_2_SN: "echo_test_2_device_id"},
    parent_clusters={},
    online=True,
    serial_number=TEST_DEVICE_2_SN,
    manufacturer="Test manufacturer 2",
    model="Test model 2",
    hardware_version="2.0",
    software_version="echo_test_2_software_version",
    entity_id="11111111-2222-3333-4444-555555555555",
    endpoint_id="G1234567890123456789012345678A",
    notifications_supported=False,
    media_player_supported=False,
    communication_settings={},
    voice_control_supported=True,
    network_info=None,
    features={
        "temperatureSensor": {
            "1": AmazonDeviceFeature(
                properties=["temperature"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"temperature": "temperature"},
            )
        }
    },
    unsupported_features={},
)

TEST_DEVICE_AQM_SN = "aqm_test_serial_number"
TEST_DEVICE_AQM = AmazonDevice(
    account_name="Air Quality Monitor Test",
    # Air Quality Monitors are discovered via a separate GraphQL endpoint and
    # never expose voice, media or notification capabilities.
    capabilities=[],
    device_family="AIR_QUALITY_MONITOR",
    device_type=DEVICE_TYPE_AQM,
    primary_display_category="AIR_QUALITY_MONITOR",
    household_device=False,
    device_owner_customer_id="amazon_ower_id",
    device_cluster_members={TEST_DEVICE_AQM_SN: DEVICE_TYPE_AQM},
    parent_clusters=[],
    online=True,
    serial_number=TEST_DEVICE_AQM_SN,
    manufacturer="Amazon",
    model="Air Quality Monitor",
    hardware_version=None,
    software_version="aqm_test_software_version",
    entity_id="66666666-7777-8888-9999-000000000000",
    endpoint_id="G1234567890123456789012345678C",
    notifications_supported=False,
    media_player_supported=False,
    communication_settings={},
    voice_control_supported=False,
    network_info=None,
    features={
        "toggle": {
            "11": AmazonDeviceFeature(
                properties=["toggleState"],
                supported_operations=["turnOn", "turnOff"],
                supported_modes=[],
                friendly_name="Enable LED Indicator",
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={
                    "__typename": "ToggleConfiguration",
                    "friendlyName": {"value": {"text": "Enable LED Indicator"}},
                },
                sensor_keys={"toggleState": "aqm_led"},
            )
        },
        "range": {
            "4": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "Humidity"},
            ),
            "5": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "VOC"},
            ),
            "6": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "PM25"},
            ),
            "7": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "PM10"},
            ),
            "8": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "CO"},
            ),
            "9": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "Air Quality"},
            ),
        },
    },
    unsupported_features={},
)

TEST_DEVICE_GLOW_SN = "glow_test_serial_number"
TEST_DEVICE_GLOW = AmazonDevice(
    account_name="Echo Glow Test",
    capabilities=[],
    device_family="LIGHT",
    device_type=DEVICE_TYPE_GLOW,
    primary_display_category="LIGHT",
    household_device=False,
    device_owner_customer_id="amazon_ower_id",
    device_cluster_members={TEST_DEVICE_GLOW_SN: DEVICE_TYPE_GLOW},
    parent_clusters=[],
    online=True,
    serial_number=TEST_DEVICE_GLOW_SN,
    manufacturer="Amazon",
    model="Echo Glow",
    hardware_version=None,
    software_version="glow_test_software_version",
    entity_id="12121212-3434-5656-7878-909090909090",
    endpoint_id="G1234567890123456789012345678D",
    notifications_supported=False,
    media_player_supported=False,
    communication_settings={},
    voice_control_supported=False,
    network_info=None,
    features={
        "power": {
            "": AmazonDeviceFeature(
                properties=["powerState"],
                supported_operations=["turnOn", "turnOff"],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"powerState": "Power"},
            )
        },
        "brightness": {
            "": AmazonDeviceFeature(
                properties=["brightness"],
                supported_operations=["setBrightness", "adjustBrightness"],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"brightness": "Brightness"},
            )
        },
        "color": {
            "": AmazonDeviceFeature(
                properties=["color"],
                supported_operations=["setColor"],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"color": "Color"},
            )
        },
        "mode": {
            "1": AmazonDeviceFeature(
                properties=["mode"],
                supported_operations=["setMode"],
                supported_modes=["4", "1"],
                friendly_name="Mode",
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={
                    "__typename": "ModeConfiguration",
                    "friendlyName": {"value": {"text": "Mode"}},
                    "order": "UNORDERED",
                    "modeOptions": [
                        {
                            "value": "4",
                            "modeResources": {
                                "friendlyName": {"value": {"text": "Campfire"}}
                            },
                        },
                        {
                            "value": "1",
                            "modeResources": {
                                "friendlyName": {"value": {"text": "Solid Color"}}
                            },
                        },
                    ],
                },
                sensor_keys={"mode": "Mode"},
            )
        },
    },
    unsupported_features={},
)

TEST_DEVICE_THERMOSTAT_SN = "thermostat_test_serial_number"
TEST_DEVICE_THERMOSTAT = AmazonDevice(
    account_name="Thermostat Test",
    capabilities=[],
    device_family="THERMOSTAT",
    device_type=DEVICE_TYPE_THERMOSTAT,
    primary_display_category="THERMOSTAT",
    household_device=False,
    device_owner_customer_id="amazon_ower_id",
    device_cluster_members={TEST_DEVICE_THERMOSTAT_SN: DEVICE_TYPE_THERMOSTAT},
    parent_clusters=[],
    online=True,
    serial_number=TEST_DEVICE_THERMOSTAT_SN,
    manufacturer="Amazon",
    model="Smart Thermostat",
    hardware_version=None,
    software_version="thermostat_test_software_version",
    entity_id="13131313-2424-3535-4646-575757575757",
    endpoint_id="G1234567890123456789012345678E",
    notifications_supported=False,
    media_player_supported=False,
    communication_settings={},
    voice_control_supported=False,
    network_info=None,
    features={
        "temperatureSensor": {
            "": AmazonDeviceFeature(
                properties=["temperature"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"temperature": "temperature"},
            )
        },
        "thermostat": {
            "": AmazonDeviceFeature(
                properties=[
                    "upperSetpoint",
                    "targetSetpoint",
                    "lowerSetpoint",
                    "thermostatMode",
                ],
                supported_operations=["setThermostatMode", "setTargetSetpoint"],
                supported_modes={
                    "HEAT": "HEAT",
                    "COOL": "COOL",
                    "AUTO": "AUTO",
                    "OFF": "OFF",
                },
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={
                    "__typename": "ThermostatConfiguration",
                    "supportedModes": ["HEAT", "COOL", "AUTO", "OFF"],
                },
                sensor_keys={
                    "upperSetpoint": "upperSetpoint",
                    "targetSetpoint": "targetSetpoint",
                    "lowerSetpoint": "lowerSetpoint",
                    "thermostatMode": "thermostatMode",
                },
            )
        },
        "mode": {
            "5": AmazonDeviceFeature(
                properties=["mode"],
                supported_operations=["setMode"],
                supported_modes={"1": "On", "2": "Auto", "3": "Circulate"},
                friendly_name="Fan Mode",
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={
                    "__typename": "ModeConfiguration",
                    "friendlyName": {"value": {"text": "Fan Mode"}},
                    "order": "UNORDERED",
                    "modeOptions": [
                        {
                            "value": "1",
                            "modeResources": {
                                "friendlyName": {"value": {"text": "On"}}
                            },
                        },
                        {
                            "value": "2",
                            "modeResources": {
                                "friendlyName": {"value": {"text": "Auto"}}
                            },
                        },
                        {
                            "value": "3",
                            "modeResources": {
                                "friendlyName": {"value": {"text": "Circulate"}}
                            },
                        },
                    ],
                },
                sensor_keys={"mode": "thermostat_fan_mode"},
            )
        },
        "thermostatConfiguration": {
            "": AmazonDeviceFeature(
                properties=["allowedTemperatureRange"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"allowedTemperatureRange": "allowedTemperatureRange"},
            )
        },
        "hvac": {
            "": AmazonDeviceFeature(
                properties=["coolerStage", "primaryHeaterStage", "fanStage"],
                supported_operations=[],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={
                    "coolerStage": "coolerStage",
                    "primaryHeaterStage": "primaryHeaterStage",
                    "fanStage": "fanStage",
                },
            )
        },
        "range": {
            "2": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=["setRangeValue"],
                supported_modes=[],
                friendly_name=None,
                minimum_value=1,
                maximum_value=5,
                precision=1,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "amz_them_active_brightness"},
            ),
            "3": AmazonDeviceFeature(
                properties=["rangeValue"],
                supported_operations=["setRangeValue"],
                supported_modes=[],
                friendly_name=None,
                minimum_value=1,
                maximum_value=5,
                precision=1,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"rangeValue": "amz_therm_inactive_brightness"},
            ),
        },
    },
    unsupported_features={},
)

TEST_DEVICE_PLUG_SN = "plug_test_serial_number"
TEST_DEVICE_PLUG = AmazonDevice(
    account_name="Smart Plug Test",
    capabilities=[],
    device_family="Endpoint Only",
    device_type="ANH27KST2WA2G",
    primary_display_category="SMARTPLUG",
    household_device=False,
    device_owner_customer_id="amazon_ower_id",
    device_cluster_members={TEST_DEVICE_PLUG_SN: None},
    parent_clusters=[],
    online=True,
    serial_number=TEST_DEVICE_PLUG_SN,
    manufacturer="Amazon",
    model="Alexa Smart Plug",
    hardware_version=None,
    software_version="plug_test_software_version",
    entity_id="13131313-2424-3535-4646-575757575757",
    endpoint_id="G1234567890123456789012345678E",
    notifications_supported=False,
    media_player_supported=False,
    communication_settings={},
    voice_control_supported=False,
    network_info=None,
    features={
        "power": {
            "": AmazonDeviceFeature(
                properties=["powerState"],
                supported_operations=["turnOn", "turnOff"],
                supported_modes=[],
                friendly_name=None,
                minimum_value=None,
                maximum_value=None,
                precision=None,
                unit_of_measure=None,
                raw_configuration={},
                sensor_keys={"powerState": "plug_power"},
            )
        },
    },
    unsupported_features={},
)

TEST_DEVICE_1_SENSORS: dict[str, AmazonDeviceSensor] = {
    "dnd": AmazonDeviceSensor(
        name="dnd",
        value=False,
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="dnd",
        property_name="dnd",
        instance="",
    ),
    "temperature": AmazonDeviceSensor(
        name="temperature",
        value="22.5",
        error=False,
        error_msg=None,
        error_type=None,
        scale="CELSIUS",
        feature_name="temperatureSensor",
        property_name="temperature",
        instance="1",
    ),
    "detectionState": AmazonDeviceSensor(
        name="detectionState",
        value="DETECTED",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="motionSensor",
        property_name="detectionState",
        instance="2",
    ),
}

TEST_DEVICE_2_SENSORS: dict[str, AmazonDeviceSensor] = {
    "temperature": AmazonDeviceSensor(
        name="temperature",
        value="22.5",
        error=False,
        error_msg=None,
        error_type=None,
        scale="CELSIUS",
        feature_name="temperatureSensor",
        property_name="temperature",
        instance="1",
    )
}

TEST_DEVICE_AQM_SENSORS: dict[str, AmazonDeviceSensor] = {
    "Humidity": AmazonDeviceSensor(
        name="Humidity",
        value="45",
        error=False,
        error_msg=None,
        error_type=None,
        scale="%",
        feature_name="range",
        property_name="rangeValue",
        instance="4",
    ),
    "VOC": AmazonDeviceSensor(
        name="VOC",
        value="120",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="range",
        property_name="rangeValue",
        instance="5",
    ),
    "PM25": AmazonDeviceSensor(
        name="PM25",
        value="8",
        error=False,
        error_msg=None,
        error_type=None,
        scale="MicroGramsPerCubicMeter",
        feature_name="range",
        property_name="rangeValue",
        instance="6",
    ),
    "PM10": AmazonDeviceSensor(
        name="PM10",
        value="12",
        error=False,
        error_msg=None,
        error_type=None,
        scale="MicroGramsPerCubicMeter",
        feature_name="range",
        property_name="rangeValue",
        instance="7",
    ),
    "CO": AmazonDeviceSensor(
        name="CO",
        value="0.5",
        error=False,
        error_msg=None,
        error_type=None,
        scale="ppm",
        feature_name="range",
        property_name="rangeValue",
        instance="8",
    ),
    "Air Quality": AmazonDeviceSensor(
        name="Air Quality",
        value="42",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="range",
        property_name="rangeValue",
        instance="9",
    ),
    "aqm_led": AmazonDeviceSensor(
        name="aqm_led",
        value="ON",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="toggle",
        property_name="toggleState",
        instance="11",
    ),
}

TEST_DEVICE_GLOW_SENSORS: dict[str, AmazonDeviceSensor] = {
    "Power": AmazonDeviceSensor(
        name="Power",
        value="ON",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="power",
        property_name="powerState",
        instance="",
    ),
    "Brightness": AmazonDeviceSensor(
        name="Brightness",
        value=30,
        error=False,
        error_msg=None,
        error_type=None,
        scale="%",
        feature_name="brightness",
        property_name="brightness",
        instance="",
    ),
    "Color": AmazonDeviceSensor(
        name="Color",
        value={"hue": 120.0, "saturation": 0.5, "brightness": 1.0},
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="color",
        property_name="color",
        instance="",
    ),
    "Mode": AmazonDeviceSensor(
        name="Mode",
        value="4",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="mode",
        property_name="mode",
        instance="1",
    ),
}

TEST_DEVICE_PLUG_SENSORS: dict[str, AmazonDeviceSensor] = {
    "plug_power": AmazonDeviceSensor(
        name="plug_power",
        value="ON",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="power",
        property_name="powerState",
        instance="",
    ),
}

TEST_DEVICE_THERMOSTAT_SENSORS: dict[str, AmazonDeviceSensor] = {
    "temperature": AmazonDeviceSensor(
        name="temperature",
        value=72.0,
        error=False,
        error_msg=None,
        error_type=None,
        scale="FAHRENHEIT",
        feature_name="temperatureSensor",
        property_name="temperature",
        instance="",
    ),
    "upperSetpoint": AmazonDeviceSensor(
        name="upperSetpoint",
        value=72.0,
        error=False,
        error_msg=None,
        error_type=None,
        scale="FAHRENHEIT",
        feature_name="thermostat",
        property_name="upperSetpoint",
        instance="",
    ),
    "targetSetpoint": AmazonDeviceSensor(
        name="targetSetpoint",
        value=62.0,
        error=False,
        error_msg=None,
        error_type=None,
        scale="FAHRENHEIT",
        feature_name="thermostat",
        property_name="targetSetpoint",
        instance="",
    ),
    "lowerSetpoint": AmazonDeviceSensor(
        name="lowerSetpoint",
        value=65.0,
        error=False,
        error_msg=None,
        error_type=None,
        scale="FAHRENHEIT",
        feature_name="thermostat",
        property_name="lowerSetpoint",
        instance="",
    ),
    "thermostatMode": AmazonDeviceSensor(
        name="thermostatMode",
        value="AUTO",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="thermostat",
        property_name="thermostatMode",
        instance="",
    ),
    "allowedTemperatureRange": AmazonDeviceSensor(
        name="allowedTemperatureRange",
        value={
            "heating": {
                "minimum": {"value": 40.0, "scale": "FAHRENHEIT"},
                "maximum": {"value": 87.0, "scale": "FAHRENHEIT"},
            },
            "cooling": {
                "minimum": {"value": 43.0, "scale": "FAHRENHEIT"},
                "maximum": {"value": 90.0, "scale": "FAHRENHEIT"},
            },
        },
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="thermostatConfiguration",
        property_name="allowedTemperatureRange",
        instance="",
    ),
    "thermostat_fan_mode": AmazonDeviceSensor(
        name="thermostat_fan_mode",
        value="2",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="mode",
        property_name="mode",
        instance="5",
    ),
    "coolerStage": AmazonDeviceSensor(
        name="coolerStage",
        value="OFF",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="hvac",
        property_name="coolerStage",
        instance="",
    ),
    "primaryHeaterStage": AmazonDeviceSensor(
        name="primaryHeaterStage",
        value="OFF",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="hvac",
        property_name="primaryHeaterStage",
        instance="",
    ),
    "fanStage": AmazonDeviceSensor(
        name="fanStage",
        value="OFF",
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="hvac",
        property_name="fanStage",
        instance="",
    ),
    "amz_them_active_brightness": AmazonDeviceSensor(
        name="amz_them_active_brightness",
        value=4,
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="range",
        property_name="rangeValue",
        instance="2",
    ),
    "amz_therm_inactive_brightness": AmazonDeviceSensor(
        name="amz_therm_inactive_brightness",
        value=1,
        error=False,
        error_msg=None,
        error_type=None,
        scale=None,
        feature_name="range",
        property_name="rangeValue",
        instance="3",
    ),
}

TEST_VOCAL_RECORD_INITIAL = AmazonVocalRecord(
    timestamp=1000,
    history_type="WAKE_WORD_UTTERANCE",
    intent="PlayMusicIntent",
    title="Play some music",
    sub_title="Echo Test",
    person_first_name="John",
    person_type="CHILD",
)

TEST_VOCAL_RECORD_EVENT = AmazonVocalRecord(
    timestamp=1234567890,
    history_type="WAKE_WORD_UTTERANCE",
    intent="PlayMusicIntent",
    title="Play some music",
    sub_title="Echo Test",
    person_first_name="Jane",
    person_type="ADULT",
)
