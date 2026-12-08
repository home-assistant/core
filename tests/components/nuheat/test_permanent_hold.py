"""Three-preset behavior with explicit schedule details, separate from HVAC mode."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer
from chemelex_nuheat import HoldUntilStatus, NuHeatClient, ScheduleMode, Thermostat
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import HVACMode
from homeassistant.components.nuheat.climate import NuHeatClimateEntity
from homeassistant.components.nuheat.const import (
    PRESET_PERMANENT_HOLD,
    PRESET_RUN,
    PRESET_TEMPORARY_HOLD,
)
from homeassistant.components.nuheat.coordinator import NuHeatCoordinator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .control_helpers import advance
from .test_integration import add_entity_state, coordinator_with, thermostat


def permanent(*, target: int = 2300, operating: int = 1) -> Thermostat:
    """Permanent."""
    return replace(
        thermostat(
            mode=3,
            raw_target_temperature=target,
            hold_until=None,
            hold_until_status=HoldUntilStatus.NULL,
        ),
        operating_mode=operating,
        schedule_mode=3,
    )


async def test_missing_schedule_details_do_not_silently_convert_hold_to_manual(
    hass: HomeAssistant,
) -> None:
    """Missing schedule details do not silently convert hold to manual."""
    value = replace(
        permanent(),
        operating_mode=None,
        schedule_mode=None,
        schedule_details_requested=True,
    )
    coordinator, api, _ = await coordinator_with(hass, value)
    entity = NuHeatClimateEntity(coordinator, "ABC123")
    with pytest.raises(ServiceValidationError):
        await entity.async_set_temperature(temperature=24)
    api.set_schedule_mode.assert_not_awaited()
    await entity.async_set_temperature(temperature=24, hvac_mode=HVACMode.HEAT)
    api.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.PERMANENT_HOLD, temperature=24, hold_until=None
    )
    await coordinator.async_shutdown()


@pytest.mark.usefixtures("socket_enabled")
async def test_real_client_and_entity_complete_four_control_roundtrip(
    hass: HomeAssistant,
    aiohttp_server: Callable[[], TestServer],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Real client and entity complete four control roundtrip."""
    state = {"mode": 1, "target": 2300, "operating": 1, "schedule": 1}
    writes = []

    def v2() -> dict[str, Any]:
        """V2."""
        return {
            "serialNumber": "ABC123",
            "name": "Synthetic thermostat",
            "currentTemperature": 2100,
            "online": True,
            "isHeating": False,
            "setPointTemperature": state["target"],
            "holdUntil": None,
            "mode": state["mode"],
            "errorState": None,
        }

    def v1() -> dict[str, Any]:
        """V1."""
        return {
            "serialNumber": "ABC123",
            "operatingMode": state["operating"],
            "scheduleMode": state["schedule"],
            "setPointTemp": state["target"],
            "holdSetPointDateTime": None,
            "online": True,
        }

    async def read(request: web.Request) -> web.Response:
        """Read."""
        item = v1() if "/v1/" in request.path else v2()
        return web.json_response(item if request.path.endswith("/ABC123") else [item])

    async def write(request: web.Request) -> web.Response:
        """Write."""
        body = await request.json()
        writes.append((request.path, body))
        if request.path == "/api/v1/Thermostat":
            assert set(body) == {"serialNumber", "setPointTemp", "scheduleMode"}
            assert body["scheduleMode"] == 3
            state.update(mode=3, target=body["setPointTemp"], operating=1, schedule=3)
        elif request.path.endswith("/Auto"):
            state.update(mode=1, target=2300, operating=1, schedule=1)
        elif request.path.endswith("/Hold"):
            state.update(mode=2, target=body["temperature"], operating=1, schedule=2)
        elif request.path.endswith("/Manual"):
            state.update(mode=3, target=body["temperature"], operating=2, schedule=3)
        else:
            raise AssertionError("Unexpected synthetic command")
        return web.Response(status=204)

    app = web.Application()
    for version in ("v1", "v2"):
        app.router.add_get(f"/api/{version}/Thermostat", read)
        app.router.add_get(f"/api/{version}/Thermostat/ABC123", read)
    app.router.add_put("/api/v1/Thermostat", write)
    app.router.add_put("/api/v2/Mode/{mode}", write)
    server = await aiohttp_server(app)

    async def token(_force: object) -> str:
        """Token."""
        return "synthetic-token"

    client = NuHeatClient(
        async_get_clientsession(hass),
        token,
        base_url=str(server.make_url("/")),
        include_schedule_details=True,
    )
    entry = MockConfigEntry(domain="nuheat", data={})
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    coordinator = NuHeatCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entity = NuHeatClimateEntity(coordinator, "ABC123")
    await add_entity_state(hass, entity, "climate.synthetic_roundtrip")
    assert entity.preset_mode == PRESET_RUN
    await entity.async_set_preset_mode(PRESET_PERMANENT_HOLD)
    await advance(hass, freezer, 2)
    assert (
        entity.preset_mode == PRESET_PERMANENT_HOLD
        and entity.hvac_mode is HVACMode.HEAT
    )
    await entity.async_set_temperature(temperature=24)
    await advance(hass, freezer, 2)
    assert (
        entity.native_target_temperature == 24
        and entity.preset_mode == PRESET_PERMANENT_HOLD
    )
    assert writes[-1] == (
        "/api/v1/Thermostat",
        {"serialNumber": "ABC123", "setPointTemp": 2400, "scheduleMode": 3},
    )
    await entity.async_set_preset_mode(PRESET_TEMPORARY_HOLD)
    await advance(hass, freezer, 2)
    assert entity.preset_mode == PRESET_TEMPORARY_HOLD
    await entity.async_set_preset_mode(PRESET_RUN)
    await advance(hass, freezer, 2)
    assert entity.preset_mode == PRESET_RUN
    await entity.async_turn_off()
    await advance(hass, freezer, 2)
    assert entity.hvac_mode is HVACMode.OFF and entity.native_target_temperature is None
    assert state["target"] == 500
    assert writes[-1] == (
        "/api/v2/Mode/Manual",
        {"serialNumber": "ABC123", "temperature": 500},
    )
    assert sum(path == "/api/v2/Mode/Manual" for path, _ in writes) == 1
    await entity.async_turn_on()
    await advance(hass, freezer, 2)
    assert entity.hvac_mode is HVACMode.AUTO and entity.preset_mode == PRESET_RUN
    assert (
        entity.unique_id == "ABC123"
        and entity.entity_id == "climate.synthetic_roundtrip"
    )
    assert hass.config_entries.async_get_entry(entry.entry_id) is entry
    await entity.async_will_remove_from_hass()
    await coordinator.async_shutdown()
