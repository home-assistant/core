"""Tests for the Input slider component."""

from collections.abc import Awaitable, Callable
import datetime as dt
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockUser, mock_restore_cache
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.input_datetime import (
    CONF_ID,
    CONF_NAME,
    CONFIG_SCHEMA,
    DOMAIN,
)
from homeassistant.components.input_datetime.const import (
    CONF_HAS_DATE,
    CONF_HAS_TIME,
    CONF_INITIAL,
    DEFAULT_TIME,
    InputDatetimeEntityStateAttribute,
    InputDatetimeService,
    InputDatetimeServiceArgument,
)
from homeassistant.const import (
    FORMAT_DATE,
    FORMAT_DATETIME,
    FORMAT_TIME,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Context, CoreState, HomeAssistant, State
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

INITIAL_DATE = "2020-01-10"
INITIAL_TIME = "23:45:56"
INITIAL_DATETIME = f"{INITIAL_DATE} {INITIAL_TIME}"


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
                            CONF_ID: "from_storage",
                            CONF_NAME: "datetime from storage",
                            CONF_INITIAL: INITIAL_DATETIME,
                            CONF_HAS_DATE: True,
                            CONF_HAS_TIME: True,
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


async def async_set_date_and_time(
    hass: HomeAssistant, entity_id: str, dt_value: dt.datetime
) -> None:
    """Set date and / or time of input_datetime."""
    await hass.services.async_call(
        DOMAIN,
        InputDatetimeService.SET,
        {
            TargetKey.ENTITY_ID: entity_id,
            InputDatetimeServiceArgument.DATE: dt_value.date(),
            InputDatetimeServiceArgument.TIME: dt_value.time(),
        },
        blocking=True,
    )


async def async_set_datetime(
    hass: HomeAssistant, entity_id: str, dt_value: dt.datetime
) -> None:
    """Set date and / or time of input_datetime."""
    await hass.services.async_call(
        DOMAIN,
        InputDatetimeService.SET,
        {
            TargetKey.ENTITY_ID: entity_id,
            InputDatetimeServiceArgument.DATETIME: dt_value,
        },
        blocking=True,
    )


async def async_set_timestamp(
    hass: HomeAssistant, entity_id: str, timestamp: float
) -> None:
    """Set date and / or time of input_datetime."""
    await hass.services.async_call(
        DOMAIN,
        InputDatetimeService.SET,
        {
            TargetKey.ENTITY_ID: entity_id,
            InputDatetimeServiceArgument.TIMESTAMP: timestamp,
        },
        blocking=True,
    )


@pytest.mark.parametrize(
    "config",
    [
        None,
        {"name with space": None},
        {"test_no_value": {"has_time": False, "has_date": False}},
    ],
)
def test_invalid_configs(config) -> None:
    """Test config."""
    with pytest.raises(probatio.Invalid):
        CONFIG_SCHEMA({DOMAIN: config})


async def test_set_datetime(hass: HomeAssistant) -> None:
    """Test set_datetime method using date & time."""
    await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_datetime": {"has_time": True, "has_date": True}}}
    )

    entity_id = "input_datetime.test_datetime"

    dt_obj = dt.datetime(
        2017, 9, 7, 19, 46, 30, tzinfo=dt_util.get_time_zone(hass.config.time_zone)
    )

    await async_set_date_and_time(hass, entity_id, dt_obj)

    state = hass.states.get(entity_id)
    assert state.state == dt_obj.strftime(FORMAT_DATETIME)
    assert state.attributes["has_time"]
    assert state.attributes["has_date"]

    assert state.attributes["year"] == 2017
    assert state.attributes["month"] == 9
    assert state.attributes["day"] == 7
    assert state.attributes["hour"] == 19
    assert state.attributes["minute"] == 46
    assert state.attributes["second"] == 30
    assert state.attributes["timestamp"] == dt_obj.timestamp()


async def test_set_datetime_2(hass: HomeAssistant) -> None:
    """Test set_datetime method using datetime."""
    await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_datetime": {"has_time": True, "has_date": True}}}
    )

    entity_id = "input_datetime.test_datetime"

    dt_obj = dt.datetime(
        2017, 9, 7, 19, 46, 30, tzinfo=dt_util.get_time_zone(hass.config.time_zone)
    )

    await async_set_datetime(hass, entity_id, dt_obj)

    state = hass.states.get(entity_id)
    assert state.state == dt_obj.strftime(FORMAT_DATETIME)
    assert state.attributes["has_time"]
    assert state.attributes["has_date"]

    assert state.attributes["year"] == 2017
    assert state.attributes["month"] == 9
    assert state.attributes["day"] == 7
    assert state.attributes["hour"] == 19
    assert state.attributes["minute"] == 46
    assert state.attributes["second"] == 30
    assert state.attributes["timestamp"] == dt_obj.timestamp()


async def test_set_datetime_3(hass: HomeAssistant) -> None:
    """Test set_datetime method using timestamp."""
    await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_datetime": {"has_time": True, "has_date": True}}}
    )

    entity_id = "input_datetime.test_datetime"

    dt_obj = dt.datetime(
        2017, 9, 7, 19, 46, 30, tzinfo=dt_util.get_time_zone(hass.config.time_zone)
    )

    await async_set_timestamp(hass, entity_id, dt_util.as_utc(dt_obj).timestamp())

    state = hass.states.get(entity_id)
    assert state.state == dt_obj.strftime(FORMAT_DATETIME)
    assert state.attributes["has_time"]
    assert state.attributes["has_date"]

    assert state.attributes["year"] == 2017
    assert state.attributes["month"] == 9
    assert state.attributes["day"] == 7
    assert state.attributes["hour"] == 19
    assert state.attributes["minute"] == 46
    assert state.attributes["second"] == 30
    assert state.attributes["timestamp"] == dt_obj.timestamp()


async def test_set_datetime_4(hass: HomeAssistant) -> None:
    """Test set_datetime method using timestamp 0."""
    await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_datetime": {"has_time": True, "has_date": True}}}
    )

    entity_id = "input_datetime.test_datetime"

    dt_obj = dt.datetime(
        1969, 12, 31, 16, 00, 00, tzinfo=dt_util.get_time_zone(hass.config.time_zone)
    )

    await async_set_timestamp(hass, entity_id, 0)

    state = hass.states.get(entity_id)
    assert state.state == dt_obj.strftime(FORMAT_DATETIME)
    assert state.attributes["has_time"]
    assert state.attributes["has_date"]

    assert state.attributes["year"] == 1969
    assert state.attributes["month"] == 12
    assert state.attributes["day"] == 31
    assert state.attributes["hour"] == 16
    assert state.attributes["minute"] == 00
    assert state.attributes["second"] == 0
    assert state.attributes["timestamp"] == 0


async def test_set_datetime_time(hass: HomeAssistant) -> None:
    """Test set_datetime method with only time."""
    await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_time": {"has_time": True, "has_date": False}}}
    )

    entity_id = "input_datetime.test_time"

    dt_obj = dt.datetime(2017, 9, 7, 19, 46, 30)

    await async_set_date_and_time(hass, entity_id, dt_obj)

    state = hass.states.get(entity_id)
    assert state.state == dt_obj.strftime(FORMAT_TIME)
    assert state.attributes["has_time"]
    assert not state.attributes["has_date"]

    assert state.attributes["timestamp"] == (19 * 3600) + (46 * 60) + 30


async def test_set_invalid(hass: HomeAssistant) -> None:
    """Test set_datetime method with only time."""
    initial = "2017-01-01"
    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_date": {"has_time": False, "has_date": True, "initial": initial}
            }
        },
    )

    entity_id = "input_datetime.test_date"

    dt_obj = dt.datetime(2017, 9, 7, 19, 46)
    time_portion = dt_obj.time()

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            InputDatetimeService.SET,
            {"entity_id": entity_id, "time": time_portion},
            blocking=True,
        )

    state = hass.states.get(entity_id)
    assert state.state == initial


async def test_set_invalid_2(hass: HomeAssistant) -> None:
    """Test set_datetime method with date and datetime."""
    initial = "2017-01-01"
    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_date": {"has_time": False, "has_date": True, "initial": initial}
            }
        },
    )

    entity_id = "input_datetime.test_date"

    dt_obj = dt.datetime(2017, 9, 7, 19, 46)
    time_portion = dt_obj.time()

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            InputDatetimeService.SET,
            {"entity_id": entity_id, "time": time_portion, "datetime": dt_obj},
            blocking=True,
        )

    state = hass.states.get(entity_id)
    assert state.state == initial


async def test_set_datetime_date(hass: HomeAssistant) -> None:
    """Test set_datetime method with only date."""
    await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"test_date": {"has_time": False, "has_date": True}}}
    )

    entity_id = "input_datetime.test_date"

    dt_obj = dt.datetime(2017, 9, 7, 19, 46)
    date_portion = dt_obj.date()

    await async_set_date_and_time(hass, entity_id, dt_obj)

    state = hass.states.get(entity_id)
    assert state.state == str(date_portion)
    assert not state.attributes["has_time"]
    assert state.attributes["has_date"]

    date_dt_obj = dt.datetime(
        2017, 9, 7, tzinfo=dt_util.get_time_zone(hass.config.time_zone)
    )
    assert state.attributes["timestamp"] == date_dt_obj.timestamp()


async def test_restore_state(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Ensure states are restored on startup."""
    mock_restore_cache(
        hass,
        (
            State("input_datetime.test_time", "19:46:00"),
            State("input_datetime.test_date", "2017-09-07"),
            State("input_datetime.test_datetime", "2017-09-07 19:46:00"),
            State("input_datetime.test_bogus_data", "this is not a date"),
            State("input_datetime.test_was_time", "19:46:00"),
            State("input_datetime.test_was_date", "2017-09-07"),
        ),
    )

    hass.set_state(CoreState.starting)

    initial = dt.datetime(2017, 1, 1, 23, 42)
    default = dt.datetime.combine(dt_util.now().date(), DEFAULT_TIME)

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_time": {"has_time": True, "has_date": False},
                "test_date": {"has_time": False, "has_date": True},
                "test_datetime": {"has_time": True, "has_date": True},
                "test_bogus_data": {
                    "has_time": True,
                    "has_date": True,
                    "initial": initial.strftime(FORMAT_DATETIME),
                },
                "test_was_time": {"has_time": False, "has_date": True},
                "test_was_date": {"has_time": True, "has_date": False},
            }
        },
    )

    dt_obj = dt.datetime(2017, 9, 7, 19, 46)
    state_time = hass.states.get("input_datetime.test_time")
    assert state_time.state == dt_obj.strftime(FORMAT_TIME)

    state_date = hass.states.get("input_datetime.test_date")
    assert state_date.state == dt_obj.strftime(FORMAT_DATE)

    state_datetime = hass.states.get("input_datetime.test_datetime")
    assert state_datetime.state == dt_obj.strftime(FORMAT_DATETIME)

    state_bogus = hass.states.get("input_datetime.test_bogus_data")
    assert state_bogus.state == initial.strftime(FORMAT_DATETIME)

    state_was_time = hass.states.get("input_datetime.test_was_time")
    assert state_was_time.state == default.strftime(FORMAT_DATE)

    state_was_date = hass.states.get("input_datetime.test_was_date")
    assert state_was_date.state == default.strftime(FORMAT_TIME)


async def test_default_value(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test default value if none has been set via initial or restore state."""
    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_time": {"has_time": True, "has_date": False},
                "test_date": {"has_time": False, "has_date": True},
                "test_datetime": {"has_time": True, "has_date": True},
            }
        },
    )

    dt_obj = dt.datetime.combine(dt_util.now().date(), DEFAULT_TIME)
    state_time = hass.states.get("input_datetime.test_time")
    assert state_time.state == dt_obj.strftime(FORMAT_TIME)
    assert state_time.attributes.get("timestamp") is not None

    state_date = hass.states.get("input_datetime.test_date")
    assert state_date.state == dt_obj.strftime(FORMAT_DATE)
    assert state_date.attributes.get("timestamp") is not None

    state_datetime = hass.states.get("input_datetime.test_datetime")
    assert state_datetime.state == dt_obj.strftime(FORMAT_DATETIME)
    assert state_datetime.attributes.get("timestamp") is not None


async def test_input_datetime_context(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test that input_datetime context works."""
    assert await async_setup_component(
        hass, DOMAIN, {"input_datetime": {"only_date": {"has_date": True}}}
    )

    state = hass.states.get("input_datetime.only_date")
    assert state is not None

    await hass.services.async_call(
        DOMAIN,
        InputDatetimeService.SET,
        {"entity_id": state.entity_id, "date": "2018-01-02"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )

    state2 = hass.states.get("input_datetime.only_date")
    assert state2 is not None
    assert state.state != state2.state
    assert state2.context.user_id == hass_admin_user.id


async def test_reload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test reload service."""
    count_start = len(hass.states.async_entity_ids())

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "dt1": {"has_time": False, "has_date": True, "initial": "2019-1-1"},
                "dt3": {CONF_HAS_TIME: True, CONF_HAS_DATE: True},
            }
        },
    )

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("input_datetime.dt1")
    state_2 = hass.states.get("input_datetime.dt2")
    state_3 = hass.states.get("input_datetime.dt3")

    dt_obj = dt.datetime(2019, 1, 1, 0, 0)
    assert state_1 is not None
    assert state_2 is None
    assert state_3 is not None
    assert dt_obj.strftime(FORMAT_DATE) == state_1.state
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "dt1") == f"{DOMAIN}.dt1"
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "dt2") is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "dt3") == f"{DOMAIN}.dt3"

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            DOMAIN: {
                "dt1": {"has_time": True, "has_date": False, "initial": "23:32"},
                "dt2": {"has_time": True, "has_date": True},
            }
        },
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                InputDatetimeService.RELOAD,
                blocking=True,
                context=Context(user_id=hass_read_only_user.id),
            )
        await hass.services.async_call(
            DOMAIN,
            InputDatetimeService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )

    assert count_start + 2 == len(hass.states.async_entity_ids())

    state_1 = hass.states.get("input_datetime.dt1")
    state_2 = hass.states.get("input_datetime.dt2")
    state_3 = hass.states.get("input_datetime.dt3")

    assert state_1 is not None
    assert state_2 is not None
    assert state_3 is None
    assert state_1.state == DEFAULT_TIME.strftime(FORMAT_TIME)
    assert state_2.state == dt.datetime.combine(
        dt_util.now().date(), DEFAULT_TIME
    ).strftime(FORMAT_DATETIME)

    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "dt1") == f"{DOMAIN}.dt1"
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "dt2") == f"{DOMAIN}.dt2"
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, "dt3") is None


async def test_load_from_storage(hass: HomeAssistant, storage_setup) -> None:
    """Test set up from storage."""
    assert await storage_setup()
    state = hass.states.get(f"{DOMAIN}.datetime_from_storage")
    assert state.state == INITIAL_DATETIME
    assert state.attributes.get(InputDatetimeEntityStateAttribute.EDITABLE)


async def test_editable_state_attribute(hass: HomeAssistant, storage_setup) -> None:
    """Test editable attribute."""
    assert await storage_setup(
        config={
            DOMAIN: {
                "from_yaml": {
                    CONF_HAS_DATE: True,
                    CONF_HAS_TIME: True,
                    CONF_NAME: "yaml datetime",
                    CONF_INITIAL: "2001-01-02 12:34:56",
                }
            }
        }
    )

    state = hass.states.get(f"{DOMAIN}.datetime_from_storage")
    assert state.state == INITIAL_DATETIME
    assert state.attributes.get(InputDatetimeEntityStateAttribute.EDITABLE)

    state = hass.states.get(f"{DOMAIN}.from_yaml")
    assert state.state == "2001-01-02 12:34:56"
    assert not state.attributes[InputDatetimeEntityStateAttribute.EDITABLE]


async def test_ws_list(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, storage_setup
) -> None:
    """Test listing via WS."""
    assert await storage_setup(config={DOMAIN: {"from_yaml": {CONF_HAS_DATE: True}}})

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
    assert result[storage_ent][CONF_NAME] == "datetime from storage"


async def test_ws_delete(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test WS delete cleans up entity registry."""
    assert await storage_setup()

    input_id = "from_storage"
    input_entity_id = f"{DOMAIN}.datetime_from_storage"

    state = hass.states.get(input_entity_id)
    assert state is not None
    assert (
        entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) == input_entity_id
    )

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
    input_entity_id = f"{DOMAIN}.datetime_from_storage"

    state = hass.states.get(input_entity_id)
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "datetime from storage"
    )
    assert state.state == INITIAL_DATETIME
    assert (
        entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) == input_entity_id
    )

    client = await hass_ws_client(hass)

    updated_settings = {
        CONF_NAME: "even newer name",
        CONF_HAS_DATE: False,
        CONF_HAS_TIME: True,
        CONF_INITIAL: INITIAL_TIME,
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
    assert state.state == INITIAL_TIME
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "even newer name"


async def test_ws_create(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    storage_setup,
) -> None:
    """Test create WS."""
    assert await storage_setup(items=[])

    input_id = "new_datetime"
    input_entity_id = f"{DOMAIN}.{input_id}"

    state = hass.states.get(input_entity_id)
    assert state is None
    assert entity_registry.async_get_entity_id(DOMAIN, DOMAIN, input_id) is None

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/create",
            CONF_NAME: "New DateTime",
            CONF_INITIAL: "1991-01-02 01:02:03",
            CONF_HAS_DATE: True,
            CONF_HAS_TIME: True,
        }
    )
    resp = await client.receive_json()
    assert resp["success"]

    state = hass.states.get(input_entity_id)
    assert state.state == "1991-01-02 01:02:03"
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "New DateTime"
    assert state.attributes[InputDatetimeEntityStateAttribute.EDITABLE]


INVALID_INITIAL_CASES = [
    pytest.param(True, True, "abc", id="datetime"),
    pytest.param(True, False, "abc", id="date"),
    pytest.param(False, True, "abc", id="time"),
    pytest.param(True, False, INITIAL_TIME, id="time_for_date"),
]


@pytest.mark.parametrize(("has_date", "has_time", "initial"), INVALID_INITIAL_CASES)
async def test_ws_create_invalid_initial(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
    has_date: bool,
    has_time: bool,
    initial: str,
) -> None:
    """Test create WS rejects an initial value that can't be parsed."""
    assert await storage_setup(items=[])

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/create",
            CONF_NAME: "New DateTime",
            CONF_INITIAL: initial,
            CONF_HAS_DATE: has_date,
            CONF_HAS_TIME: has_time,
        }
    )
    resp = await client.receive_json()
    assert not resp["success"]
    assert resp["error"]["code"] == "invalid_format"

    await client.send_json({"id": 7, "type": f"{DOMAIN}/list"})
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"] == []
    assert hass.states.get(f"{DOMAIN}.new_datetime") is None


@pytest.mark.parametrize(("has_date", "has_time", "initial"), INVALID_INITIAL_CASES)
async def test_ws_update_invalid_initial(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    storage_setup: Callable[..., Awaitable[bool]],
    has_date: bool,
    has_time: bool,
    initial: str,
) -> None:
    """Test update WS rejects an initial value that can't be parsed."""
    assert await storage_setup()

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/update",
            f"{DOMAIN}_id": "from_storage",
            CONF_NAME: "even newer name",
            CONF_INITIAL: initial,
            CONF_HAS_DATE: has_date,
            CONF_HAS_TIME: has_time,
        }
    )
    resp = await client.receive_json()
    assert not resp["success"]
    assert resp["error"]["code"] == "invalid_format"

    await client.send_json({"id": 7, "type": f"{DOMAIN}/list"})
    resp = await client.receive_json()
    assert resp["success"]
    assert resp["result"] == [
        {
            CONF_ID: "from_storage",
            CONF_NAME: "datetime from storage",
            CONF_INITIAL: INITIAL_DATETIME,
            CONF_HAS_DATE: True,
            CONF_HAS_TIME: True,
        }
    ]
    assert hass.states.get(f"{DOMAIN}.datetime_from_storage").state == INITIAL_DATETIME


async def test_setup_no_config(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test component setup with no config."""
    count_start = len(hass.states.async_entity_ids())
    assert await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.config.load_yaml_config_file", autospec=True, return_value={}
    ):
        await hass.services.async_call(
            DOMAIN,
            InputDatetimeService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )

    assert count_start == len(hass.states.async_entity_ids())


async def test_timestamp(hass: HomeAssistant) -> None:
    """Test timestamp."""
    await hass.config.async_set_time_zone("America/Los_Angeles")

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "test_datetime_initial_with_tz": {
                    "has_time": True,
                    "has_date": True,
                    "initial": "2020-12-13 10:00:00+01:00",
                },
                "test_datetime_initial_without_tz": {
                    "has_time": True,
                    "has_date": True,
                    "initial": "2020-12-13 10:00:00",
                },
                "test_time_initial": {
                    "has_time": True,
                    "has_date": False,
                    "initial": "10:00:00",
                },
            }
        },
    )

    # initial has been converted to the set timezone
    state_with_tz = hass.states.get("input_datetime.test_datetime_initial_with_tz")
    assert state_with_tz is not None
    # Timezone LA is UTC-8 => timestamp carries +01:00
    # => delta is -9 => 10:00 - 09:00 => 01:00
    assert state_with_tz.state == "2020-12-13 01:00:00"
    assert (
        dt_util.as_local(
            dt_util.utc_from_timestamp(
                state_with_tz.attributes[InputDatetimeEntityStateAttribute.TIMESTAMP]
            )
        ).strftime(FORMAT_DATETIME)
        == "2020-12-13 01:00:00"
    )

    # initial has been interpreted as being part of set timezone
    state_without_tz = hass.states.get(
        "input_datetime.test_datetime_initial_without_tz"
    )
    assert state_without_tz is not None
    assert state_without_tz.state == "2020-12-13 10:00:00"
    # Timezone LA is UTC-8 => timestamp has no zone (= assumed local)
    # => delta to UTC is +8 => 10:00 + 08:00 => 18:00
    assert (
        dt_util.utc_from_timestamp(
            state_without_tz.attributes[InputDatetimeEntityStateAttribute.TIMESTAMP]
        ).strftime(FORMAT_DATETIME)
        == "2020-12-13 18:00:00"
    )
    assert (
        dt_util.as_local(
            dt_util.utc_from_timestamp(
                state_without_tz.attributes[InputDatetimeEntityStateAttribute.TIMESTAMP]
            )
        ).strftime(FORMAT_DATETIME)
        == "2020-12-13 10:00:00"
    )
    # Use datetime.datetime.fromtimestamp
    assert (
        dt_util.as_local(
            dt.datetime.fromtimestamp(
                state_without_tz.attributes[
                    InputDatetimeEntityStateAttribute.TIMESTAMP
                ],
                dt.UTC,
            )
        ).strftime(FORMAT_DATETIME)
        == "2020-12-13 10:00:00"
    )

    # Test initial time sets timestamp correctly.
    state_time = hass.states.get("input_datetime.test_time_initial")
    assert state_time is not None
    assert state_time.state == "10:00:00"
    assert (
        state_time.attributes[InputDatetimeEntityStateAttribute.TIMESTAMP]
        == 10 * 60 * 60
    )

    # Test that setting the timestamp of an entity works.
    await hass.services.async_call(
        DOMAIN,
        InputDatetimeService.SET,
        {
            TargetKey.ENTITY_ID: "input_datetime.test_datetime_initial_with_tz",
            InputDatetimeServiceArgument.TIMESTAMP: state_without_tz.attributes[
                InputDatetimeEntityStateAttribute.TIMESTAMP
            ],
        },
        blocking=True,
    )
    state_with_tz_updated = hass.states.get(
        "input_datetime.test_datetime_initial_with_tz"
    )
    assert state_with_tz_updated.state == "2020-12-13 10:00:00"
    assert (
        state_with_tz_updated.attributes[InputDatetimeEntityStateAttribute.TIMESTAMP]
        == state_without_tz.attributes[InputDatetimeEntityStateAttribute.TIMESTAMP]
    )


@pytest.mark.parametrize(
    ("config", "error"),
    [
        (
            {"has_time": True, "has_date": True, "initial": "abc"},
            "'abc' can't be parsed as a datetime",
        ),
        (
            {"has_time": False, "has_date": True, "initial": "abc"},
            "'abc' can't be parsed as a date",
        ),
        (
            {"has_time": True, "has_date": False, "initial": "abc"},
            "'abc' can't be parsed as a time",
        ),
    ],
)
async def test_invalid_initial(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, config, error
) -> None:
    """Test configuration is rejected if the initial value is invalid."""
    assert not await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {"test_date": config}},
    )
    assert error in caplog.text
