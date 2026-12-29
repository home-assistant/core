"""Tests for Shelly select platform."""

from copy import deepcopy
from typing import Any
from unittest.mock import Mock

from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.shelly.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry

from . import (
    init_integration,
    inject_rpc_device_event,
    mutate_rpc_device_status,
    patch_platforms,
    register_device,
    register_entity,
)
from .conftest import MOCK_LEDSTRIP_STATUS_AURORA, MOCK_LEDSTRIP_STATUS_RAINBOW

LEDSTRIP_ENTITY_ID = f"{SELECT_DOMAIN}.test_name_effect_palette"


@pytest.fixture(autouse=True)
def fixture_platforms():
    """Limit platforms under test."""
    with patch_platforms([Platform.SELECT]):
        yield


@pytest.mark.parametrize(
    ("name", "entity_id", "value", "expected_state"),
    [
        ("Virtual enum", "select.test_name_virtual_enum", "option 1", "Title 1"),
        (None, "select.test_name_enum_203", None, STATE_UNKNOWN),
    ],
)
async def test_rpc_device_virtual_enum(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    name: str | None,
    entity_id: str,
    value: str | None,
    expected_state: str,
) -> None:
    """Test a virtual enum for RPC device."""
    config = deepcopy(mock_rpc_device.config)
    config["enum:203"] = {
        "name": name,
        "options": ["option 1", "option 2", "option 3"],
        "meta": {
            "ui": {
                "view": "dropdown",
                "titles": {"option 1": "Title 1", "option 2": None},
            }
        },
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["enum:203"] = {"value": value}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state.state == expected_state
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "Title 1",
        "option 2",
        "option 3",
    ]

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-enum:203-enum_generic"

    monkeypatch.setitem(mock_rpc_device.status["enum:203"], "value", "option 2")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == "option 2"

    monkeypatch.setitem(mock_rpc_device.status["enum:203"], "value", "option 1")
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: "Title 1",
        },
        blocking=True,
    )
    # 'Title 1' corresponds to 'option 1'
    mock_rpc_device.enum_set.assert_called_once_with(203, "option 1")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == "Title 1"


@pytest.mark.usefixtures("disable_async_remove_shelly_rpc_entities")
async def test_rpc_remove_virtual_enum_when_mode_label(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test virtual enum removal when mode changes to label."""
    config = deepcopy(mock_rpc_device.config)
    config["enum:200"] = {
        "name": None,
        "options": ["one", "two"],
        "meta": {
            "ui": {"view": "label", "titles": {"one": "Title 1", "two": "Title 2"}}
        },
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["enum:200"] = {"value": "one"}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    config_entry = await init_integration(hass, 3, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    entity_id = register_entity(
        hass,
        SELECT_DOMAIN,
        "test_name_enum_200",
        "enum:200-enum_generic",
        config_entry,
        device_id=device_entry.id,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None


async def test_rpc_remove_virtual_enum_when_orphaned(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    device_registry: DeviceRegistry,
    mock_rpc_device: Mock,
) -> None:
    """Test virtual enum removal from device configuration."""
    config_entry = await init_integration(hass, 3, skip_setup=True)
    device_entry = register_device(device_registry, config_entry)
    entity_id = register_entity(
        hass,
        SELECT_DOMAIN,
        "test_name_enum_200",
        "enum:200-enum_generic",
        config_entry,
        device_id=device_entry.id,
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while calling action"
            " for select.test_name_enum_203 of Test name",
        ),
        (
            RpcCallError(999),
            "RPC call error occurred while calling action"
            " for select.test_name_enum_203 of Test name",
        ),
    ],
)
async def test_select_set_exc(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
    error: str,
) -> None:
    """Test select setting with exception."""
    config = deepcopy(mock_rpc_device.config)
    config["enum:203"] = {
        "name": None,
        "options": ["option 1", "option 2", "option 3"],
        "meta": {
            "ui": {
                "view": "dropdown",
                "titles": {"option 1": "Title 1", "option 2": None},
            }
        },
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["enum:203"] = {"value": "option 1"}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    await init_integration(hass, 3)

    mock_rpc_device.enum_set.side_effect = exception

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: f"{SELECT_DOMAIN}.test_name_enum_203",
                SelectServiceArgument.OPTION: "option 2",
            },
            blocking=True,
        )


async def test_select_set_reauth_error(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test select setting with authentication error."""
    config = deepcopy(mock_rpc_device.config)
    config["enum:203"] = {
        "name": None,
        "options": ["option 1", "option 2", "option 3"],
        "meta": {
            "ui": {
                "view": "dropdown",
                "titles": {"option 1": "Title 1", "option 2": None},
            }
        },
    }
    monkeypatch.setattr(mock_rpc_device, "config", config)

    status = deepcopy(mock_rpc_device.status)
    status["enum:203"] = {"value": "option 1"}
    monkeypatch.setattr(mock_rpc_device, "status", status)

    entry = await init_integration(hass, 3)

    mock_rpc_device.enum_set.side_effect = InvalidAuthError

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: f"{SELECT_DOMAIN}.test_name_enum_203",
            SelectServiceArgument.OPTION: "option 2",
        },
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_rpc_cury_mode_select(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test Cury Mode select entity."""
    entity_id = f"{SELECT_DOMAIN}.test_name_mode"
    status = {"cury:0": {"id": 0, "mode": "hall"}}
    monkeypatch.setattr(mock_rpc_device, "status", status)
    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state.state == "hall"
    assert state.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        "hall",
        "bedroom",
        "living_room",
        "lavatory_room",
        "none",
        "reception",
        "workplace",
    ]
    assert state.attributes.get(EntityStateAttribute.FRIENDLY_NAME) == "Test name Mode"

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-cury:0-cury_mode"
    assert entry.translation_key == "cury_mode"

    monkeypatch.setitem(mock_rpc_device.status["cury:0"], "mode", "living_room")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == "living_room"

    monkeypatch.setitem(mock_rpc_device.status["cury:0"], "mode", "reception")
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: "reception",
        },
        blocking=True,
    )

    mock_rpc_device.cury_set_mode.assert_called_once_with(0, "reception")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == "reception"

    monkeypatch.setitem(mock_rpc_device.status["cury:0"], "mode", None)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == "none"


async def test_rpc_ledstrip_palette_select(
    hass: HomeAssistant,
    mock_ledstrip_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC LED strip effect palette select."""
    monkeypatch.setitem(
        mock_ledstrip_rpc_device.status, "ledstrip:0", MOCK_LEDSTRIP_STATUS_AURORA
    )

    await init_integration(hass, 4)

    state = hass.states.get(LEDSTRIP_ENTITY_ID)
    assert state == snapshot(name=f"{LEDSTRIP_ENTITY_ID}-state")

    entry = entity_registry.async_get(LEDSTRIP_ENTITY_ID)
    assert entry == snapshot(name=f"{LEDSTRIP_ENTITY_ID}-entry")

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: LEDSTRIP_ENTITY_ID,
            SelectServiceArgument.OPTION: "fire",
        },
        blocking=True,
    )
    mock_ledstrip_rpc_device.ledstrip_set.assert_called_once_with(
        0, {"palette": "fire"}
    )

    mutate_rpc_device_status(
        monkeypatch, mock_ledstrip_rpc_device, "ledstrip:0", "palette", "fire"
    )
    mock_ledstrip_rpc_device.mock_update()

    assert (state := hass.states.get(LEDSTRIP_ENTITY_ID))
    assert state.state == "fire"


@pytest.mark.parametrize(
    ("ledstrip_status", "expected_state"),
    [
        (MOCK_LEDSTRIP_STATUS_AURORA, "ocean"),
        (MOCK_LEDSTRIP_STATUS_RAINBOW, STATE_UNAVAILABLE),
    ],
)
async def test_rpc_ledstrip_palette_select_availability(
    hass: HomeAssistant,
    mock_ledstrip_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    ledstrip_status: dict[str, Any],
    expected_state: str,
) -> None:
    """Test RPC LED strip palette select availability depends on the effect."""
    monkeypatch.setitem(mock_ledstrip_rpc_device.status, "ledstrip:0", ledstrip_status)

    await init_integration(hass, 4)

    assert (state := hass.states.get(LEDSTRIP_ENTITY_ID))
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("component", "set_method"),
    [
        ("plugpm_ui", "plugpm_ui_setconfig"),
        ("plugs_ui", "plugs_ui_setconfig"),
        ("powerstrip_ui", "powerstrip_ui_setconfig"),
    ],
)
async def test_rpc_ui_led_mode_select(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    monkeypatch: pytest.MonkeyPatch,
    component: str,
    set_method: str,
) -> None:
    """Test RPC plug/power strip LED mode select."""
    entity_id = f"{SELECT_DOMAIN}.test_name_led_mode"
    monkeypatch.setitem(mock_rpc_device.status, component, {})
    monkeypatch.setitem(mock_rpc_device.config, component, {"leds": {"mode": "off"}})
    await init_integration(hass, 3)

    assert (state := hass.states.get(entity_id))
    assert state == snapshot(name=f"{entity_id}-state")

    assert (entry := entity_registry.async_get(entity_id))
    assert entry == snapshot(name=f"{entity_id}-entry")

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: "switch",
        },
        blocking=True,
    )
    getattr(mock_rpc_device, set_method).assert_called_once_with(
        {"leds": {"mode": "switch"}}
    )

    # The device reports the change with an event, the new config is then fetched
    def _update_component_config(key: str) -> set[str]:
        mock_rpc_device.config[key]["leds"].update(mode="switch")
        return {"leds"}

    mock_rpc_device.update_component_config.side_effect = _update_component_config
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "component": component,
                    "event": "config_changed",
                    "restart_required": False,
                    "ts": 1668522399.2,
                    "cfg_rev": 16,
                },
            ],
            "ts": 1668522399.2,
        },
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == "switch"
