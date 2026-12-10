"""Test Mill local heating power limits through Home Assistant."""

from datetime import timedelta
import math
from unittest.mock import AsyncMock

from aiohttp import ClientConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

ENTITY = "number.mill_heatergen3panel_heating_power_limit"
CLIMATE = "climate.mill_heatergen3panel"


async def test_disabled_default(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Register the optional number without polling or applying a default."""
    entity = entity_registry.async_get(ENTITY)
    assert entity == snapshot
    assert entity.device_id == entity_registry.async_get(CLIMATE).device_id
    assert hass.states.get(ENTITY) is None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
    await hass.async_block_till_done()
    mock_local_api.fetch_limited_heating_power.assert_not_awaited()
    mock_local_api.set_limited_heating_power.assert_not_awaited()
    assert await hass.config_entries.async_unload(setup_local.entry_id)


@pytest.mark.parametrize("model", ["Mill HeaterGen4Socket", "MillOilHeater", "Unknown"])
async def test_unsupported_model(
    hass: HomeAssistant,
    mock_local_entry: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_registry: er.EntityRegistry,
    model: str,
) -> None:
    """Only offer the panel percentage API on the verified model family."""
    mock_local_api.name = model
    mock_local_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_local_entry.entry_id)
    await hass.async_block_till_done()
    assert not [
        e
        for e in er.async_entries_for_config_entry(
            entity_registry, mock_local_entry.entry_id
        )
        if e.domain == Platform.NUMBER
    ]
    mock_local_api.fetch_limited_heating_power.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_enabled_number(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Expose the real setting and poll external changes without startup writes."""
    assert hass.states.get(ENTITY) == snapshot
    mock_local_api.set_limited_heating_power.assert_not_awaited()
    mock_local_api.fetch_limited_heating_power.return_value = 37
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "37"
    assert await hass.config_entries.async_unload(setup_local.entry_id)
    mock_local_api.fetch_limited_heating_power.reset_mock()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done()
    mock_local_api.fetch_limited_heating_power.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [10, 11, 12, 65, 99, 100])
async def test_set_power(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    value: int,
) -> None:
    """Write exact integer percentages and immediately read them back."""
    mock_local_api.fetch_limited_heating_power.return_value = value
    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {ATTR_ENTITY_ID: ENTITY, "value": value},
        blocking=True,
    )
    mock_local_api.set_limited_heating_power.assert_awaited_once_with(value)
    assert hass.states.get(ENTITY).state == str(value)
    mock_local_api.fetch_limited_heating_power.return_value = 38
    await hass.services.async_call(
        NUMBER_DOMAIN,
        "set_value",
        {ATTR_ENTITY_ID: ENTITY, "value": 38},
        blocking=True,
    )
    assert hass.states.get(ENTITY).state == "38"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [0, 9, 101, 11.5, math.nan, math.inf])
async def test_invalid_value(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    value: float,
) -> None:
    """Reject out-of-range or fractional values before any device write."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            "set_value",
            {ATTR_ENTITY_ID: ENTITY, "value": value},
            blocking=True,
        )
    mock_local_api.set_limited_heating_power.assert_not_awaited()
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [None, True, "50", 9, 101])
async def test_invalid_readback(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    value: int | str | None,
) -> None:
    """Invalid limit responses do not disable the climate entity."""
    mock_local_api.fetch_limited_heating_power.return_value = value
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(CLIMATE).state == "heat"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "error",
    [
        ClientConnectionError(),
        TimeoutError(),
        KeyError("limited_heating_power"),
        TypeError(),
        ValueError(),
    ],
)
async def test_read_failure_and_recovery(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    error: Exception,
) -> None:
    """Read failures affect only the optional control and polling recovers."""
    mock_local_api.fetch_limited_heating_power.side_effect = error
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(CLIMATE).state == "heat"
    mock_local_api.fetch_limited_heating_power.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=90))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("error", [ClientConnectionError(), TimeoutError()])
async def test_write_failure(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    error: Exception,
) -> None:
    """A failed write does not optimistically change the value."""
    mock_local_api.set_limited_heating_power.side_effect = error
    with pytest.raises(HomeAssistantError, match="Could not set"):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            "set_value",
            {ATTR_ENTITY_ID: ENTITY, "value": 20},
            blocking=True,
        )
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [65, None])
async def test_unconfirmed_write(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    value: int | None,
) -> None:
    """A mismatched or invalid readback fails the action."""
    mock_local_api.fetch_limited_heating_power.return_value = value
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            "set_value",
            {ATTR_ENTITY_ID: ENTITY, "value": 20},
            blocking=True,
        )


async def test_enabled_setting_survives_reload(
    hass: HomeAssistant,
    setup_local: MockConfigEntry,
    mock_local_api: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reload an enabled number without resetting its device setting."""
    entity_registry.async_update_entity(ENTITY, disabled_by=None)
    assert await hass.config_entries.async_reload(setup_local.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "65"
    mock_local_api.set_limited_heating_power.assert_not_awaited()
