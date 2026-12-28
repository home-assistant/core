"""The tests for the Input text component."""

from collections.abc import Awaitable, Callable
from enum import StrEnum
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockUser,
    import_and_test_deprecated_constant_enum,
    mock_restore_cache,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import input_text
from homeassistant.components.input_text import (
    CONF_INITIAL,
    CONF_MAX_VALUE,
    CONF_MIN_VALUE,
    DOMAIN,
    MODE_TEXT,
)
from homeassistant.components.input_text.const import (
    CONF_MAX,
    CONF_MIN,
    InputTextEntityStateAttribute,
    InputTextService,
    InputTextServiceArgument,
)
from homeassistant.components.text import TextEntityCapabilityAttribute
from homeassistant.const import CONF_MODE, CONF_NAME, EntityStateAttribute, TargetKey
from homeassistant.core import Context, CoreState, HomeAssistant, State
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

TEST_VAL_MIN = 2
TEST_VAL_MAX = 22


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
                            "name": "from storage",
                            "initial": "loaded from storage",
                            CONF_MAX: TEST_VAL_MAX,
                            CONF_MIN: TEST_VAL_MIN,
                            CONF_MODE: MODE_TEXT,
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


async def async_set_value(hass: HomeAssistant, entity_id: str, value: str) -> None:
    """Set input_text to value."""
    await hass.services.async_call(
        DOMAIN,
        InputTextService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, InputTextServiceArgument.VALUE: value},
        blocking=True,
    )


@pytest.mark.parametrize(
    "invalid_config",
    [
        None,
        {"name with space": None},
        {"test_1": {"min": 51, "max": 50}},
        {"test_1": {"min": -1, "max": 100}},
        {"test_1": {"min": 0, "max": 256}},
        {"test_1": {"min": 0, "max": 3, "initial": "aaaaa"}},
    ],
)
async def test_config(hass: HomeAssistant, invalid_config) -> None:
    """Test config."""

    assert not await async_setup_component(hass, DOMAIN, {DOMAIN: invalid_config})


async def test_set_value(hass: HomeAssistant) -> None:
    """Test set_value method."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_1": {"initial": "test", "min": 3, "max": 10},
                "test_2": {},
            }
        },
    )
    entity_id = "input_text.test_1"
    entity_id_2 = "input_text.test_2"
    assert hass.states.get(entity_id).state == "test"
    assert hass.states.get(entity_id_2).state == "unknown"

    for entity in (entity_id, entity_id_2):
        await async_set_value(hass, entity, "testing")
        assert hass.states.get(entity).state == "testing"

    # Too long for entity 1
    await async_set_value(hass, entity, "testing too long")
    assert hass.states.get(entity_id).state == "testing"

    # Set to empty string
    await async_set_value(hass, entity_id_2, "")
    assert hass.states.get(entity_id_2).state == ""


async def test_set_value_pattern(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test set_value rejects values that do not match the pattern."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_1": {
                    "initial": "07:30",
                    "min": 0,
                    "max": 20,
                    "pattern": "^$|^[0-9]{2}:[0-9]{2}$",
                },
            }
        },
    )
    entity_id = "input_text.test_1"
    assert hass.states.get(entity_id).state == "07:30"

    await async_set_value(hass, entity_id, "12:45")
    assert hass.states.get(entity_id).state == "12:45"

    await async_set_value(hass, entity_id, "invalid")
    assert hass.states.get(entity_id).state == "12:45"
    assert "Invalid value: invalid" in caplog.text

    await async_set_value(hass, entity_id, "")
    assert hass.states.get(entity_id).state == ""


async def test_mode(hass: HomeAssistant) -> None:
    """Test mode settings."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_default_text": {"initial": "test", "min": 3, "max": 10},
                "test_explicit_text": {
                    "initial": "test",
                    "min": 3,
                    "max": 10,
                    "mode": "text",
                },
                "test_explicit_password": {
                    "initial": "test",
                    "min": 3,
                    "max": 10,
                    "mode": "password",
                },
            }
        },
    )

    state = hass.states.get("input_text.test_default_text")
    assert state
    assert state.attributes["mode"] == "text"

    state = hass.states.get("input_text.test_explicit_text")
    assert state
    assert state.attributes["mode"] == "text"

    state = hass.states.get("input_text.test_explicit_password")
    assert state
    assert state.attributes["mode"] == "password"


async def test_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup."""
    mock_restore_cache(
        hass,
        (
            State("input_text.b1", "test"),
            State("input_text.b2", "testing too long"),
            State("input_text.b3", "letters"),
        ),
    )

    hass.set_state(CoreState.starting)

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "b1": None,
                "b2": {"min": 0, "max": 10},
                "b3": {"pattern": "^[0-9]*$"},
            }
        },
    )

    state = hass.states.get("input_text.b1")
    assert state
    assert str(state.state) == "test"

    state = hass.states.get("input_text.b2")
    assert state
    assert str(state.state) == "unknown"

    state = hass.states.get("input_text.b3")
    assert state
    assert str(state.state) == "unknown"


async def test_initial_state_not_matching_pattern(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an initial value that does not match the pattern is ignored."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"test_1": {"initial": "letters", "pattern": "^[0-9]*$"}}},
    )

    state = hass.states.get("input_text.test_1")
    assert state
    assert state.state == "unknown"
    assert "Ignoring invalid initial value of input_text.test_1: letters" in caplog.text


async def test_malformed_pattern(hass: HomeAssistant) -> None:
    """Test a malformed pattern only fails the affected helper."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_1": {"initial": "test", "pattern": "["},
                "test_2": {"initial": "test"},
            }
        },
    )

    assert hass.states.get("input_text.test_1") is None
    state = hass.states.get("input_text.test_2")
    assert state
    assert state.state == "test"


async def test_initial_state_overrules_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup."""
    mock_restore_cache(
        hass,
        (State("input_text.b1", "testing"), State("input_text.b2", "testing too long")),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "b1": {"initial": "test", "min": 0, "max": 10},
                "b2": {"initial": "test", "min": 0, "max": 10},
            }
        },
    )

    state = hass.states.get("input_text.b1")
    assert state
    assert str(state.state) == "test"

    state = hass.states.get("input_text.b2")
    assert state
    assert str(state.state) == "test"


async def test_no_initial_state_and_no_restore_state(hass: HomeAssistant) -> None:
    """Ensure that entity is create without initial and restore feature."""
    hass.set_state(CoreState.starting)

    await async_setup_component(hass, DOMAIN, {DOMAIN: {"b1": {"min": 0, "max": 100}}})

    state = hass.states.get("input_text.b1")
    assert state
    assert str(state.state) == "unknown"


async def test_input_text_context(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test that input_text context works."""
    assert await async_setup_component(
        hass, DOMAIN, {"input_text": {"t1": {"initial": "bla"}}}
    )

    state = hass.states.get("input_text.t1")
    assert state is not None

    await hass.services.async_call(
        "input_text",
        "set_value",
        {"entity_id": state.entity_id, "value": "new_value"},
        True,
        Context(user_id=hass_admin_user.id),
    )

    state2 = hass.states.get("input_text.t1")
    assert state2 is not None
    assert state.state != state2.state
    assert state2.context.user_id == hass_admin_user.id


async def test_config_none(hass: HomeAssistant) -> None:
    """Set up input_text without any config."""
    await async_setup_component(hass, DOMAIN, {DOMAIN: {"b1": None}})

    state = hass.states.get("input_text.b1")
    assert state
    assert str(state.state) == "unknown"

    # with empty config we still should have the defaults
    assert state.attributes[TextEntityCapabilityAttribute.MODE] == MODE_TEXT
    assert state.attributes[TextEntityCapabilityAttribute.MAX] == CONF_MAX_VALUE
    assert state.attributes[TextEntityCapabilityAttribute.MIN] == CONF_MIN_VALUE


async def test_reload(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_read_only_user: MockUser
) -> None:
    """Test reload service."""
    count_start = len(hass.states.async_entity_ids())

    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"test_1": {"initial": "test 1"}, "test_2": {"initial": "test 2"}}},
    )

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("input_text.test_1")
    state_2 = hass.states.get("input_text.test_2")
    state_3 = hass.states.get("input_text.test_3")

    assert state_1 is not None
    assert state_2 is not None
    assert state_3 is None
    assert state_1.state == "test 1"
    assert state_2.state == "test 2"
    assert state_1.attributes[TextEntityCapabilityAttribute.MIN] == 0
    assert state_2.attributes[TextEntityCapabilityAttribute.MAX] == 100

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            DOMAIN: {
                "test_2": {"initial": "test reloaded", CONF_MIN: 12},
                "test_3": {"initial": "test 3", CONF_MAX: 21},
            }
        },
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                InputTextService.RELOAD,
                blocking=True,
                context=Context(user_id=hass_read_only_user.id),
            )
        await hass.services.async_call(
            DOMAIN,
            InputTextService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("input_text.test_1")
    state_2 = hass.states.get("input_text.test_2")
    state_3 = hass.states.get("input_text.test_3")

    assert state_1 is None
    assert state_2 is not None
    assert state_3 is not None
    assert state_2.state == "test reloaded"
    assert state_2.attributes[TextEntityCapabilityAttribute.MIN] == 12
    assert state_3.attributes[TextEntityCapabilityAttribute.MAX] == 21


@pytest.mark.parametrize(
    ("reloaded_config", "expected_state"),
    [
        pytest.param({"pattern": "^[0-9]*$"}, "1234", id="value_still_valid"),
        pytest.param(
            {"initial": "12:00", "pattern": "^[0-9]{2}:[0-9]{2}$"},
            "12:00",
            id="value_invalid_initial_valid",
        ),
        pytest.param(
            {"initial": "1200", "pattern": "^[0-9]{2}:[0-9]{2}$"},
            "unknown",
            id="value_and_initial_invalid",
        ),
        pytest.param({CONF_MIN: 5}, "unknown", id="value_too_short_no_initial"),
    ],
)
async def test_reload_invalid_value(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    reloaded_config: dict[str, Any],
    expected_state: str,
) -> None:
    """Test a reload resets a value that no longer fits the config."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_1": {"initial": "1234"}}}
    )

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={DOMAIN: {"test_1": reloaded_config}},
    ):
        await hass.services.async_call(
            DOMAIN,
            InputTextService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )

    state = hass.states.get("input_text.test_1")
    assert state
    assert state.state == expected_state


async def test_load_from_storage(hass: HomeAssistant, storage_setup) -> None:
    """Test set up from storage."""
    assert await storage_setup()
    state = hass.states.get(f"{DOMAIN}.from_storage")
    assert state.state == "loaded from storage"
    assert state.attributes.get(InputTextEntityStateAttribute.EDITABLE)
    assert state.attributes[TextEntityCapabilityAttribute.MAX] == TEST_VAL_MAX
    assert state.attributes[TextEntityCapabilityAttribute.MIN] == TEST_VAL_MIN


async def test_editable_state_attribute(hass: HomeAssistant, storage_setup) -> None:
    """Test editable attribute."""
    assert await storage_setup(
        config={
            DOMAIN: {
                "from_yaml": {
                    "initial": "yaml initial value",
                    CONF_MODE: MODE_TEXT,
                    CONF_MAX: 33,
                    CONF_MIN: 3,
                    CONF_NAME: "yaml friendly name",
                }
            }
        }
    )

    state = hass.states.get(f"{DOMAIN}.from_storage")
    assert state.state == "loaded from storage"
    assert state.attributes.get(InputTextEntityStateAttribute.EDITABLE)
    assert state.attributes[TextEntityCapabilityAttribute.MAX] == TEST_VAL_MAX
    assert state.attributes[TextEntityCapabilityAttribute.MIN] == TEST_VAL_MIN

    state = hass.states.get(f"{DOMAIN}.from_yaml")
    assert state.state == "yaml initial value"
    assert not state.attributes[InputTextEntityStateAttribute.EDITABLE]
    assert state.attributes[TextEntityCapabilityAttribute.MAX] == 33
    assert state.attributes[TextEntityCapabilityAttribute.MIN] == 3


async def test_ws_list(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, storage_setup
) -> None:
    """Test listing via WS."""
    assert await storage_setup(
        config={
            DOMAIN: {
                "from_yaml": {
                    "initial": "yaml initial value",
                    CONF_MODE: MODE_TEXT,
                    CONF_MAX: 33,
                    CONF_MIN: 3,
                    CONF_NAME: "yaml friendly name",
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


async def test_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test updating min/max updates the state."""

    assert await storage_setup()

    input_id = "from_storage"
    input_entity_id = f"{DOMAIN}.{input_id}"

    state = hass.states.get(input_entity_id)
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "from storage"
    assert state.attributes[TextEntityCapabilityAttribute.MODE] == MODE_TEXT
    assert state.state == "loaded from storage"
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) is not None

    client = await hass_ws_client(hass)

    updated_settings = {
        CONF_NAME: "even newer name",
        CONF_INITIAL: "newer option",
        CONF_MAX: TEST_VAL_MAX,
        CONF_MIN: 6,
        CONF_MODE: "password",
    }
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
    assert state.state == "loaded from storage"
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "even newer name"
    assert state.attributes[TextEntityCapabilityAttribute.MODE] == "password"
    assert state.attributes[TextEntityCapabilityAttribute.MIN] == 6
    assert state.attributes[TextEntityCapabilityAttribute.MAX] == TEST_VAL_MAX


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
            "initial": "even newer option",
            CONF_MAX: 44,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert state.state == "even newer option"
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "New Input"
    assert state.attributes[InputTextEntityStateAttribute.EDITABLE]
    assert state.attributes[TextEntityCapabilityAttribute.MAX] == 44
    assert state.attributes[TextEntityCapabilityAttribute.MIN] == 0


async def test_ws_create_invalid_pattern(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
) -> None:
    """Test creating a helper with an invalid pattern stores nothing."""
    assert await storage_setup(items=[])
    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 6, "type": f"{DOMAIN}/create", "name": "New Input", "pattern": "["}
    )
    resp = await client.receive_json()
    assert not resp["success"]
    assert resp["error"]["code"] == "invalid_format"

    await client.send_json({"id": 7, "type": f"{DOMAIN}/list"})
    resp = await client.receive_json()
    assert resp["result"] == []


async def test_ws_update_invalid_pattern(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
) -> None:
    """Test updating a helper with an invalid pattern keeps the stored item."""
    assert await storage_setup()
    client = await hass_ws_client(hass)
    await client.send_json({"id": 6, "type": f"{DOMAIN}/list"})
    stored = (await client.receive_json())["result"]

    await client.send_json(
        {
            "id": 7,
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "from_storage",
            "name": "from storage",
            "pattern": "[",
        }
    )
    resp = await client.receive_json()
    assert not resp["success"]
    assert resp["error"]["code"] == "invalid_format"

    await client.send_json({"id": 8, "type": f"{DOMAIN}/list"})
    resp = await client.receive_json()
    assert resp["result"] == stored


async def test_setup_no_config(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test component setup with no config."""
    count_start = len(hass.states.async_entity_ids())
    assert await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.config.load_yaml_config_file", autospec=True, return_value={}
    ):
        await hass.services.async_call(
            DOMAIN,
            InputTextService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
        await hass.async_block_till_done()

    assert count_start == len(hass.states.async_entity_ids())


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(input_text, id="input_text"),
        pytest.param(input_text.const, id="input_text.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "prefix"),
    [
        pytest.param(InputTextServiceArgument.VALUE, "ATTR_", id="ATTR_VALUE"),
        pytest.param(InputTextService.SET_VALUE, "SERVICE_", id="SERVICE_SET_VALUE"),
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
        caplog, input_text, InputTextService.RELOAD, "SERVICE_", "2028.2.0"
    )
