"""The tests for the Input number component."""

from collections.abc import Awaitable, Callable
from enum import StrEnum
from types import ModuleType
from typing import Any
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockUser,
    import_and_test_deprecated_constant_enum,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import input_number
from homeassistant.components.input_number import DOMAIN
from homeassistant.components.input_number.const import (
    InputNumberEntityStateAttribute,
    InputNumberService,
    InputNumberServiceArgument,
)
from homeassistant.const import CONF_NAME, EntityStateAttribute, TargetKey
from homeassistant.core import Context, CoreState, HomeAssistant, State
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


@pytest.fixture
def storage_setup(hass: HomeAssistant, hass_storage: dict[str, Any]):
    """Storage setup."""

    async def _storage(items=None, config=None):
        if items is None:
            hass_storage[DOMAIN] = {
                "key": DOMAIN,
                "version": 1,
                "data": {
                    "items": [
                        {
                            "id": "from_storage",
                            "initial": 10,
                            "name": "from storage",
                            "max": 100,
                            "min": 0,
                            "step": 1,
                            "mode": "slider",
                        }
                    ]
                },
            }
        else:
            hass_storage[DOMAIN] = {
                "key": DOMAIN,
                "version": 1,
                "data": {"items": items},
            }
        if config is None:
            config = {DOMAIN: {}}
        return await async_setup_component(hass, DOMAIN, config)

    return _storage


async def set_value(hass: HomeAssistant, entity_id: str, value: str) -> None:
    """Set input_number to value.

    This is a legacy helper method. Do not use it for new tests.
    """
    await hass.services.async_call(
        DOMAIN,
        InputNumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, InputNumberServiceArgument.VALUE: value},
        blocking=True,
    )


async def increment(hass: HomeAssistant, entity_id: str) -> None:
    """Increment value of entity.

    This is a legacy helper method. Do not use it for new tests.
    """
    await hass.services.async_call(
        DOMAIN,
        InputNumberService.INCREMENT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )


async def decrement(hass: HomeAssistant, entity_id: str) -> None:
    """Decrement value of entity.

    This is a legacy helper method. Do not use it for new tests.
    """
    await hass.services.async_call(
        DOMAIN,
        InputNumberService.DECREMENT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )


@pytest.mark.parametrize(
    "invalid_config",
    [
        None,
        {"name with space": None},
        {"test_1": {"min": 50, "max": 50}},
        {"test_1": {"min": 0, "max": 10, "initial": 11}},
        {"test_1": {"min": 0, "max": 10, "device_class": "invalid"}},
        {
            "test_1": {
                "min": 0,
                "max": 10,
                "device_class": "temperature",
                "unit_of_measurement": "hPa",
            }
        },
        {"test_1": {"min": 0, "max": 10, "device_class": "temperature"}},
        {
            "test_1": {
                "min": 0,
                "max": 10,
                "device_class": "aqi",
                "unit_of_measurement": "°C",
            }
        },
    ],
)
async def test_config(hass: HomeAssistant, invalid_config) -> None:
    """Test config."""

    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: invalid_config})


async def test_set_value(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    """Test set_value method."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_1": {"initial": 50, "min": 0, "max": 100}}}
    )
    entity_id = "input_number.test_1"

    state = hass.states.get(entity_id)
    assert float(state.state) == 50

    await set_value(hass, entity_id, "30.4")

    state = hass.states.get(entity_id)
    assert float(state.state) == 30.4

    await set_value(hass, entity_id, "70")

    state = hass.states.get(entity_id)
    assert float(state.state) == 70

    with pytest.raises(probatio.Invalid) as excinfo:
        await set_value(hass, entity_id, "110")

    assert "Invalid value for input_number.test_1: 110.0 (range 0.0 - 100.0)" in str(
        excinfo.value
    )

    state = hass.states.get(entity_id)
    assert float(state.state) == 70


async def test_increment(hass: HomeAssistant) -> None:
    """Test increment method."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_2": {"initial": 50, "min": 0, "max": 51}}}
    )
    entity_id = "input_number.test_2"

    state = hass.states.get(entity_id)
    assert float(state.state) == 50

    await increment(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 51

    await increment(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 51


async def test_rounding(hass: HomeAssistant) -> None:
    """Test increment introducing floating point error is rounded."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"test_2": {"initial": 2.4, "min": 0, "max": 51, "step": 1.2}}},
    )
    entity_id = "input_number.test_2"
    assert 2.4 + 1.2 != 3.6

    state = hass.states.get(entity_id)
    assert float(state.state) == 2.4

    await increment(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 3.6


async def test_decrement(hass: HomeAssistant) -> None:
    """Test decrement method."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_3": {"initial": 50, "min": 49, "max": 100}}}
    )
    entity_id = "input_number.test_3"

    state = hass.states.get(entity_id)
    assert float(state.state) == 50

    await decrement(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 49

    await decrement(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 49


async def test_mode(hass: HomeAssistant) -> None:
    """Test mode settings."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_default_slider": {"min": 0, "max": 100},
                "test_explicit_box": {"min": 0, "max": 100, "mode": "box"},
                "test_explicit_slider": {"min": 0, "max": 100, "mode": "slider"},
            }
        },
    )

    state = hass.states.get("input_number.test_default_slider")
    assert state
    assert state.attributes["mode"] == "slider"

    state = hass.states.get("input_number.test_explicit_box")
    assert state
    assert state.attributes["mode"] == "box"

    state = hass.states.get("input_number.test_explicit_slider")
    assert state
    assert state.attributes["mode"] == "slider"


async def test_unit_of_measurement(hass: HomeAssistant) -> None:
    """Test unit of measurement is exposed in the state attributes."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "with_unit": {"min": 0, "max": 100, "unit_of_measurement": "°C"},
                "without_unit": {"min": 0, "max": 100},
            }
        },
    )

    state = hass.states.get("input_number.with_unit")
    assert state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"

    state = hass.states.get("input_number.without_unit")
    assert state
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes


async def test_device_class(hass: HomeAssistant) -> None:
    """Test device class is exposed in the state attributes."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "with_device_class": {
                    "min": 0,
                    "max": 100,
                    "device_class": "temperature",
                    "unit_of_measurement": "°C",
                },
                "unitless_device_class": {"min": 0, "max": 500, "device_class": "aqi"},
                "without_device_class": {"min": 0, "max": 100},
            }
        },
    )

    state = hass.states.get("input_number.with_device_class")
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == "temperature"

    state = hass.states.get("input_number.unitless_device_class")
    assert state
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == "aqi"
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes

    state = hass.states.get("input_number.without_device_class")
    assert state
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes


async def test_set_value_unit_conversion(hass: HomeAssistant) -> None:
    """Test set_value takes the value in the unit of the converted state."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "temperature": {
                    "initial": 20,
                    "min": 0,
                    "max": 40,
                    "device_class": "temperature",
                    "unit_of_measurement": "°C",
                }
            }
        },
    )
    entity_id = "input_number.temperature"

    state = hass.states.get(entity_id)
    assert float(state.state) == 68
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°F"
    assert state.attributes["min"] == 32
    assert state.attributes["max"] == 104

    await set_value(hass, entity_id, "86")
    state = hass.states.get(entity_id)
    assert float(state.state) == 86

    # The upper bound in °F must not be rejected by rounding in the conversion
    await set_value(hass, entity_id, "104")
    state = hass.states.get(entity_id)
    assert float(state.state) == 104

    with pytest.raises(probatio.Invalid) as excinfo:
        await set_value(hass, entity_id, "110")
    assert "Invalid value for input_number.temperature: 110.0 (range 32.0 - 104.0)" in (
        str(excinfo.value)
    )

    await increment(hass, entity_id)
    state = hass.states.get(entity_id)
    assert float(state.state) == 104

    await decrement(hass, entity_id)
    state = hass.states.get(entity_id)
    assert float(state.state) == 102.2


async def test_restore_state_unit_conversion(hass: HomeAssistant) -> None:
    """Test the native value is restored for a converted state."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("input_number.with_extra_data", "86.0"),
                {
                    "native_max_value": 40.0,
                    "native_min_value": 0.0,
                    "native_step": 1.0,
                    "native_unit_of_measurement": "°C",
                    "native_value": 30.0,
                },
            ),
            # Stored before unit conversion was possible, so in the native unit
            (State("input_number.without_extra_data", "25"), {}),
        ),
    )
    hass.set_state(CoreState.starting)

    config = {
        "min": 0,
        "max": 40,
        "device_class": "temperature",
        "unit_of_measurement": "°C",
    }
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"with_extra_data": config, "without_extra_data": config}},
    )

    state = hass.states.get("input_number.with_extra_data")
    assert float(state.state) == 86

    state = hass.states.get("input_number.without_extra_data")
    assert float(state.state) == 77


async def test_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup."""
    mock_restore_cache(
        hass, (State("input_number.b1", "70"), State("input_number.b2", "200"))
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"b1": {"min": 0, "max": 100}, "b2": {"min": 10, "max": 100}}},
    )

    state = hass.states.get("input_number.b1")
    assert state
    assert float(state.state) == 70

    state = hass.states.get("input_number.b2")
    assert state
    assert float(state.state) == 10


async def test_restore_number_data(hass: HomeAssistant) -> None:
    """Ensure the native value is restored from the number extra data."""
    number_data = {
        "native_max_value": 100.0,
        "native_min_value": 10.0,
        "native_step": 1.0,
        "native_unit_of_measurement": None,
    }
    mock_restore_cache_with_extra_data(
        hass,
        (
            # The extra data takes precedence over the state
            (State("input_number.b1", "70"), number_data | {"native_value": 40.0}),
            (State("input_number.b2", "70"), number_data | {"native_value": 200.0}),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"b1": {"min": 10, "max": 100}, "b2": {"min": 10, "max": 100}}},
    )

    state = hass.states.get("input_number.b1")
    assert state
    assert float(state.state) == 40

    state = hass.states.get("input_number.b2")
    assert state
    assert float(state.state) == 10


async def test_restore_invalid_state(hass: HomeAssistant) -> None:
    """Ensure an invalid restore state is handled."""
    mock_restore_cache(
        hass, (State("input_number.b1", "="), State("input_number.b2", "200"))
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"b1": {"min": 2, "max": 100}, "b2": {"min": 10, "max": 100}}},
    )

    state = hass.states.get("input_number.b1")
    assert state
    assert float(state.state) == 2

    state = hass.states.get("input_number.b2")
    assert state
    assert float(state.state) == 10


async def test_initial_state_overrules_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup."""
    mock_restore_cache(
        hass, (State("input_number.b1", "70"), State("input_number.b2", "200"))
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "b1": {"initial": 50, "min": 0, "max": 100},
                "b2": {"initial": 60, "min": 0, "max": 100},
            }
        },
    )

    state = hass.states.get("input_number.b1")
    assert state
    assert float(state.state) == 50

    state = hass.states.get("input_number.b2")
    assert state
    assert float(state.state) == 60


async def test_no_initial_state_and_no_restore_state(hass: HomeAssistant) -> None:
    """Ensure that entity is create without initial and restore feature."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"b1": {"min": 0, "max": 100}}})

    state = hass.states.get("input_number.b1")
    assert state
    assert float(state.state) == 0


async def test_input_number_context(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test that input_number context works."""
    assert await async_setup_component(
        hass, DOMAIN, {"input_number": {"b1": {"min": 0, "max": 100}}}
    )

    state = hass.states.get("input_number.b1")
    assert state is not None

    await hass.services.async_call(
        DOMAIN,
        "increment",
        {"entity_id": state.entity_id},
        True,
        Context(user_id=hass_admin_user.id),
    )

    state2 = hass.states.get("input_number.b1")
    assert state2 is not None
    assert state.state != state2.state
    assert state2.context.user_id == hass_admin_user.id


async def test_reload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
) -> None:
    """Test reload service."""
    count_start = len(hass.states.async_entity_ids())

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_1": {"initial": 50, "min": 0, "max": 51},
                "test_3": {"initial": 10, "min": 0, "max": 15},
            }
        },
    )

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("input_number.test_1")
    state_2 = hass.states.get("input_number.test_2")
    state_3 = hass.states.get("input_number.test_3")

    assert state_1 is not None
    assert state_2 is None
    assert state_3 is not None
    assert float(state_1.state) == 50
    assert float(state_3.state) == 10
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_1") is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_2") is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_3") is not None

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            DOMAIN: {
                "test_1": {"initial": 40, "min": 0, "max": 51},
                "test_2": {"initial": 20, "min": 10, "max": 30},
            }
        },
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                InputNumberService.RELOAD,
                blocking=True,
                context=Context(user_id=hass_read_only_user.id),
            )
        await hass.services.async_call(
            DOMAIN,
            InputNumberService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("input_number.test_1")
    state_2 = hass.states.get("input_number.test_2")
    state_3 = hass.states.get("input_number.test_3")

    assert state_1 is not None
    assert state_2 is not None
    assert state_3 is None
    assert float(state_1.state) == 50
    assert float(state_2.state) == 20
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_1") is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_2") is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "test_3") is None


async def test_load_from_storage(hass: HomeAssistant, storage_setup) -> None:
    """Test set up from storage."""
    assert await storage_setup()
    state = hass.states.get(f"{DOMAIN}.from_storage")
    assert float(state.state) == 0  # initial is not supported when loading from storage
    assert state.attributes.get(EntityStateAttribute.FRIENDLY_NAME) == "from storage"
    assert state.attributes.get(InputNumberEntityStateAttribute.EDITABLE)


async def test_editable_state_attribute(hass: HomeAssistant, storage_setup) -> None:
    """Test editable attribute."""
    assert await storage_setup(
        config={
            DOMAIN: {
                "from_yaml": {
                    "min": 1,
                    "max": 10,
                    "initial": 5,
                    "step": 1,
                    "mode": "slider",
                }
            }
        }
    )

    state = hass.states.get(f"{DOMAIN}.from_storage")
    assert float(state.state) == 0
    assert state.attributes.get(EntityStateAttribute.FRIENDLY_NAME) == "from storage"
    assert state.attributes.get(InputNumberEntityStateAttribute.EDITABLE)

    state = hass.states.get(f"{DOMAIN}.from_yaml")
    assert float(state.state) == 5
    assert not state.attributes.get(InputNumberEntityStateAttribute.EDITABLE)


async def test_ws_list(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, storage_setup
) -> None:
    """Test listing via WS."""
    assert await storage_setup(
        config={
            DOMAIN: {
                "from_yaml": {
                    "min": 1,
                    "max": 10,
                    "initial": 5,
                    "step": 1,
                    "mode": "slider",
                }
            }
        }
    )

    client = await hass_ws_client(hass)

    await client.send_json({"id": 6, "type": f"{DOMAIN}/list"})
    resp = await client.receive_json()
    assert resp["success"]

    storage_ent = "from_storage"
    yaml_ent = "from_yaml"
    result = {item["id"]: item for item in resp["result"]}

    assert len(result) == 1
    assert storage_ent in result
    assert yaml_ent not in result
    assert result[storage_ent][CONF_NAME] == "from storage"


async def test_ws_delete(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test WS delete cleans up entity registry."""
    assert await storage_setup()

    input_id = "from_storage"
    input_entity_id = f"{DOMAIN}.{input_id}"

    state = hass.states.get(input_entity_id)
    assert state is not None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) is not None

    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 6, "type": f"{DOMAIN}/delete", f"{DOMAIN}_id": f"{input_id}"}
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert state is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) is None


async def test_update_min_max(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test updating min/max updates the state."""

    settings = {
        "name": "from storage",
        "max": 100,
        "min": 0,
        "step": 1,
        "mode": "slider",
    }
    items = [{"id": "from_storage"} | settings]
    assert await storage_setup(items)

    input_id = "from_storage"
    input_entity_id = f"{DOMAIN}.{input_id}"

    state = hass.states.get(input_entity_id)
    assert state is not None
    assert state.state
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) is not None

    client = await hass_ws_client(hass)

    updated_settings = settings | {"min": 9}
    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": f"{input_id}",
            **updated_settings,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"] == {"id": "from_storage"} | updated_settings

    state = hass.states.get(input_entity_id)
    assert float(state.state) == 9

    updated_settings = settings | {"max": 5}
    await client.send_json(
        {
            "id": 7,
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": f"{input_id}",
            **updated_settings,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"] == {"id": "from_storage"} | updated_settings

    state = hass.states.get(input_entity_id)
    assert float(state.state) == 5


async def test_ws_update_device_class(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
) -> None:
    """Test setting, removing and rejecting a device class via WS."""
    settings = {
        "name": "from storage",
        "max": 100,
        "min": 0,
        "step": 1,
        "mode": "slider",
    }
    assert await storage_setup([{"id": "from_storage"} | settings])
    input_entity_id = f"{DOMAIN}.from_storage"

    client = await hass_ws_client(hass)

    updated_settings = settings | {
        "device_class": "temperature",
        "unit_of_measurement": "°C",
    }
    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "from_storage",
            **updated_settings,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"] == {"id": "from_storage"} | updated_settings

    state = hass.states.get(input_entity_id)
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == "temperature"

    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/update", f"{DOMAIN}_id": "from_storage", **settings}
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "from_storage",
            **settings,
            "device_class": "invalid",
        }
    )
    resp = await client.receive_json()
    assert not resp["success"]

    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "from_storage",
            **settings,
            "device_class": "temperature",
            "unit_of_measurement": "hPa",
        }
    )
    resp = await client.receive_json()
    assert not resp["success"]
    assert (
        "Unit of measurement 'hPa' is not valid for device class 'temperature'; "
        "expected one of ['K', '°C', '°F']"
    ) in resp["error"]["message"]


async def test_number_does_not_enforce_device_class_units(
    hass: HomeAssistant,
    storage_setup: Callable[..., Awaitable[bool]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test number only warns about a unit that is not valid for the device class.

    When this fails, number enforces valid units for the device class, and the
    unit validation in input_number can be removed.
    """
    # Stored items are not validated against the schema when loaded
    assert await storage_setup(
        [
            {
                "id": "from_storage",
                "name": "from storage",
                "min": 0,
                "max": 100,
                "step": 1,
                "mode": "slider",
                "device_class": "temperature",
                "unit_of_measurement": "hPa",
            }
        ]
    )

    state = hass.states.get(f"{DOMAIN}.from_storage")
    assert state
    assert float(state.state) == 0
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "hPa"
    assert (
        "is using native unit of measurement 'hPa' which is not a valid unit "
        "for the device class ('temperature') it is using"
    ) in caplog.text


async def test_ws_create_unit_conversion(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
) -> None:
    """Test unit conversion for a helper created via the UI."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    assert await storage_setup(items=[])
    input_entity_id = f"{DOMAIN}.new_input"

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/create",
            "name": "New Input",
            "min": 0,
            "max": 40,
            "initial": 20,
            "step": 1,
            "mode": "slider",
            "device_class": "temperature",
            "unit_of_measurement": "°C",
        }
    )
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"]["unit_of_measurement"] == "°C"

    state = hass.states.get(input_entity_id)
    assert float(state.state) == 68
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°F"
    assert state.attributes["min"] == 32
    assert state.attributes["max"] == 104

    await set_value(hass, input_entity_id, "86")
    state = hass.states.get(input_entity_id)
    assert float(state.state) == 86

    # Removing the device class stops the conversion
    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "new_input",
            "name": "New Input",
            "min": 0,
            "max": 40,
            "step": 1,
            "mode": "slider",
            "unit_of_measurement": "°C",
        }
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert float(state.state) == 30
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"
    assert state.attributes["max"] == 40


@pytest.mark.parametrize(
    ("updated_settings", "expected_unit"),
    [
        pytest.param({"unit_of_measurement": "°C"}, "°C", id="remove_device_class"),
        pytest.param(
            {"device_class": "pressure", "unit_of_measurement": "hPa"},
            "hPa",
            id="change_device_class",
        ),
        pytest.param({}, None, id="remove_device_class_and_unit"),
    ],
)
async def test_ws_update_drops_incompatible_display_unit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
    updated_settings: dict[str, Any],
    expected_unit: str | None,
) -> None:
    """Test a display unit from the entity settings is dropped when it no longer fits."""
    settings = {
        "name": "from storage",
        "min": 0,
        "max": 40,
        "step": 1,
        "mode": "slider",
    }
    assert await storage_setup(
        [
            {"id": "from_storage"}
            | settings
            | {"device_class": "temperature", "unit_of_measurement": "°C"}
        ]
    )
    input_entity_id = f"{DOMAIN}.from_storage"

    entity_registry.async_update_entity_options(
        input_entity_id, "number", {"unit_of_measurement": "°F"}
    )
    await hass.async_block_till_done()
    state = hass.states.get(input_entity_id)
    assert float(state.state) == 32
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°F"

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "from_storage",
            **settings,
            **updated_settings,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert float(state.state) == 0
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == expected_unit
    )

    # The native unit is used again, so setting a value needs no conversion
    await set_value(hass, input_entity_id, "10")
    state = hass.states.get(input_entity_id)
    assert float(state.state) == 10


async def test_ws_create(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test create WS."""
    assert await storage_setup(items=[])

    input_id = "new_input"
    input_entity_id = f"{DOMAIN}.{input_id}"

    state = hass.states.get(input_entity_id)
    assert state is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) is None

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/create",
            "name": "New Input",
            "max": 20,
            "min": 0,
            "initial": 10,
            "step": 1,
            "mode": "slider",
        }
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert float(state.state) == 10


async def test_setup_no_config(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test component setup with no config."""
    count_start = len(hass.states.async_entity_ids())
    assert await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.config.load_yaml_config_file", autospec=True, return_value={}
    ):
        await hass.services.async_call(
            DOMAIN,
            InputNumberService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    assert count_start == len(hass.states.async_entity_ids())


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(input_number, id="input_number"),
        pytest.param(input_number.const, id="input_number.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "prefix"),
    [
        pytest.param(InputNumberServiceArgument.VALUE, "ATTR_", id="ATTR_VALUE"),
        pytest.param(InputNumberService.DECREMENT, "SERVICE_", id="SERVICE_DECREMENT"),
        pytest.param(InputNumberService.INCREMENT, "SERVICE_", id="SERVICE_INCREMENT"),
        pytest.param(InputNumberService.SET_VALUE, "SERVICE_", id="SERVICE_SET_VALUE"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
    prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, prefix, "2028.2.0"
    )


def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, input_number, InputNumberService.RELOAD, "SERVICE_", "2028.2.0"
    )
