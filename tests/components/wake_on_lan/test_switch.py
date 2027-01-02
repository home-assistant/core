"""The tests for the wake on lan switch platform."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components import switch
from homeassistant.components.switch import SwitchService
from homeassistant.components.wake_on_lan.switch import WolSwitch
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component


@pytest.mark.parametrize(
    ("name_config", "entity_id", "expected_name"),
    [
        pytest.param({}, "switch.wake_on_lan", "Wake on LAN", id="default_name"),
        pytest.param({"name": "My PC"}, "switch.my_pc", "My PC", id="custom_name"),
    ],
)
async def test_entity_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    name_config: dict[str, str],
    entity_id: str,
    expected_name: str,
) -> None:
    """Test the switch is named after the configured name."""
    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
                **name_config,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == expected_name

    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.has_entity_name
    assert entry.original_name == expected_name


async def test_valid_hostname(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test with valid hostname."""
    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
                "host": "validhostname",
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF

    with patch("homeassistant.components.wake_on_lan.switch.sp.call", return_value=0):
        await hass.services.async_call(
            switch.DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
            blocking=True,
        )
        await hass.async_block_till_done()

        state = hass.states.get("switch.wake_on_lan")
        assert state.state == STATE_ON

        await hass.services.async_call(
            switch.DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
            blocking=True,
        )
        await hass.async_block_till_done()

        state = hass.states.get("switch.wake_on_lan")
        assert state.state == STATE_ON


async def test_broadcast_config_ip_and_port(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test with broadcast address and broadcast port config."""
    mac = "00:01:02:03:04:05"
    broadcast_address = "255.255.255.255"
    port = 999

    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": mac,
                "broadcast_address": broadcast_address,
                "broadcast_port": port,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF

    await hass.services.async_call(
        switch.DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
        blocking=True,
    )

    mac = dr.format_mac(mac)
    mock_send_magic_packet.assert_called_with(
        mac, ip_address=broadcast_address, port=port
    )


async def test_broadcast_config_ip(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test with only broadcast address."""

    mac = "00:01:02:03:04:05"
    broadcast_address = "255.255.255.255"

    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": mac,
                "broadcast_address": broadcast_address,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF

    await hass.services.async_call(
        switch.DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
        blocking=True,
    )

    mac = dr.format_mac(mac)
    mock_send_magic_packet.assert_called_with(mac, ip_address=broadcast_address)


async def test_broadcast_config_port(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test with only broadcast port config."""

    mac = "00:01:02:03:04:05"
    port = 999

    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {"switch": {"platform": "wake_on_lan", "mac": mac, "broadcast_port": port}},
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF

    await hass.services.async_call(
        switch.DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
        blocking=True,
    )

    mac = dr.format_mac(mac)
    mock_send_magic_packet.assert_called_with(mac, port=port)


async def test_off_script(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test with turn off script."""

    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
                "host": "validhostname",
                "turn_off": {"service": "shell_command.turn_off_target"},
            }
        },
    )
    await hass.async_block_till_done()
    calls = async_mock_service(hass, "shell_command", "turn_off_target")

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF

    with patch("homeassistant.components.wake_on_lan.switch.sp.call", return_value=0):
        await hass.services.async_call(
            switch.DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
            blocking=True,
        )
        await hass.async_block_till_done()

        state = hass.states.get("switch.wake_on_lan")
        assert state.state == STATE_ON
        assert len(calls) == 0

    with patch("homeassistant.components.wake_on_lan.switch.sp.call", return_value=1):
        await hass.services.async_call(
            switch.DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
            blocking=True,
        )
        await hass.async_block_till_done()

        state = hass.states.get("switch.wake_on_lan")
        assert state.state == STATE_OFF
        assert len(calls) == 1


@pytest.mark.parametrize(
    ("off_action", "error"),
    [
        pytest.param(
            {"device_id": "abcd", "domain": "non_existing", "type": "turn_off"},
            "Integration 'non_existing' not found",
            id="device_action_unknown_domain",
        ),
        pytest.param(
            {
                "condition": "device",
                "device_id": "abcd",
                "domain": "non_existing",
                "type": "is_on",
            },
            "Integration 'non_existing' not found",
            id="device_condition_unknown_domain",
        ),
        pytest.param(
            {"wait_for_trigger": {"trigger": "non_existing"}},
            "Invalid trigger 'non_existing' specified",
            id="wait_for_trigger_unknown_platform",
        ),
    ],
)
@pytest.mark.usefixtures("mock_send_magic_packet")
async def test_invalid_off_script(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    off_action: dict[str, Any],
    error: str,
) -> None:
    """Test the switch is not set up when the turn off actions are invalid."""
    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
                "host": "validhostname",
                "turn_off": off_action,
            }
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get("switch.wake_on_lan") is None
    assert "Invalid turn_off for Wake on LAN" in caplog.text
    assert error in caplog.text


async def test_no_hostname_state(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test that the state updates if we do not pass in a hostname."""

    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF

    await hass.services.async_call(
        switch.DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_ON

    await hass.services.async_call(
        switch.DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.wake_on_lan")
    assert state.state == STATE_OFF


async def test_remove_unloads_off_script(
    hass: HomeAssistant, mock_send_magic_packet: AsyncMock
) -> None:
    """Test that removing the WOL switch unloads the off script."""
    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
                "host": "validhostname",
                "turn_off": {"service": "shell_command.turn_off_target"},
            }
        },
    )
    await hass.async_block_till_done()

    entity = hass.data[switch.DOMAIN].get_entity("switch.wake_on_lan")
    assert isinstance(entity, WolSwitch)
    assert entity._off_script is not None

    with (
        patch.object(
            entity._off_script,
            "async_stop",
            wraps=entity._off_script.async_stop,
        ) as stop_mock,
        patch.object(
            entity._off_script,
            "async_unload",
            wraps=entity._off_script.async_unload,
        ) as unload_mock,
    ):
        await entity.async_remove()
        await hass.async_block_till_done()

    stop_mock.assert_called_once()
    unload_mock.assert_called_once()


async def test_changed_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_send_magic_packet: AsyncMock,
) -> None:
    """Test that the WOL switch still works after its entity_id is changed."""
    assert await async_setup_component(
        hass,
        switch.DOMAIN,
        {
            "switch": {
                "platform": "wake_on_lan",
                "mac": "00-01-02-03-04-05",
                "host": "validhostname",
                "turn_off": {"service": "shell_command.turn_off_target"},
            }
        },
    )
    await hass.async_block_till_done()
    calls = async_mock_service(hass, "shell_command", "turn_off_target")

    state = hass.states.get("switch.wake_on_lan")
    assert state is not None

    # Turn off should work
    with patch("homeassistant.components.wake_on_lan.switch.sp.call", return_value=1):
        await hass.services.async_call(
            switch.DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.wake_on_lan"},
            blocking=True,
        )
        await hass.async_block_till_done()
    assert len(calls) == 1

    entity = hass.data[switch.DOMAIN].get_entity("switch.wake_on_lan")
    assert isinstance(entity, WolSwitch)
    assert entity._off_script is not None

    # Change entity_id while loaded
    with (
        patch.object(
            entity._off_script,
            "async_stop",
            wraps=entity._off_script.async_stop,
        ) as stop_mock,
        patch.object(
            entity._off_script,
            "async_unload",
            wraps=entity._off_script.async_unload,
        ) as unload_mock,
    ):
        entity_registry.async_update_entity(
            "switch.wake_on_lan", new_entity_id="switch.custom_wol"
        )
        await hass.async_block_till_done()

    # The entity is not removed, so the off script is neither stopped nor unloaded
    stop_mock.assert_not_called()
    unload_mock.assert_not_called()
    assert hass.states.get("switch.wake_on_lan") is None

    # Turn off should still work after entity_id change
    with patch("homeassistant.components.wake_on_lan.switch.sp.call", return_value=1):
        await hass.services.async_call(
            switch.DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.custom_wol"},
            blocking=True,
        )
        await hass.async_block_till_done()
    assert len(calls) == 2
