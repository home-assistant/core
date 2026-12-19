"""Tests for YoLink device actions."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import (
    ATTR_DEVICE_MULTI_OUTLET,
    ATTR_DEVICE_OUTLET,
    ATTR_DEVICE_SPRINKLER,
    ATTR_DEVICE_THERMOSTAT,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.exception import (
    YoLinkAuthFailError,
    YoLinkClientError,
    YoLinkConnectionError,
)
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_ON,
    PRESET_ECO,
    PRESET_NONE,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.yolink.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_OPEN,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

pytestmark = pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")

OUTLET = (ATTR_DEVICE_OUTLET, "YS6602-UC", {"state": "close"})
SPRINKLER = (
    ATTR_DEVICE_SPRINKLER,
    "YS4101-UC",
    {"state": {"mode": "auto", "watering": {"left": 20, "total": 20}}},
)

CLIMATE_ENTITY = "climate.test_device"
OUTLET_ENTITY = "switch.test_device"


def _thermostat(eco_mode: str) -> tuple[str, str, dict[str, dict[str, str]]]:
    """Return thermostat data with the given Eco mode."""
    return (
        ATTR_DEVICE_THERMOSTAT,
        "YS4002-UC",
        {"state": {"mode": "heat", "fan": FAN_AUTO}, "eco": {"mode": eco_mode}},
    )


@pytest.fixture
async def mock_execute(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    request: pytest.FixtureRequest,
) -> AsyncMock:
    """Load a real YoLink device with a mocked HTTP client."""
    device_type, model, state = request.param
    execute = AsyncMock(
        return_value=BRDP(
            code="000000",
            data={"state": state, "reportAt": dt_util.utcnow().isoformat()},
        )
    )
    client = MagicMock(spec=YoLinkHttpClient, execute=execute)
    device = create_device(
        YoLinkDeviceMode(
            deviceId="test-device",
            name="Test Device",
            token="test-token",
            type=device_type,
            modelName=model,
        ),
        client,
    )
    assert device is not None
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    execute.reset_mock()
    return execute


@pytest.mark.parametrize(
    ("mock_execute", "action", "argument", "initial", "value", "method", "params"),
    [
        pytest.param(
            _thermostat("off"),
            ClimateService.SET_FAN_MODE,
            ClimateServiceArgument.FAN_MODE,
            FAN_AUTO,
            FAN_ON,
            "Thermostat.setState",
            {"fan": "on"},
            id="fan",
        ),
        pytest.param(
            _thermostat("off"),
            ClimateService.SET_PRESET_MODE,
            ClimateServiceArgument.PRESET_MODE,
            PRESET_NONE,
            PRESET_ECO,
            "Thermostat.setECO",
            {"mode": "on"},
            id="eco-on",
        ),
        pytest.param(
            _thermostat("on"),
            ClimateService.SET_PRESET_MODE,
            ClimateServiceArgument.PRESET_MODE,
            PRESET_ECO,
            PRESET_NONE,
            "Thermostat.setECO",
            {"mode": "off"},
            id="eco-off",
        ),
    ],
    indirect=["mock_execute"],
)
async def test_thermostat_action(
    hass: HomeAssistant,
    mock_execute: AsyncMock,
    action: ClimateService,
    argument: ClimateServiceArgument,
    initial: str,
    value: str,
    method: str,
    params: dict[str, str],
) -> None:
    """Test thermostat actions send the expected command and update the entity."""
    assert (state := hass.states.get(CLIMATE_ENTITY)) is not None
    assert state.attributes[argument] == initial
    mock_execute.return_value = BRDP(code="000000", data={})

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        action,
        {argument: value},
        target={TargetKey.ENTITY_ID: CLIMATE_ENTITY},
        blocking=True,
    )

    mock_execute.assert_awaited_once()
    request = mock_execute.await_args.kwargs["bsdp"]
    assert request["method"] == method
    assert request["params"] == params
    assert (state := hass.states.get(CLIMATE_ENTITY)) is not None
    assert state.attributes[argument] == value


@pytest.mark.parametrize("mock_execute", [_thermostat("off")], indirect=True)
@pytest.mark.parametrize(
    ("action", "service_data", "commands", "report", "expected_mode", "attributes"),
    [
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            [{"mode": "cool"}],
            {"mode": "cool"},
            HVACMode.COOL,
            {},
            id="hvac-mode",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {
                ClimateServiceArgument.TARGET_TEMP_LOW: 19,
                ClimateServiceArgument.TARGET_TEMP_HIGH: 23,
            },
            [{"lowTemp": 19}, {"highTemp": 23}],
            {"mode": "heat", "lowTemp": 20, "highTemp": 23},
            HVACMode.HEAT,
            {
                ClimateServiceArgument.TARGET_TEMP_LOW: 20,
                ClimateServiceArgument.TARGET_TEMP_HIGH: 23,
            },
            id="temperature-range",
        ),
    ],
)
async def test_thermostat_action_refresh(
    hass: HomeAssistant,
    mock_execute: AsyncMock,
    action: ClimateService,
    service_data: dict[ClimateServiceArgument, HVACMode | int],
    commands: list[dict[str, str | int]],
    report: dict[str, str | int],
    expected_mode: HVACMode,
    attributes: dict[ClimateServiceArgument, int],
) -> None:
    """Test thermostat commands followed by a refresh from the device."""
    assert (state := hass.states.get(CLIMATE_ENTITY)) is not None
    assert state.state == HVACMode.HEAT
    mock_execute.side_effect = [
        *(BRDP(code="000000", data={}) for _ in commands),
        BRDP(code="000000", data={"state": {"state": report}}),
    ]

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        action,
        service_data,
        target={TargetKey.ENTITY_ID: CLIMATE_ENTITY},
        blocking=True,
    )

    requests = [call.kwargs["bsdp"] for call in mock_execute.await_args_list]
    assert [(request["method"], request["params"]) for request in requests] == [
        *(("Thermostat.setState", params) for params in commands),
        ("Thermostat.fetchState", {}),
    ]
    assert (state := hass.states.get(CLIMATE_ENTITY)) is not None
    assert state.state == expected_mode
    assert {key: state.attributes[key] for key in attributes} == attributes


@pytest.mark.parametrize(
    ("mock_execute", "entity_id", "method", "params"),
    [
        pytest.param(
            OUTLET, OUTLET_ENTITY, "Outlet.setState", {"state": "open"}, id="outlet"
        ),
        pytest.param(
            (ATTR_DEVICE_MULTI_OUTLET, "YS6801-UC", {"state": ["close"] * 5}),
            "switch.test_device_plug_2",
            "MultiOutlet.setState",
            {"state": "open", "chs": 4},
            id="multi-outlet",
        ),
    ],
    indirect=["mock_execute"],
)
async def test_outlet_action(
    hass: HomeAssistant,
    mock_execute: AsyncMock,
    entity_id: str,
    method: str,
    params: dict[str, str | int],
) -> None:
    """Test outlet commands, including selecting a numbered socket."""
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_OFF
    mock_execute.return_value = BRDP(code="000000", data={})

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        target={TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_execute.assert_awaited_once()
    request = mock_execute.await_args.kwargs["bsdp"]
    assert request["method"] == method
    assert request["params"] == params
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_ON


@pytest.mark.parametrize("mock_execute", [SPRINKLER], indirect=True)
async def test_sprinkler_mode_action(
    hass: HomeAssistant, mock_execute: AsyncMock
) -> None:
    """Test the response to a sprinkler mode change updates the valve entity."""
    select_entity = "select.test_device_mode"
    valve_entity = "valve.test_device_valve"
    assert (state := hass.states.get(select_entity)) is not None
    assert state.state == "auto"
    assert (state := hass.states.get(valve_entity)) is not None
    assert state.state == STATE_UNAVAILABLE
    mock_execute.return_value = BRDP(
        code="000000",
        data={"state": {"mode": "manual", "watering": {"left": 10, "total": 20}}},
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {SelectServiceArgument.OPTION: "manual"},
        target={TargetKey.ENTITY_ID: select_entity},
        blocking=True,
    )

    mock_execute.assert_awaited_once()
    request = mock_execute.await_args.kwargs["bsdp"]
    assert request["method"] == "Sprinkler.setState"
    assert request["params"] == {"state": {"mode": "manual"}}
    assert (state := hass.states.get(select_entity)) is not None
    assert state.state == "manual"
    assert (state := hass.states.get(valve_entity)) is not None
    assert state.state == STATE_OPEN


@pytest.mark.parametrize("mock_execute", [OUTLET], indirect=True)
@pytest.mark.parametrize(
    ("error", "reauth_sources"),
    [
        pytest.param(YoLinkClientError("000202", "Command failed"), [], id="api-error"),
        pytest.param(
            YoLinkConnectionError("Connection failed"), [], id="connection-error"
        ),
        pytest.param(
            YoLinkAuthFailError("000103", "Authentication failed"),
            [SOURCE_REAUTH],
            id="auth-error",
        ),
    ],
)
async def test_outlet_action_error(
    hass: HomeAssistant,
    mock_execute: AsyncMock,
    error: YoLinkClientError | YoLinkConnectionError,
    reauth_sources: list[str],
) -> None:
    """Test a failed command preserves state and starts reauth for auth errors."""
    assert (state := hass.states.get(OUTLET_ENTITY)) is not None
    assert state.state == STATE_OFF
    mock_execute.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            target={TargetKey.ENTITY_ID: OUTLET_ENTITY},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert exc_info.value.__cause__ is error
    mock_execute.assert_awaited_once()
    assert (state := hass.states.get(OUTLET_ENTITY)) is not None
    assert state.state == STATE_OFF
    assert [
        flow["context"]["source"]
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    ] == reauth_sources
