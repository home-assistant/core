"""The tests for the Remote component, adapted from Light Test."""

from enum import StrEnum
from types import ModuleType

import pytest
from pytest_homeassistant.common import (
    async_mock_service,
    import_and_test_deprecated_constant_enum,
)

from homeassistant.components import remote
from homeassistant.components.remote import (
    DOMAIN,
    RemoteEntityStateAttribute,
    RemoteService,
    RemoteServiceArgument,
)
from homeassistant.const import CONF_PLATFORM, STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant

TEST_PLATFORM = {DOMAIN: {CONF_PLATFORM: "test"}}
ENTITY_ID = "entity_id_val"


async def test_is_on(hass: HomeAssistant) -> None:
    """Test is_on."""
    hass.states.async_set("remote.test", STATE_ON)
    assert remote.is_on(hass, "remote.test")

    hass.states.async_set("remote.test", STATE_OFF)
    assert not remote.is_on(hass, "remote.test")


async def test_turn_on(hass: HomeAssistant) -> None:
    """Test turn_on."""
    turn_on_calls = async_mock_service(hass, DOMAIN, RemoteService.TURN_ON)
    await hass.services.async_call(
        DOMAIN, RemoteService.TURN_ON, {TargetKey.ENTITY_ID: ENTITY_ID}
    )

    await hass.async_block_till_done()

    assert len(turn_on_calls) == 1
    call = turn_on_calls[-1]

    assert call.domain == DOMAIN


async def test_turn_off(hass: HomeAssistant) -> None:
    """Test turn_off."""
    turn_off_calls = async_mock_service(hass, DOMAIN, RemoteService.TURN_OFF)

    await hass.services.async_call(
        DOMAIN, RemoteService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}
    )

    await hass.async_block_till_done()

    assert len(turn_off_calls) == 1
    call = turn_off_calls[-1]

    assert call.domain == DOMAIN
    assert call.service == RemoteService.TURN_OFF
    assert call.data[TargetKey.ENTITY_ID] == ENTITY_ID


async def test_send_command(hass: HomeAssistant) -> None:
    """Test send_command."""
    send_command_calls = async_mock_service(hass, DOMAIN, RemoteService.SEND_COMMAND)

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        RemoteServiceArgument.DEVICE: "test_device",
        RemoteServiceArgument.COMMAND: ["test_command"],
        RemoteServiceArgument.NUM_REPEATS: "4",
        RemoteServiceArgument.DELAY_SECS: "0.6",
    }

    await hass.services.async_call(DOMAIN, RemoteService.SEND_COMMAND, data)

    await hass.async_block_till_done()

    assert len(send_command_calls) == 1
    call = send_command_calls[-1]

    assert call.domain == DOMAIN
    assert call.service == RemoteService.SEND_COMMAND
    assert call.data[TargetKey.ENTITY_ID] == ENTITY_ID


async def test_learn_command(hass: HomeAssistant) -> None:
    """Test learn_command."""
    learn_command_calls = async_mock_service(hass, DOMAIN, RemoteService.LEARN_COMMAND)

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        RemoteServiceArgument.DEVICE: "test_device",
        RemoteServiceArgument.COMMAND: ["test_command"],
        RemoteServiceArgument.COMMAND_TYPE: "rf",
        RemoteServiceArgument.ALTERNATIVE: True,
        RemoteServiceArgument.TIMEOUT: 20,
    }
    await hass.services.async_call(DOMAIN, RemoteService.LEARN_COMMAND, data)

    await hass.async_block_till_done()

    assert len(learn_command_calls) == 1
    call = learn_command_calls[-1]

    assert call.domain == DOMAIN
    assert call.service == RemoteService.LEARN_COMMAND
    assert call.data[TargetKey.ENTITY_ID] == ENTITY_ID


async def test_delete_command(hass: HomeAssistant) -> None:
    """Test delete_command."""
    delete_command_calls = async_mock_service(
        hass, remote.DOMAIN, RemoteService.DELETE_COMMAND
    )

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        RemoteServiceArgument.DEVICE: "test_device",
        RemoteServiceArgument.COMMAND: ["test_command"],
    }

    await hass.services.async_call(DOMAIN, RemoteService.DELETE_COMMAND, data)

    await hass.async_block_till_done()

    assert len(delete_command_calls) == 1
    call = delete_command_calls[-1]

    assert call.domain == remote.DOMAIN
    assert call.service == RemoteService.DELETE_COMMAND
    assert call.data[TargetKey.ENTITY_ID] == ENTITY_ID


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(remote, id="remote"),
        pytest.param(remote.const, id="remote.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(RemoteServiceArgument.ACTIVITY, "ATTR_", id="ATTR_ACTIVITY"),
        pytest.param(
            RemoteEntityStateAttribute.ACTIVITY_LIST, "ATTR_", id="ATTR_ACTIVITY_LIST"
        ),
        pytest.param(RemoteServiceArgument.ALTERNATIVE, "ATTR_", id="ATTR_ALTERNATIVE"),
        pytest.param(
            RemoteServiceArgument.COMMAND_TYPE, "ATTR_", id="ATTR_COMMAND_TYPE"
        ),
        pytest.param(
            RemoteEntityStateAttribute.CURRENT_ACTIVITY,
            "ATTR_",
            id="ATTR_CURRENT_ACTIVITY",
        ),
        pytest.param(RemoteServiceArgument.DELAY_SECS, "ATTR_", id="ATTR_DELAY_SECS"),
        pytest.param(RemoteServiceArgument.DEVICE, "ATTR_", id="ATTR_DEVICE"),
        pytest.param(RemoteServiceArgument.HOLD_SECS, "ATTR_", id="ATTR_HOLD_SECS"),
        pytest.param(RemoteServiceArgument.NUM_REPEATS, "ATTR_", id="ATTR_NUM_REPEATS"),
        pytest.param(RemoteServiceArgument.TIMEOUT, "ATTR_", id="ATTR_TIMEOUT"),
        pytest.param(
            RemoteService.DELETE_COMMAND, "SERVICE_", id="SERVICE_DELETE_COMMAND"
        ),
        pytest.param(
            RemoteService.LEARN_COMMAND, "SERVICE_", id="SERVICE_LEARN_COMMAND"
        ),
        pytest.param(RemoteService.SEND_COMMAND, "SERVICE_", id="SERVICE_SEND_COMMAND"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(RemoteServiceArgument.COMMAND, "ATTR_", id="ATTR_COMMAND"),
        pytest.param(RemoteService.TOGGLE, "SERVICE_", id="SERVICE_TOGGLE"),
        pytest.param(RemoteService.TURN_OFF, "SERVICE_", id="SERVICE_TURN_OFF"),
        pytest.param(RemoteService.TURN_ON, "SERVICE_", id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
    constant_prefix: str,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, remote, replacement, constant_prefix, "2028.2.0"
    )
