"""Test thermal system WebSocket compatibility."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import flush_store
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from homeassistant.components.energy import DOMAIN, data
from homeassistant.components.recorder import Recorder
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import STATE_UNAVAILABLE, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
async def setup_integration(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Set up Energy with Recorder."""
    assert await async_setup_component(hass, DOMAIN, {})


async def test_thermal_system_capability(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Discover the thermal system API and read empty preferences."""
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "energy/info"})
    info = await client.receive_json()
    assert info["success"]
    assert info["result"].get("thermal_systems") is True

    await client.send_json({"id": 2, "type": "energy/get_thermal_systems"})
    result = await client.receive_json()
    assert result["success"]
    assert result["result"] == {}


OUTPUT = "sensor.delivered_heat"
INPUT = "sensor.heating_electricity"
REPLACEMENT = "sensor.replacement"
DISTRICT = "sensor.district_heat"
GAS = "sensor.gas"
GRID = "sensor.grid"
WATER = "sensor.water"
UNLISTED = "sensor.unlisted"
NO_METADATA = "sensor.no_metadata"
POWER = "sensor.power"
NO_SUM = "sensor.no_sum"
ENERGY_ATTRIBUTES = {
    EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.ENERGY,
    EntityStateAttribute.UNIT_OF_MEASUREMENT: "kWh",
    SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
}


@pytest.fixture
def thermal_statistics() -> dict[str, tuple[str, bool]]:
    """Provide Recorder's available statistic types."""
    return {
        INPUT: ("kWh", True),
        REPLACEMENT: ("Wh", True),
        OUTPUT: ("kWh", True),
        DISTRICT: ("kWh", True),
        GRID: ("kWh", True),
        GAS: ("kWh", True),
        UNLISTED: ("kWh", True),
        POWER: ("W", True),
        NO_SUM: ("kWh", False),
    }


@pytest.fixture
async def configured_client(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    thermal_statistics: dict[str, tuple[str, bool]],
) -> AsyncIterator[MockHAClientWebSocket]:
    """Configure ordinary Energy sources and available electrical meters."""

    async def list_statistics(
        _hass: HomeAssistant, statistic_ids: set[str]
    ) -> list[dict[str, Any]]:
        return [
            {
                "statistic_id": stat,
                "statistics_unit_of_measurement": unit,
                "has_sum": has_sum,
            }
            for stat, (unit, has_sum) in thermal_statistics.items()
            if stat in statistic_ids
        ]

    with patch(
        "homeassistant.components.recorder.statistics.async_list_statistic_ids",
        new=AsyncMock(side_effect=list_statistics),
    ):
        for stat in (INPUT, REPLACEMENT):
            hass.states.async_set(stat, "12", ENERGY_ATTRIBUTES)
        client = await hass_ws_client(hass)
        prefs = await _command(
            client,
            "save_prefs",
            energy_sources=[
                {"type": kind, "stat_energy_from": stat}
                for kind, stat in (
                    ("heat", OUTPUT),
                    ("heat", DISTRICT),
                    ("grid", GRID),
                    ("gas", GAS),
                    ("water", WATER),
                )
            ],
            device_consumption=[
                {"stat_consumption": stat}
                for stat in (
                    INPUT,
                    REPLACEMENT,
                    OUTPUT,
                    DISTRICT,
                    GRID,
                    GAS,
                    NO_METADATA,
                    POWER,
                    NO_SUM,
                )
            ],
            fixed_costs=[
                {
                    "id": "standing_charge",
                    "type": "gas",
                    "name": "Standing charge",
                    "period": "month",
                    "number_amount": 2,
                }
            ],
        )
        assert prefs["success"], prefs
        yield client


async def _command(
    client: MockHAClientWebSocket, command: str, **fields: Any
) -> dict[str, Any]:
    """Send an Energy command and read its response."""
    await client.send_json_auto_id({"type": f"energy/{command}", **fields})
    return await client.receive_json()


async def _link_current(
    client: MockHAClientWebSocket, stat: str, output: str = OUTPUT
) -> dict[str, Any]:
    """Link using the revision returned by the read API."""
    systems = (await _command(client, "get_thermal_systems"))["result"]
    return await _set_link(
        client, stat, systems.get(output, {}).get("revision"), output
    )


async def _set_link(
    client: MockHAClientWebSocket,
    stat: str,
    revision: str | None = None,
    output: str = OUTPUT,
) -> dict[str, Any]:
    """Set a dedicated heating input."""
    return await _command(
        client,
        "mutate_thermal_system",
        output_statistic_id=output,
        revision=revision,
        action="set",
        input={"type": "electricity", "stat_consumption": stat},
    )


async def test_two_clients_and_store_reload(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    configured_client: MockHAClientWebSocket,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Isolate legacy saves and preserve pairing revisions across a Store reload."""
    legacy = await hass_ws_client(hass)
    prefs = (await _command(legacy, "get_prefs"))["result"]
    systems = (await _command(legacy, "get_thermal_systems"))["result"]
    assert systems[DISTRICT].keys() == {"revision"}
    first = (await _set_link(configured_client, INPUT, systems[OUTPUT]["revision"]))[
        "result"
    ]
    assert (await _command(legacy, "save_prefs", **prefs))["result"] == prefs
    assert (await _command(legacy, "get_prefs"))["result"] == prefs
    assert not (await _command(legacy, "save_prefs", thermal_systems={}))["success"]

    freezer.tick(60)
    same = (await _set_link(configured_client, INPUT, first["revision"]))["result"]
    assert same["revision"] != first["revision"]
    assert same["heating"] == first["heating"]
    stale = await _set_link(legacy, REPLACEMENT, first["revision"])
    assert stale["error"]["code"] == "conflict"
    replaced = (await _set_link(configured_client, REPLACEMENT, same["revision"]))[
        "result"
    ]
    assert replaced["heating"]["input"]["stat_consumption"] == REPLACEMENT
    assert replaced["heating"]["effective_from"] > first["heating"]["effective_from"]
    assert replaced["heating"]["status"] == "available"

    manager = await data.async_get_manager(hass)
    await flush_store(manager._store)
    assert (
        hass_storage[data.THERMAL_STORAGE_KEY]["data"][OUTPUT]["revision"]
        == replaced["revision"]
    )
    reloaded = data.EnergyManager(hass)
    await reloaded.async_initialize()
    assert await reloaded.async_get_thermal_systems() == {
        OUTPUT: replaced,
        DISTRICT: systems[DISTRICT],
    }
    assert reloaded.data == prefs
    assert (await _command(legacy, "get_prefs"))["result"] == prefs

    unlinked = (
        await _command(
            configured_client,
            "mutate_thermal_system",
            output_statistic_id=OUTPUT,
            revision=replaced["revision"],
            action="unlink",
        )
    )["result"]
    assert unlinked.keys() == {"revision"}
    assert (await _command(legacy, "save_prefs", **prefs))["result"] == prefs
    assert (await _command(legacy, "get_thermal_systems"))["result"] == {
        OUTPUT: unlinked,
        DISTRICT: systems[DISTRICT],
    }
    assert (await _set_link(legacy, INPUT))["error"]["code"] == "conflict"
    assert (await _set_link(legacy, INPUT, unlinked["revision"]))["success"]
    assert (await _set_link(configured_client, REPLACEMENT, replaced["revision"]))[
        "error"
    ]["code"] == "conflict"


@pytest.mark.parametrize(
    "replacement_sources",
    [
        pytest.param([], id="delete"),
        pytest.param(
            [
                {
                    "type": "heat",
                    "stat_energy_from": "sensor.new_heat",
                    "stat_cost": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                }
            ],
            id="retarget",
        ),
    ],
)
async def test_legacy_output_lifecycle(
    configured_client: MockHAClientWebSocket,
    replacement_sources: list[data.HeatSourceType],
) -> None:
    """Clear the attachment on heat deletion or retargeting."""
    client = configured_client
    prefs = (await _command(client, "get_prefs"))["result"]
    old = (await _link_current(client, INPUT))["result"]
    sources = [*replacement_sources, *prefs["energy_sources"][1:]]
    saved = (await _command(client, "save_prefs", energy_sources=sources))["result"]
    assert saved == {**prefs, "energy_sources": sources}
    systems = (await _command(client, "get_thermal_systems"))["result"]
    assert systems.keys() == {
        source["stat_energy_from"] for source in sources if source["type"] == "heat"
    }
    assert all(system.keys() == {"revision"} for system in systems.values())
    assert (await _command(client, "save_prefs", **prefs))["result"] == prefs
    current = (await _command(client, "get_thermal_systems"))["result"][OUTPUT]
    assert current.keys() == {"revision"}
    assert (await _set_link(client, INPUT, old["revision"]))["error"][
        "code"
    ] == "conflict"


@pytest.mark.parametrize(
    ("stat", "code"),
    [
        (UNLISTED, "not_configured"),
        (NO_METADATA, "unavailable"),
        (POWER, "invalid"),
        (NO_SUM, "invalid"),
        (OUTPUT, "ambiguous"),
        (DISTRICT, "ambiguous"),
        (GRID, "ambiguous"),
        (GAS, "ambiguous"),
    ],
)
async def test_invalid_input(
    configured_client: MockHAClientWebSocket, stat: str, code: str
) -> None:
    """Reject inputs without valid statistics or with ambiguous ownership."""
    messages = {
        "not_configured": "Add this meter as an individual electricity device in Energy settings first",
        "unavailable": "No recorded statistics are available for this heating input yet",
        "invalid": "Choose a heating input with valid cumulative electricity readings",
        "ambiguous": "Choose a dedicated electricity meter that is not already used by another source, device total, or Heat source link",
    }
    assert (await _link_current(configured_client, stat))["error"] == {
        "code": code,
        "message": messages[code],
    }


@pytest.mark.parametrize(
    "input_data",
    [
        {"type": "gas", "stat_consumption": INPUT},
        {"type": "electricity", "stat_consumption": ""},
        {"type": "electricity", "stat_consumption": INPUT, "extra": True},
    ],
)
async def test_invalid_payload(
    configured_client: MockHAClientWebSocket, input_data: dict[str, Any]
) -> None:
    """Reject unsupported input shapes."""
    response = await _command(
        configured_client,
        "mutate_thermal_system",
        output_statistic_id=OUTPUT,
        revision=None,
        action="set",
        input=input_data,
    )
    assert response["error"]["code"] == "invalid_format"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"action": "set"}, id="set-without-input"),
        pytest.param(
            {
                "action": "unlink",
                "input": {"type": "electricity", "stat_consumption": INPUT},
            },
            id="unlink-with-input",
        ),
    ],
)
async def test_action_input_mismatch(
    configured_client: MockHAClientWebSocket, payload: dict[str, Any]
) -> None:
    """Reject validly shaped messages with an incompatible action and input."""
    response = await _command(
        configured_client,
        "mutate_thermal_system",
        output_statistic_id=OUTPUT,
        revision=None,
        **payload,
    )
    assert response["error"] == {
        "code": "invalid_format",
        "message": "Set requires input and unlink forbids it",
    }


async def test_non_admin_can_read_only(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    configured_client: MockHAClientWebSocket,
) -> None:
    """Require admin privileges for thermal mutation."""
    assert (await _link_current(configured_client, INPUT))["success"]
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    assert OUTPUT in (await _command(reader, "get_thermal_systems"))["result"]
    assert (await _set_link(reader, REPLACEMENT))["error"]["code"] == "unauthorized"


async def test_recorder_exclusion_rejects_relink_but_keeps_existing_link(
    configured_client: MockHAClientWebSocket, recorder_mock: Recorder
) -> None:
    """Historical statistics alone do not make an excluded meter usable."""
    client = configured_client
    linked = (await _link_current(client, INPUT))["result"]
    with patch.object(
        recorder_mock, "entity_filter", lambda entity_id: entity_id != INPUT
    ):
        response = await _set_link(client, INPUT, linked["revision"])
        assert not response["success"]
        assert response["error"]["code"] == "invalid"
        current = (await _command(client, "get_thermal_systems"))["result"][OUTPUT]
        assert current == {
            **linked,
            "heating": {**linked["heating"], "status": "invalid"},
        }


async def test_link_offline_meter_with_statistics(
    hass: HomeAssistant, configured_client: MockHAClientWebSocket
) -> None:
    """An offline meter still being recorded can use its historical statistics."""
    hass.states.async_set(INPUT, STATE_UNAVAILABLE)
    response = await _link_current(configured_client, INPUT)
    assert response["success"]
    assert response["result"]["heating"]["status"] == "unavailable"


async def test_link_diagnostics(
    hass: HomeAssistant,
    configured_client: MockHAClientWebSocket,
    thermal_statistics: dict[str, tuple[str, bool]],
) -> None:
    """Retain the link when its input stops being usable."""
    client = configured_client
    linked = (await _link_current(client, INPUT))["result"]
    assert (await _link_current(client, INPUT, output=DISTRICT))["error"]["code"] == (
        "ambiguous"
    )
    hass.states.async_set(
        INPUT,
        "12",
        {**ENERGY_ATTRIBUTES, EntityStateAttribute.UNIT_OF_MEASUREMENT: "W"},
    )
    assert (await _command(client, "get_thermal_systems"))["result"][OUTPUT] == {
        **linked,
        "heating": {**linked["heating"], "status": "invalid"},
    }
    hass.states.async_set(INPUT, STATE_UNAVAILABLE)
    unavailable = (await _command(client, "get_thermal_systems"))["result"][OUTPUT]
    assert unavailable == {
        **linked,
        "heating": {**linked["heating"], "status": "unavailable"},
    }
    del thermal_statistics[INPUT]
    assert (await _command(client, "get_thermal_systems"))["result"][OUTPUT] == (
        unavailable
    )
    assert (await _command(client, "save_prefs", device_consumption=[]))["success"]
    removed = (await _command(client, "get_thermal_systems"))["result"][OUTPUT]
    assert removed == {
        **linked,
        "heating": {**linked["heating"], "status": "not_configured"},
    }


async def test_concurrent_mutations(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    configured_client: MockHAClientWebSocket,
) -> None:
    """Only one client can update from the same revision."""
    second = await hass_ws_client(hass)
    first = (await _link_current(configured_client, INPUT))["result"]
    succeeded, rejected = sorted(
        await asyncio.gather(
            _set_link(configured_client, INPUT, first["revision"]),
            _set_link(second, REPLACEMENT, first["revision"]),
        ),
        key=lambda response: not response["success"],
    )
    assert succeeded["success"]
    assert rejected["error"]["code"] == "conflict"
    assert (await _command(second, "get_thermal_systems"))["result"][OUTPUT] == (
        succeeded["result"]
    )


async def test_legacy_update_during_validation(hass: HomeAssistant) -> None:
    """Validate against the latest legacy preferences after Recorder yields."""
    manager = await data.async_get_manager(hass)
    sources: list[data.SourceType] = [
        {
            "type": "heat",
            "stat_energy_from": OUTPUT,
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": None,
        }
    ]
    await manager.async_update(
        {
            "energy_sources": sources,
            "device_consumption": [{"stat_consumption": INPUT}],
        }
    )
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    started = asyncio.Event()
    updated = asyncio.Event()

    async def list_statistics(
        _hass: HomeAssistant, statistic_ids: set[str]
    ) -> list[dict[str, Any]]:
        assert statistic_ids == {INPUT}
        started.set()
        await updated.wait()
        return [
            {
                "statistic_id": INPUT,
                "statistics_unit_of_measurement": "kWh",
                "has_sum": True,
            }
        ]

    with patch(
        "homeassistant.components.recorder.statistics.async_list_statistic_ids",
        new=AsyncMock(side_effect=list_statistics),
    ):
        mutation = asyncio.create_task(
            manager.async_mutate_thermal_system(
                OUTPUT,
                initial["revision"],
                {"type": "electricity", "stat_consumption": INPUT},
            )
        )
        await started.wait()
        await manager.async_update(
            {"energy_sources": sources, "device_consumption": []}
        )
        updated.set()
        with pytest.raises(data.ThermalSystemError) as err:
            await mutation

        assert err.value.code == "not_configured"
        assert await manager.async_get_thermal_systems() == {OUTPUT: initial}

        await manager.async_update(
            {
                "energy_sources": sources,
                "device_consumption": [{"stat_consumption": INPUT}],
            }
        )
        hass.states.async_set(INPUT, "12", ENERGY_ATTRIBUTES)
        linked = await manager.async_mutate_thermal_system(
            OUTPUT,
            initial["revision"],
            {"type": "electricity", "stat_consumption": INPUT},
        )
        assert linked["heating"]["status"] == "available"
        await flush_store(manager._store)

        reloaded = data.EnergyManager(hass)
        await reloaded.async_initialize()
        assert await reloaded.async_get_thermal_systems() == {OUTPUT: linked}
        assert reloaded.data == manager.data
