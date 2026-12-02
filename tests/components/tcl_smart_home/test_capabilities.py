"""Test fail-closed capability helpers."""

import pytest

from homeassistant.components.tcl_smart_home.capabilities import (
    BLOCKED,
    Capability,
    capability,
    climate_property,
    has_climate,
    platform_for,
    profile_kind,
    reviewed_property_name,
    schema_signature,
    validate_write,
)
from homeassistant.components.tcl_smart_home.credentials import application_secret

from .conftest import TEST_DEVICE, TEST_MODEL

SLEEP_PROP = {
    "identifier": "sleep",
    "accessMode": "rw",
    "dataType": {
        "mappingType": "enum",
        "specs": {"0": "关闭", "1": "标准模式", "2": "老人模式", "3": "儿童模式"},
        "type": "enum",
    },
}
WIND_PERCENT = {
    "identifier": "windSpeedPercentage",
    "accessMode": "rw",
    "dataType": {
        "mappingType": "int",
        "specs": {
            "max": "100",
            "min": "1",
            "step": "1",
            "unit": "%",
            "unitName": "百分比",
        },
        "type": "int",
    },
}
AUTO_FAN = {
    "identifier": "windSpeedAutoSwitch",
    "accessMode": "rw",
    "dataType": {
        "mappingType": "bool",
        "specs": {"0": "手动", "1": "自动"},
        "type": "bool",
    },
}


def test_application_secret_routes() -> None:
    """Test domestic secret is only returned for CN."""
    assert application_secret("CN")
    assert application_secret("US") == ""


def test_profile_and_climate_helpers() -> None:
    """Test reviewed climate discovery helpers."""
    assert profile_kind(TEST_DEVICE) == "air_conditioner"
    assert has_climate(TEST_DEVICE, TEST_MODEL)
    assert climate_property(TEST_DEVICE, TEST_MODEL, "power") is not None
    assert climate_property(TEST_DEVICE, TEST_MODEL, "fan") is None
    power = TEST_MODEL["properties"][0]
    assert "电源" in reviewed_property_name(
        TEST_DEVICE, TEST_MODEL, power, "zh-Hans"
    )
    assert "Power" in reviewed_property_name(TEST_DEVICE, TEST_MODEL, power, "en")
    assert schema_signature(power)["accessMode"] == "rw"
    assert Capability(tier="blocked").enabled is False


def test_capability_enabled_and_blocked() -> None:
    """Test primary rules and unknown properties stay blocked."""
    power = next(
        prop
        for prop in TEST_MODEL["properties"]
        if prop["identifier"] == "powerSwitch"
    )
    rule = capability(TEST_DEVICE, TEST_MODEL, power)
    assert rule.enabled
    assert rule.writable
    assert capability(TEST_DEVICE, TEST_MODEL, {"identifier": "unknownThing"}) is BLOCKED
    mutated = {
        **power,
        "dataType": {"type": "bool", "mappingType": "bool", "specs": {}},
    }
    assert capability(TEST_DEVICE, TEST_MODEL, mutated) is BLOCKED


def test_platform_for_variants() -> None:
    """Test platform mapping for reviewed composites and standalone controls."""
    power = next(
        prop
        for prop in TEST_MODEL["properties"]
        if prop["identifier"] == "powerSwitch"
    )
    current = next(
        prop
        for prop in TEST_MODEL["properties"]
        if prop["identifier"] == "currentTemperature"
    )
    assert platform_for(TEST_DEVICE, TEST_MODEL, power) is None
    assert platform_for(TEST_DEVICE, TEST_MODEL, current) is None
    assert platform_for(TEST_DEVICE, TEST_MODEL, SLEEP_PROP) == "select"
    assert platform_for(TEST_DEVICE, TEST_MODEL, WIND_PERCENT) == "number"
    assert platform_for(TEST_DEVICE, TEST_MODEL, AUTO_FAN) == "switch"


def test_validate_write_bool_enum_number() -> None:
    """Test write validation for bool, enum and numeric properties."""
    power = next(
        prop
        for prop in TEST_MODEL["properties"]
        if prop["identifier"] == "powerSwitch"
    )
    mode = next(
        prop for prop in TEST_MODEL["properties"] if prop["identifier"] == "workMode"
    )
    target = next(
        prop
        for prop in TEST_MODEL["properties"]
        if prop["identifier"] == "targetTemperature"
    )
    current = next(
        prop
        for prop in TEST_MODEL["properties"]
        if prop["identifier"] == "currentTemperature"
    )

    assert validate_write(TEST_DEVICE, TEST_MODEL, power, True) == 1
    assert validate_write(TEST_DEVICE, TEST_MODEL, power, 0) == 0
    with pytest.raises(ValueError, match="boolean"):
        validate_write(TEST_DEVICE, TEST_MODEL, power, 2)
    with pytest.raises(ValueError, match="not approved"):
        validate_write(TEST_DEVICE, TEST_MODEL, current, 20)

    assert validate_write(TEST_DEVICE, TEST_MODEL, mode, "1") is not None
    with pytest.raises(ValueError, match="enum code"):
        validate_write(TEST_DEVICE, TEST_MODEL, mode, {"bad": True})
    with pytest.raises(ValueError, match="Unknown enum"):
        validate_write(TEST_DEVICE, TEST_MODEL, mode, "99")

    assert validate_write(TEST_DEVICE, TEST_MODEL, target, 24.0) == 24.0
    assert validate_write(TEST_DEVICE, TEST_MODEL, WIND_PERCENT, 50) == 50
    with pytest.raises(ValueError, match="finite"):
        validate_write(TEST_DEVICE, TEST_MODEL, target, float("nan"))
    with pytest.raises(ValueError, match="outside"):
        validate_write(TEST_DEVICE, TEST_MODEL, target, 99)
    with pytest.raises(ValueError, match="integer"):
        validate_write(TEST_DEVICE, TEST_MODEL, WIND_PERCENT, 1.5)


def test_refrigerator_and_washer_read_fallbacks() -> None:
    """Test temporary scalar readings for unreviewed fridge/washer models."""
    fridge = {
        "deviceId": "fridge-1",
        "productKey": "unknown-fridge",
        "category": "refrigerator",
    }
    fridge_prop = {
        "identifier": "fridgeTemperature",
        "accessMode": "r",
        "dataType": {
            "type": "double",
            "specs": {"unit": "°C", "min": "0", "max": "10", "step": "1"},
        },
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "homeassistant.components.tcl_smart_home.capabilities.is_refrigerator",
            lambda device: True,
        )
        mp.setattr(
            "homeassistant.components.tcl_smart_home.capabilities.is_washing_machine",
            lambda device: False,
        )
        rule = capability(fridge, {"productKey": "unknown-fridge"}, fridge_prop)
        assert rule == Capability("primary")
        assert (
            platform_for(fridge, {"productKey": "unknown-fridge"}, fridge_prop)
            == "sensor"
        )

    washer = {
        "deviceId": "washer-1",
        "productKey": "unknown-washer",
        "category": "washing_machine",
    }
    remain = {
        "identifier": "remainingTime",
        "accessMode": "r",
        "dataType": {"type": "int", "specs": {"unit": "min"}},
    }
    status = {
        "identifier": "runStatus",
        "accessMode": "r",
        "dataType": {
            "type": "enum",
            "mappingType": "enum",
            "specs": {"1": "running", "2": "idle"},
        },
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "homeassistant.components.tcl_smart_home.capabilities.is_refrigerator",
            lambda device: False,
        )
        mp.setattr(
            "homeassistant.components.tcl_smart_home.capabilities.is_washing_machine",
            lambda device: True,
        )
        assert capability(washer, {"productKey": "unknown-washer"}, remain).enabled
        assert capability(washer, {"productKey": "unknown-washer"}, status).enabled
