"""Tests for Daikin climate commands and the target temperature step."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

from aiohttp import ServerDisconnectedError
from pydaikin.daikin_airbase import DaikinAirBase
from pydaikin.daikin_base import Appliance
from pydaikin.daikin_brp069 import DaikinBRP069
from pydaikin.daikin_brp072c import DaikinBRP072C
from pydaikin.daikin_brp084 import DaikinBRP084
from pydaikin.daikin_skyfi import DaikinSkyFi
from pydaikin.exceptions import (
    DaikinCommandRejected,
    DaikinException,
    DaikinVerificationError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_STEP,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_API_KEY,
    CONF_HOST,
    SERVICE_TURN_OFF,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import BRP069_HOST, BRP069_MAC, FakeBRP069, ZoneDevice, register_brp069


async def _async_setup(hass: HomeAssistant, zone_device: ZoneDevice) -> None:
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=zone_device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: zone_device.mac},
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ServerDisconnectedError(), "Server disconnected"),
        (DaikinException("rejected"), "rejected"),
        (TimeoutError(), "TimeoutError"),
    ],
)
async def test_set_hvac_mode_raises_a_clear_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    error: Exception,
    message: str,
) -> None:
    """A command the device doesn't take raises a translated error, not a crash."""
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        CLIMATE_DOMAIN, DOMAIN, zone_device.mac
    )
    assert entity_id is not None
    zone_device.set.side_effect = error

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: entity_id, "hvac_mode": HVACMode.HEAT},
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "error_communicating"
    assert err.value.translation_placeholders == {"error": message}


async def test_switch_command_raises_a_clear_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
) -> None:
    """Switches report a failed command the same way."""
    await _async_setup(hass, zone_device)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{zone_device.mac}-zone0"
    )
    assert entity_id is not None
    zone_device.set_zone.side_effect = ServerDisconnectedError()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )

    assert err.value.translation_key == "error_communicating"


async def _setup_brp069(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    fake: FakeBRP069,
    entry: MockConfigEntry | None = None,
) -> MockConfigEntry:
    register_brp069(aioclient_mock, fake)
    if entry is None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=BRP069_MAC,
            data={CONF_HOST: BRP069_HOST, KEY_MAC: BRP069_MAC},
        )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _climate(hass: HomeAssistant) -> str:
    return hass.states.async_entity_ids(CLIMATE_DOMAIN)[0]


def _step(hass: HomeAssistant) -> float:
    return hass.states.get(_climate(hass)).attributes[ATTR_TARGET_TEMP_STEP]


async def _set_temperature(hass: HomeAssistant, temperature: float) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: _climate(hass), ATTR_TEMPERATURE: temperature},
        blocking=True,
    )


async def _set_hvac_mode(hass: HomeAssistant, hvac_mode: HVACMode) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: _climate(hass), ATTR_HVAC_MODE: hvac_mode},
        blocking=True,
    )


@pytest.mark.usefixtures("brp069_factory")
async def test_half_degree_is_offered_and_confirmed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A BRP069 offers 0.5 °C and keeps it once a half degree reads back."""
    fake = FakeBRP069(half_degree=True)
    entry = await _setup_brp069(hass, aioclient_mock, fake)
    assert _step(hass) == 0.5

    await _set_temperature(hass, 22.5)

    assert fake.writes == ["22.5"]
    assert hass.states.get(_climate(hass)).attributes[ATTR_TEMPERATURE] == 22.5
    assert _step(hass) == 0.5
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"


@pytest.mark.usefixtures("brp069_factory")
async def test_rejected_half_degree_falls_back_to_whole_degrees(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A rejected half degree is set as the next whole degree; the step is 1 °C."""
    fake = FakeBRP069(half_degree=False)
    entry = await _setup_brp069(hass, aioclient_mock, fake)

    await _set_temperature(hass, 22.5)

    assert fake.writes == ["22.5", "23"]
    assert hass.states.get(_climate(hass)).attributes[ATTR_TEMPERATURE] == 23
    assert _step(hass) == 1.0
    assert entry.runtime_data.device.target_temperature_step_status == "inferred"


@pytest.mark.usefixtures("brp069_factory")
async def test_inferred_step_is_confirmed_by_an_accepted_half_degree(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An accepted half degree after a fallback switches back to 0.5 °C."""
    fake = FakeBRP069(half_degree=False)
    entry = await _setup_brp069(hass, aioclient_mock, fake)
    await _set_temperature(hass, 22.5)
    assert _step(hass) == 1.0

    fake.half_degree = True
    await _set_temperature(hass, 21.5)

    assert fake.writes == ["22.5", "23", "21.5"]
    assert _step(hass) == 0.5
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"


@pytest.mark.usefixtures("brp069_factory")
@pytest.mark.parametrize("half_degree", [True, False])
async def test_whole_degree_commands_learn_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, half_degree: bool
) -> None:
    """Whole degrees are sent once, unchanged, and prove no step."""
    fake = FakeBRP069(half_degree=half_degree)
    entry = await _setup_brp069(hass, aioclient_mock, fake)

    await _set_temperature(hass, 23)

    assert fake.writes == ["23"]
    assert _step(hass) == 0.5
    assert entry.runtime_data.device.target_temperature_step_status == "unknown"


@pytest.mark.usefixtures("brp069_factory")
async def test_rejection_outside_fallback_range_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Outside 18-30 °C a rejected half degree fails instead of guessing."""
    fake = FakeBRP069(half_degree=False)
    entry = await _setup_brp069(hass, aioclient_mock, fake)

    with pytest.raises(HomeAssistantError) as err:
        await _set_temperature(hass, 17.5)

    assert err.value.translation_key == "error_communicating"
    assert isinstance(err.value.__cause__, DaikinCommandRejected)
    assert fake.writes == ["17.5"]
    assert entry.runtime_data.device.target_temperature_step_status == "unknown"
    assert _step(hass) == 0.5


@pytest.mark.usefixtures("brp069_factory")
async def test_confirmed_step_survives_a_failed_verification(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """After 0.5 °C is confirmed, a clamped half degree fails but keeps 0.5 °C."""
    fake = FakeBRP069(half_degree=True, clamp=(10, 30))
    entry = await _setup_brp069(hass, aioclient_mock, fake)
    await _set_temperature(hass, 22.5)

    with pytest.raises(HomeAssistantError) as err:
        await _set_temperature(hass, 30.5)

    assert isinstance(err.value.__cause__, DaikinVerificationError)
    assert fake.stemp == "30.0"
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"
    assert _step(hass) == 0.5


@pytest.mark.usefixtures("brp069_factory")
async def test_confirmed_step_never_falls_back(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A later rejection does not turn a confirmed 0.5 °C into 1 °C."""
    fake = FakeBRP069(half_degree=True)
    entry = await _setup_brp069(hass, aioclient_mock, fake)
    await _set_temperature(hass, 22.5)

    fake.half_degree = False
    with pytest.raises(HomeAssistantError) as err:
        await _set_temperature(hass, 23.5)

    assert isinstance(err.value.__cause__, DaikinCommandRejected)
    assert fake.writes == ["22.5", "23.5"]
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"
    assert _step(hass) == 0.5


@pytest.mark.usefixtures("brp069_factory")
@pytest.mark.parametrize(
    ("mode", "hvac_mode"),
    [("6", HVACMode.FAN_ONLY), ("2", HVACMode.DRY)],
)
@pytest.mark.parametrize("echo_stemp", [False, True])
@pytest.mark.parametrize("half_degree", [True, False])
async def test_half_degree_in_mode_without_setpoint_learns_nothing(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mode: str,
    hvac_mode: HVACMode,
    echo_stemp: bool,
    half_degree: bool,
) -> None:
    """Fan and dry mode prove no resolution and never fall back to whole degrees.

    Adapters report stemp as M or -- there; echo_stemp covers a number.
    """
    fake = FakeBRP069(half_degree=half_degree)
    fake.echo_stemp = echo_stemp
    entry = await _setup_brp069(hass, aioclient_mock, fake)
    await _set_hvac_mode(hass, hvac_mode)
    assert fake.mode == mode
    fake.writes.clear()

    if half_degree:
        await _set_temperature(hass, 22.5)
    else:
        with pytest.raises(HomeAssistantError) as err:
            await _set_temperature(hass, 22.5)
        assert isinstance(err.value.__cause__, DaikinCommandRejected)

    assert fake.writes == ["22.5"]
    assert entry.runtime_data.device.target_temperature_step_status == "unknown"
    assert _step(hass) == 0.5


@pytest.mark.usefixtures("brp069_factory")
async def test_half_degree_with_mode_change_never_falls_back(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A rejected half degree sent together with a mode is not retried."""
    fake = FakeBRP069(half_degree=False)
    entry = await _setup_brp069(hass, aioclient_mock, fake)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {
                ATTR_ENTITY_ID: _climate(hass),
                ATTR_TEMPERATURE: 22.5,
                ATTR_HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )

    assert isinstance(err.value.__cause__, DaikinCommandRejected)
    assert fake.writes == ["22.5"]
    assert entry.runtime_data.device.target_temperature_step_status == "unknown"


@pytest.mark.usefixtures("brp069_factory")
async def test_concurrent_half_degree_requests(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Two half degrees requested at once are serialized and both fall back."""
    fake = FakeBRP069(half_degree=False)
    entry = await _setup_brp069(hass, aioclient_mock, fake)

    await asyncio.gather(_set_temperature(hass, 22.5), _set_temperature(hass, 24.5))

    assert fake.writes in (
        ["22.5", "23", "24.5", "25"],
        ["24.5", "25", "22.5", "23"],
    )
    assert fake.stemp == fake.writes[-1]
    assert entry.runtime_data.device.target_temperature_step_status == "inferred"
    assert _step(hass) == 1.0


@pytest.mark.usefixtures("brp069_factory")
@pytest.mark.parametrize(
    ("mode_first", "writes"),
    [(False, ["22.5", "25.0"]), (True, ["25.0", "22.5"])],
)
async def test_temperature_and_mode_change_in_either_order(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mode_first: bool,
    writes: list[str],
) -> None:
    """A half degree before or after a mode change is confirmed.

    pydaikin serializes commands, so these two orders are the only outcomes.
    """
    fake = FakeBRP069(half_degree=True)
    entry = await _setup_brp069(hass, aioclient_mock, fake)
    commands = [_set_temperature(hass, 22.5), _set_hvac_mode(hass, HVACMode.COOL)]

    for command in reversed(commands) if mode_first else commands:
        await command

    # The mode change sends the cool setpoint the adapter remembers (dt3)
    assert fake.writes == writes
    assert fake.mode == "3"
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"


@pytest.mark.usefixtures("brp069_factory")
async def test_communication_error_while_learning(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A lost write learns nothing; the next half degree learns normally."""
    fake = FakeBRP069(half_degree=True)
    entry = await _setup_brp069(hass, aioclient_mock, fake)

    fake.fail_writes = ServerDisconnectedError()
    with pytest.raises(HomeAssistantError) as err:
        await _set_temperature(hass, 22.5)
    assert err.value.translation_key == "error_communicating"
    assert entry.runtime_data.device.target_temperature_step_status == "unknown"
    assert _step(hass) == 0.5

    fake.fail_writes = None
    await _set_temperature(hass, 22.5)
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"


async def test_fixed_step_entities(
    hass: HomeAssistant, zone_device: ZoneDevice
) -> None:
    """Adapters with a fixed step and zone entities keep whole degrees."""
    await _async_setup(hass, zone_device)

    entity_ids = hass.states.async_entity_ids(CLIMATE_DOMAIN)
    assert len(entity_ids) == 2
    for entity_id in entity_ids:
        assert hass.states.get(entity_id).attributes[ATTR_TARGET_TEMP_STEP] == 1


@pytest.mark.parametrize(
    ("adapter", "args", "mode"),
    [
        (DaikinAirBase, (), "1"),
        (DaikinBRP084, (), "hot"),
        (DaikinSkyFi, ("password",), "2"),
    ],
    ids=["airbase", "brp084", "skyfi"],
)
async def test_fixed_step_adapter_entities(
    hass: HomeAssistant,
    adapter: type[Appliance],
    args: tuple[str, ...],
    mode: str,
) -> None:
    """The real AirBase, BRP084 and SkyFi classes keep 1 °C and their commands.

    Only their I/O is replaced; the step comes from the pydaikin class.
    """

    async def _factory(host: str, session: Any, **kwargs: Any) -> Appliance:
        device = adapter(host, session, *args)
        device.values.update(
            {"mac": BRP069_MAC, "pow": "1", "mode": mode, "stemp": "22", "htemp": "21"}
        )
        device.update_status = AsyncMock()
        device.set = AsyncMock()
        return device

    # None of them sends setpoints through the learning BRP069.set()
    assert adapter.set is not DaikinBRP069.set
    with patch("homeassistant.components.daikin.DaikinFactory", side_effect=_factory):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=BRP069_MAC,
            data={CONF_HOST: BRP069_HOST, KEY_MAC: BRP069_MAC},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert _step(hass) == 1

    await _set_temperature(hass, 22.5)

    entry.runtime_data.device.set.assert_awaited_once_with({"stemp": "22.5"})
    assert _step(hass) == 1


def test_brp072c_inherits_the_step_learning() -> None:
    """BRP072C changes transport only; step and learning are BRP069's."""
    for name in (
        "TARGET_TEMPERATURE_STEP",
        "WHOLE_DEGREE_FALLBACK_RANGE",
        "target_temperature_step",
        "target_temperature_step_status",
        "set",
        "_set_control_info",
        "_may_fall_back",
        "_apply_whole_degree_fallback",
        "_verify_stemp",
    ):
        assert getattr(DaikinBRP072C, name) is getattr(DaikinBRP069, name), name


async def test_brp072c_learns_the_step_over_https(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A BRP072C found by the real factory learns the step like a BRP069."""
    fake = FakeBRP069(half_degree=False)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BRP069_MAC,
        data={CONF_HOST: BRP069_HOST, KEY_MAC: BRP069_MAC, CONF_API_KEY: "key"},
    )
    # The factory's UDP discovery lookup is the only part not routed to the fake
    with patch("pydaikin.factory.get_name", return_value=None):
        entry = await _setup_brp069(hass, aioclient_mock, fake, entry)
    assert isinstance(entry.runtime_data.device, DaikinBRP072C)
    assert _step(hass) == 0.5

    await _set_temperature(hass, 22.5)
    assert fake.writes == ["22.5", "23"]
    assert _step(hass) == 1.0

    fake.half_degree = True
    await _set_temperature(hass, 21.5)
    assert entry.runtime_data.device.target_temperature_step_status == "confirmed"
    assert _step(hass) == 0.5
    urls = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert any(url.endswith("/common/register_terminal?key=key") for url in urls)
    assert all(url.startswith("https://") for url in urls)
