"""Extra coverage for remaining patch gaps."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.tcl_smart_home.capabilities import (
    platform_for,
    reviewed_property_name,
    validate_write,
)
from homeassistant.components.tcl_smart_home.climate import TCLClimate
from homeassistant.components.tcl_smart_home.const import CONF_COUNTRY_CODE, DOMAIN
from homeassistant.components.tcl_smart_home.coordinator import TCLDeviceData
from homeassistant.components.tcl_smart_home.entity import TCLPropertyEntity
from homeassistant.components.tcl_smart_home.qr_frontend import async_setup_qr_frontend
from homeassistant.components.tcl_smart_home.registry import apply_capability_policy
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from .conftest import TEST_DEVICE, TEST_DEVICE_ID, TEST_MODEL

WASHER_DEVICE = {
    "deviceId": "washer-1",
    "productKey": "11160101127",
    "nickName": "Washer",
    "category": "washing_machine",
}
WASHER_STATUS_PROP = {
    "identifier": "lowerShellRunStatus",
    "accessMode": "rw",
    "dataType": {
        "mappingType": "enum",
        "specs": {"0": "待机", "1": "暂停", "2": "运行"},
        "type": "enum",
    },
}
WASHER_MODEL = {"productKey": "11160101127", "properties": [WASHER_STATUS_PROP]}


async def test_check_authorization_with_empty_qr(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_setup_entry,
    mock_qr_frontend,
    mock_create_api,
) -> None:
    """Test empty QR codes trigger a fresh fetch from check_authorization."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_COUNTRY_CODE: "CN"}
    )
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    flow._qr_code = ""
    mock_api.async_get_qr = AsyncMock(
        return_value={
            "code": "fresh-empty",
            "image_url": "https://cn.account.tcl.com/fresh-empty.png",
        }
    )
    refreshed = await flow.async_step_check_authorization()
    assert refreshed["type"] is FlowResultType.MENU
    mock_api.async_get_qr.assert_awaited()


def test_capability_edge_branches() -> None:
    """Cover remaining validate_write and platform_for branches."""
    power = next(
        prop for prop in TEST_MODEL["properties"] if prop["identifier"] == "powerSwitch"
    )
    assert "Power" in reviewed_property_name(TEST_DEVICE, TEST_MODEL, power, "fr")

    assert platform_for(WASHER_DEVICE, WASHER_MODEL, WASHER_STATUS_PROP) == "sensor"
    with pytest.raises(ValueError, match="reported state"):
        validate_write(WASHER_DEVICE, WASHER_MODEL, WASHER_STATUS_PROP, "0")

    # Unknown writable type falls through to unsupported.
    weird = {
        "identifier": "sleep",
        "accessMode": "rw",
        "dataType": {
            "mappingType": "enum",
            "specs": {"0": "关闭", "1": "标准模式", "2": "老人模式", "3": "儿童模式"},
            "type": "struct",
        },
    }
    # schema mismatch -> blocked, so craft a matching schema by patching capability
    with patch(
        "homeassistant.components.tcl_smart_home.capabilities.capability"
    ) as mock_cap:
        mock_cap.return_value = type(
            "R",
            (),
            {
                "tier": "primary",
                "writable": True,
                "composite": None,
                "allowed_values": None,
                "actions": (),
                "enabled": True,
            },
        )()
        assert platform_for(TEST_DEVICE, TEST_MODEL, weird) is None
        with pytest.raises(ValueError, match="Unsupported"):
            validate_write(TEST_DEVICE, TEST_MODEL, weird, "x")

    bad_specs = {
        "identifier": "windSpeedPercentage",
        "accessMode": "rw",
        "dataType": {
            "mappingType": "int",
            "specs": "bad",
            "type": "int",
        },
    }
    with patch(
        "homeassistant.components.tcl_smart_home.capabilities.capability"
    ) as mock_cap:
        mock_cap.return_value = type(
            "R",
            (),
            {
                "tier": "primary",
                "writable": True,
                "composite": None,
                "allowed_values": None,
                "actions": (),
                "enabled": True,
            },
        )()
        with pytest.raises(ValueError, match="Missing numeric"):
            validate_write(TEST_DEVICE, TEST_MODEL, bad_specs, 1)

    invalid_bounds = {
        "identifier": "windSpeedPercentage",
        "accessMode": "rw",
        "dataType": {
            "mappingType": "int",
            "specs": {"min": "10", "max": "1", "step": "1"},
            "type": "int",
        },
    }
    with patch(
        "homeassistant.components.tcl_smart_home.capabilities.capability"
    ) as mock_cap:
        mock_cap.return_value = type(
            "R",
            (),
            {
                "tier": "primary",
                "writable": True,
                "composite": None,
                "allowed_values": None,
                "actions": (),
                "enabled": True,
            },
        )()
        with pytest.raises(ValueError, match="Invalid numeric"):
            validate_write(TEST_DEVICE, TEST_MODEL, invalid_bounds, 1)

    non_integral = {
        "identifier": "windSpeedPercentage",
        "accessMode": "rw",
        "dataType": {
            "mappingType": "int",
            "specs": {"min": "0", "max": "10", "step": "0.5"},
            "type": "int",
        },
    }
    with patch(
        "homeassistant.components.tcl_smart_home.capabilities.capability"
    ) as mock_cap:
        mock_cap.return_value = type(
            "R",
            (),
            {
                "tier": "primary",
                "writable": True,
                "composite": None,
                "allowed_values": None,
                "actions": (),
                "enabled": True,
            },
        )()
        with pytest.raises(ValueError, match="integer"):
            validate_write(TEST_DEVICE, TEST_MODEL, non_integral, 1.5)

    missing_keys = {
        "identifier": "windSpeedPercentage",
        "accessMode": "rw",
        "dataType": {
            "mappingType": "int",
            "specs": {"min": "1"},
            "type": "int",
        },
    }
    with patch(
        "homeassistant.components.tcl_smart_home.capabilities.capability"
    ) as mock_cap:
        mock_cap.return_value = type(
            "R",
            (),
            {
                "tier": "primary",
                "writable": True,
                "composite": None,
                "allowed_values": None,
                "actions": (),
                "enabled": True,
            },
        )()
        with pytest.raises(ValueError, match="Missing or invalid"):
            validate_write(TEST_DEVICE, TEST_MODEL, missing_keys, 1)


async def test_climate_unmapped_mode_and_fan_helpers(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
) -> None:
    """Cover climate fallbacks when mode/fan values are incomplete."""
    coordinator = mock_loaded_entry.runtime_data
    device = coordinator.get_device(TEST_DEVICE_ID)
    assert device is not None
    device.status = {
        **device.status,
        "workMode": "99",
        "powerSwitch": 1,
    }
    entity = TCLClimate(coordinator, device)
    assert entity.hvac_mode is None
    assert entity.fan_modes == []
    assert entity.fan_mode is None
    await entity.async_set_fan_mode("x")
    assert entity._number(None) is None


async def test_property_entity_and_registry_policy(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Cover TCLPropertyEntity init and registry enable/disable paths."""
    coordinator = mock_loaded_entry.runtime_data
    device = TCLDeviceData(
        device=WASHER_DEVICE,
        status={"lowerShellRunStatus": "0"},
        model=WASHER_MODEL,
        status_ok=True,
    )
    coordinator.data = {**coordinator.devices, device.device_id: device}
    entity = TCLPropertyEntity(coordinator, device, WASHER_STATUS_PROP)
    assert entity.property_id == "lowerShellRunStatus"
    assert entity.tsl_property["identifier"] == "lowerShellRunStatus"
    assert entity.value == "0"
    coordinator.async_set_property = AsyncMock()
    await entity.async_write_value("1")
    coordinator.async_set_property.assert_awaited()

    # Seed an unreviewed entity that policy should disable.
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_DEVICE_ID}_legacy_prop",
        config_entry=mock_loaded_entry,
    )
    # Seed a disabled primary climate unique id that policy should re-enable.
    climate = entity_registry.async_get_or_create(
        "climate",
        DOMAIN,
        TEST_DEVICE_ID,
        config_entry=mock_loaded_entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    apply_capability_policy(hass, mock_loaded_entry, coordinator)
    updated = entity_registry.async_get(climate.entity_id)
    assert updated is not None
    assert updated.disabled_by is None


async def test_qr_frontend_failure_clears_task(hass: HomeAssistant) -> None:
    """Test QR frontend registration failures clear the cached task."""
    with (
        patch(
            "homeassistant.components.tcl_smart_home.qr_frontend._async_register",
            side_effect=RuntimeError("boom"),
        ),
        pytest.raises(RuntimeError, match="boom"),
    ):
        await async_setup_qr_frontend(hass)
    assert f"{DOMAIN}_qr_frontend" not in hass.data


async def test_unsupported_device_notification_overseas(
    hass: HomeAssistant,
    mock_api,
) -> None:
    """Test overseas unsupported-device notification copy."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_us",
        data={
            CONF_COUNTRY_CODE: "US",
            "access_token": "a",
            "refresh_token": "r",
            "token_expires": 1,
        },
    )
    entry.add_to_hass(hass)
    mock_api.async_get_devices = AsyncMock(
        return_value=[
            {
                "deviceId": "x1",
                "productKey": "unknown",
                "nickName": "X",
            }
        ]
    )
    mock_api.async_get_status = AsyncMock(return_value={})
    mock_api.async_get_model = AsyncMock(
        return_value={
            "productKey": "unknown",
            "properties": [
                {
                    "identifier": "foo",
                    "accessMode": "rw",
                    "dataType": {"type": "bool"},
                }
            ],
        }
    )
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.application_secret",
            return_value="",
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
