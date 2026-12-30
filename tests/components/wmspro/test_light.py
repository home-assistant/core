"""Test the wmspro light support."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.wmspro.const import DOMAIN
from homeassistant.components.wmspro.coordinator import SCAN_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import setup_config_entry


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_dimmer.json")],
    indirect=True,
)
async def test_light_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a light device is created correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "97358"), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry == snapshot


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_dimmer.json")],
    indirect=True,
)
async def test_light_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a light entity is created and updated correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get("light.terrasse_licht")
    assert entity is not None
    assert entity == snapshot

    before_status = len(mock_hub_status.mock_calls)

    # Move time to next update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(mock_hub_status.mock_calls) == before_status + len(
        mock_hub_configuration.destinations
    )


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status", "target_brightness"),
    [
        ("config_prod_awning_dimmer.json", "status_prod_dimmer.json", 1),
        ("config_prod_light_switch.json", "status_prod_light_switch.json", None),
    ],
    indirect=["mock_hub_configuration", "mock_hub_status"],
)
async def test_light_turn_on_and_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    mock_action_call: AsyncMock,
    target_brightness: int | None,
) -> None:
    """Test that a light entity is turned on and off correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get("light.terrasse_licht")
    assert entity is not None
    assert entity.state == STATE_OFF
    assert entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS) is None

    with patch(
        "wmspro.destination.Destination.refresh",
        return_value=True,
    ):
        before_status = len(mock_hub_status.mock_calls)
        before_action = len(mock_action_call.mock_calls)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity.entity_id},
            blocking=True,
        )

        entity = hass.states.get("light.terrasse_licht")
        assert entity is not None
        assert entity.state == STATE_ON
        assert (
            entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
            == target_brightness
        )
        assert len(mock_hub_status.mock_calls) == before_status
        assert len(mock_action_call.mock_calls) == before_action + 1

    with patch(
        "wmspro.destination.Destination.refresh",
        return_value=True,
    ):
        before_status = len(mock_hub_status.mock_calls)
        before_action = len(mock_action_call.mock_calls)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity.entity_id},
            blocking=True,
        )

        entity = hass.states.get("light.terrasse_licht")
        assert entity is not None
        assert entity.state == STATE_OFF
        assert entity.attributes.get(LightEntityStateAttribute.BRIGHTNESS) is None
        assert len(mock_hub_status.mock_calls) == before_status
        assert len(mock_action_call.mock_calls) == before_action + 1


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_awning_dimmer.json", "status_prod_dimmer.json")],
    indirect=True,
)
async def test_light_dimm_on_and_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    mock_action_call: AsyncMock,
) -> None:
    """Test that a light entity is dimmed on and off correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get("light.terrasse_licht")
    assert entity is not None
    assert entity.state == STATE_OFF
    assert entity.attributes[LightEntityStateAttribute.BRIGHTNESS] is None

    with patch(
        "wmspro.destination.Destination.refresh",
        return_value=True,
    ):
        before_status = len(mock_hub_status.mock_calls)
        before_action = len(mock_action_call.mock_calls)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity.entity_id},
            blocking=True,
        )

        entity = hass.states.get("light.terrasse_licht")
        assert entity is not None
        assert entity.state == STATE_ON
        assert entity.attributes[LightEntityStateAttribute.BRIGHTNESS] >= 1
        assert len(mock_hub_status.mock_calls) == before_status
        assert len(mock_action_call.mock_calls) == before_action + 1

    with patch(
        "wmspro.destination.Destination.refresh",
        return_value=True,
    ):
        before_status = len(mock_hub_status.mock_calls)
        before_action = len(mock_action_call.mock_calls)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity.entity_id,
                LightServiceArgument.BRIGHTNESS: 128,
            },
            blocking=True,
        )

        entity = hass.states.get("light.terrasse_licht")
        assert entity is not None
        assert entity.state == STATE_ON
        assert entity.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
        assert len(mock_hub_status.mock_calls) == before_status
        assert len(mock_action_call.mock_calls) == before_action + 1

    with patch(
        "wmspro.destination.Destination.refresh",
        return_value=True,
    ):
        before_status = len(mock_hub_status.mock_calls)
        before_action = len(mock_action_call.mock_calls)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity.entity_id},
            blocking=True,
        )

        entity = hass.states.get("light.terrasse_licht")
        assert entity is not None
        assert entity.state == STATE_OFF
        assert entity.attributes[LightEntityStateAttribute.BRIGHTNESS] is None
        assert len(mock_hub_status.mock_calls) == before_status
        assert len(mock_action_call.mock_calls) == before_action + 1
