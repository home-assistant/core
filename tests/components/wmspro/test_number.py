"""Test the wmspro number support."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from wmspro.const import WMS_WebControl_pro_API_actionDescription as ACTION_DESC
from wmspro.destination import Action

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.wmspro.coordinator import SCAN_INTERVAL
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_config_entry, unload_config_entry


@pytest.mark.parametrize(
    "entity_id",
    [
        "number.zonwering_begane_grond_keuken_alle_raw_rotation",
        "number.zonwering_begane_grond_keuken_alle_minimum_rotation",
        "number.zonwering_begane_grond_keuken_alle_maximum_rotation",
    ],
)
@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
    entity_id: str,
) -> None:
    """Test that a number entity is created and updated correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get(entity_id)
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
    ("entity_id", "initial_value", "target_value", "num_action"),
    [
        ("number.zonwering_begane_grond_keuken_alle_raw_rotation", "0", "80", 1),
        ("number.zonwering_begane_grond_keuken_alle_minimum_rotation", "-75", "-50", 0),
        ("number.zonwering_begane_grond_keuken_alle_maximum_rotation", "75", "100", 0),
    ],
)
@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_set_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    mock_action_call: AsyncMock,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    initial_value: str,
    target_value: str,
    num_action: int,
) -> None:
    """Test that a number entity is created and value set correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert float(entity.state) == float(initial_value)

    with patch(
        "wmspro.destination.Destination.refresh",
        return_value=True,
    ):
        before_status = len(mock_hub_status.mock_calls)
        before_action = len(mock_action_call.mock_calls)

        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: entity.entity_id,
                NumberServiceArgument.VALUE: float(target_value),
            },
            blocking=True,
        )

        # Also move time to next update to trigger min/max rotation learning
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity = hass.states.get(entity_id)
        assert entity is not None
        assert float(entity.state) == float(target_value)
        assert len(mock_hub_status.mock_calls) == before_status
        assert len(mock_action_call.mock_calls) == before_action + num_action


@pytest.mark.parametrize(
    ("entity_id", "initial_value", "target_value"),
    [
        ("number.zonwering_begane_grond_keuken_alle_minimum_rotation", "-75", "-50"),
        ("number.zonwering_begane_grond_keuken_alle_maximum_rotation", "75", "100"),
    ],
)
@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_set_and_restore_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    entity_id: str,
    initial_value: str,
    target_value: str,
) -> None:
    """Test that a number entity is created, value set, and restored correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert float(entity.state) == float(initial_value)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            NumberServiceArgument.VALUE: float(target_value),
        },
        blocking=True,
    )

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert float(entity.state) == float(target_value)

    # Simulate restart by unloading and recreating the entity
    assert await unload_config_entry(hass, mock_config_entry)
    assert await setup_config_entry(hass, mock_config_entry)
    entity = hass.states.get(entity_id)
    assert entity is not None
    assert float(entity.state) == float(target_value)


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_update_handles_zero_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test update path when native value is zero."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_hub_status.mock_calls) == len(mock_hub_configuration.destinations)

    entity = hass.states.get(
        "number.zonwering_begane_grond_keuken_alle_minimum_rotation"
    )
    assert entity is not None

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            NumberServiceArgument.VALUE: 0.0,
        },
        blocking=True,
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity = hass.states.get(
        "number.zonwering_begane_grond_keuken_alle_minimum_rotation"
    )
    assert entity is not None
    assert float(entity.state) == 0.0


@pytest.mark.parametrize(
    ("rotation", "entity_id", "expected_value"),
    [
        (-100, "number.zonwering_begane_grond_keuken_alle_minimum_rotation", -100),
        (100, "number.zonwering_begane_grond_keuken_alle_maximum_rotation", 100),
    ],
)
@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_range_learning_is_persisted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    rotation: int,
    entity_id: str,
    expected_value: int,
) -> None:
    """Test that observed rotation expands and persists the learned range."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    dest = coordinator.hub.dests[413716]
    action = dest.action(ACTION_DESC.SlatRotate)
    action["rotation"] = rotation

    coordinator.async_update_listeners()
    entity = hass.states.get(entity_id)
    assert entity is not None
    assert float(entity.state) == expected_value

    await coordinator.async_refresh_destination(dest)
    assert await unload_config_entry(hass, mock_config_entry)
    assert await setup_config_entry(hass, mock_config_entry)

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert float(entity.state) == expected_value


@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_range_learning_does_not_rewrite_unchanged_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
) -> None:
    """Test that repeated notifications do not dirty unchanged range overrides."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    dest = coordinator.hub.dests[413716]
    action = dest.action(ACTION_DESC.SlatRotate)
    action["rotation"] = -100

    with patch.object(
        Action,
        "__setitem__",
        side_effect=Action.__setitem__,
        autospec=True,
    ) as action_setitem:
        coordinator.async_update_listeners()
        first_write_count = action_setitem.call_count
        coordinator.async_update_listeners()

    assert first_write_count == 1
    assert action_setitem.call_count == first_write_count


@pytest.mark.parametrize("rotation", [-75, 75])
@pytest.mark.parametrize(
    ("mock_hub_configuration", "mock_hub_status"),
    [("config_prod_slat_rotate.json", "status_prod_slat_rotate.json")],
    indirect=True,
)
async def test_number_range_learning_does_not_persist_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_hub_status: AsyncMock,
    rotation: int,
) -> None:
    """Test that observations matching fallback bounds are not persisted."""
    assert await setup_config_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    dest = coordinator.hub.dests[413716]
    action = dest.action(ACTION_DESC.SlatRotate)
    action["rotation"] = rotation

    with patch.object(
        Action,
        "__setitem__",
        side_effect=Action.__setitem__,
        autospec=True,
    ) as action_setitem:
        coordinator.async_update_listeners()

    action_setitem.assert_not_called()
