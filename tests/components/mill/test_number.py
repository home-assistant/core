"""Test Mill local heating power limits through Home Assistant."""

import asyncio
from datetime import timedelta
import math
from unittest.mock import MagicMock, patch

from aiohttp import ClientConnectionError, ClientResponseError, ContentTypeError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mill.const import CLOUD
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import setup_integration

ENTITY = "number.mill_heatergen3panel_heating_power_limit"
CLIMATE = "climate.mill_heatergen3panel"


async def set_value(hass: HomeAssistant, value: float) -> None:
    """Set the heating power limit through Home Assistant."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: ENTITY, NumberServiceArgument.VALUE: value},
        blocking=True,
    )


async def test_disabled_default(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Register the disabled number without polling or writing its setting."""
    entity = entity_registry.async_get(ENTITY)
    assert entity == snapshot
    assert entity.device_id == entity_registry.async_get(CLIMATE).device_id
    assert hass.states.get(ENTITY) is None
    mock_mill_local_client.fetch_limited_heating_power.assert_awaited_once()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()
    mock_mill_local_client.fetch_limited_heating_power.assert_awaited_once()
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()
    assert await hass.config_entries.async_unload(init_integration.entry_id)


@pytest.mark.parametrize(
    "local_model", ["Mill HeaterGen4Socket", "Mill HeaterGen3Socket", "Unknown model"]
)
@pytest.mark.parametrize("error_type", [ClientResponseError, ContentTypeError])
async def test_unsupported_endpoint(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
    error_type: type[ClientResponseError],
) -> None:
    """A missing endpoint creates no number and is not polled again."""
    mock_mill_local_client.fetch_limited_heating_power.side_effect = error_type(
        MagicMock(), (), status=404
    )
    await setup_integration(hass, mock_config_entry)
    assert not [
        e
        for e in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if e.domain == Platform.NUMBER
    ]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    mock_mill_local_client.fetch_limited_heating_power.assert_awaited_once()
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()


@pytest.mark.parametrize(
    "local_model", ["Mill HeaterGen4Panel", "panel heater gen. 3", "Unknown model"]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_supported_endpoint(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Discover support from the endpoint independently of the reported model."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.NUMBER, "mill", "aa:bb:cc:dd:ee:ff_limited_heating_power"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "65"
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()


@pytest.mark.parametrize(
    "error", [TimeoutError(), ClientResponseError(MagicMock(), (), status=503)]
)
async def test_discover_after_transient_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
    error: Exception,
) -> None:
    """Retry a failed capability read without blocking the climate entry."""
    mock_mill_local_client.fetch_limited_heating_power.side_effect = error
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(ENTITY) is None
    assert hass.states.get(CLIMATE).state == "heat"
    mock_mill_local_client.fetch_limited_heating_power.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get(ENTITY).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await hass.async_block_till_done()
    assert (
        len(
            [
                e
                for e in er.async_entries_for_config_entry(
                    entity_registry, mock_config_entry.entry_id
                )
                if e.domain == Platform.NUMBER
            ]
        )
        == 1
    )
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rejection_after_discovery(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A missing endpoint is retried once support is known."""
    mock_mill_local_client.fetch_limited_heating_power.side_effect = (
        ClientResponseError(MagicMock(), (), status=404)
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    mock_mill_local_client.fetch_limited_heating_power.side_effect = None
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_slow_endpoint(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A hanging limit read does not hold back the control status."""

    async def hang() -> int:
        await asyncio.Event().wait()
        return 65

    mock_mill_local_client.fetch_limited_heating_power.side_effect = hang
    mock_mill_local_client.fetch_heater_and_sensor_data.return_value = {
        **mock_mill_local_client.fetch_heater_and_sensor_data.return_value,
        "set_temperature": 18,
    }
    with patch(
        "homeassistant.components.mill.coordinator.LIMITED_HEATING_POWER_TIMEOUT", 0
    ):
        freezer.tick(timedelta(seconds=15))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(CLIMATE).attributes["temperature"] == 18
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_enabled_number(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Expose the real setting and poll external changes without startup writes."""
    assert hass.states.get(ENTITY) == snapshot
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()
    mock_mill_local_client.fetch_limited_heating_power.return_value = 37
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "37"
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    mock_mill_local_client.fetch_limited_heating_power.reset_mock()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done()
    mock_mill_local_client.fetch_limited_heating_power.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [10, 11, 12, 65, 99, 100])
async def test_set_power(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    value: int,
) -> None:
    """Write exact integer percentages and immediately read them back."""
    mock_mill_local_client.fetch_limited_heating_power.return_value = value
    await set_value(hass, value)
    mock_mill_local_client.set_limited_heating_power.assert_awaited_once_with(value)
    assert hass.states.get(ENTITY).state == str(value)
    mock_mill_local_client.fetch_limited_heating_power.return_value = 38
    await set_value(hass, 38)
    assert hass.states.get(ENTITY).state == "38"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [0, 9, 101, 11.5, math.nan, math.inf])
async def test_invalid_value(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    value: float,
) -> None:
    """Reject out-of-range or fractional values before any device write."""
    with pytest.raises(ServiceValidationError):
        await set_value(hass, value)
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [None, True, "50", 9, 101])
async def test_invalid_readback(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    value: int | str | None,
) -> None:
    """Invalid limit responses do not disable the climate entity."""
    mock_mill_local_client.fetch_limited_heating_power.return_value = value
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
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    error: Exception,
) -> None:
    """Read failures affect only the optional control and polling recovers."""
    mock_mill_local_client.fetch_limited_heating_power.side_effect = error
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=45))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(CLIMATE).state == "heat"
    mock_mill_local_client.fetch_limited_heating_power.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=90))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("error", [ClientConnectionError(), TimeoutError()])
async def test_write_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    error: Exception,
) -> None:
    """A failed write does not optimistically change the value."""
    mock_mill_local_client.set_limited_heating_power.side_effect = error
    with pytest.raises(HomeAssistantError, match="Could not set"):
        await set_value(hass, 20)
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("value", [65, None])
async def test_unconfirmed_write(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    value: int | None,
) -> None:
    """A mismatched or invalid readback fails the action."""
    mock_mill_local_client.fetch_limited_heating_power.return_value = value
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await set_value(hass, 20)


async def test_enabled_setting_survives_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reload an enabled number without resetting its device setting."""
    entity_registry.async_update_entity(ENTITY, disabled_by=None)
    assert await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "65"
    mock_mill_local_client.set_limited_heating_power.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_control_status_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_mill_local_client: MagicMock,
) -> None:
    """The number follows a shared coordinator failure and recovery."""
    mock_mill_local_client.fetch_heater_and_sensor_data.side_effect = (
        ClientConnectionError()
    )
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    mock_mill_local_client.fetch_heater_and_sensor_data.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "65"


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize("connection_type", [CLOUD])
async def test_no_cloud_local_controls(
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Do not add local controls to cloud devices."""
    entries = er.async_entries_for_config_entry(
        entity_registry, init_integration.entry_id
    )
    assert not [
        entry for entry in entries if entry.translation_key == "limited_heating_power"
    ]
