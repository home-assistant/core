"""Tests for the weather LLM tools platform."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components import llm as llm_component, weather
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.weather import llm as weather_llm
from homeassistant.components.weather.const import WeatherEntityFeature
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    ATTR_SUPPORTED_FEATURES,
    STATE_UNAVAILABLE,
)
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.setup import async_setup_component

ENTITY_ID = "weather.home"
OTHER_ENTITY_ID = "weather.cabin"
TOOL_NAME = "weather__get_forecast"
UNITS = {
    "temperature_unit": "°C",
    "pressure_unit": "hPa",
    "wind_speed_unit": "km/h",
    "precipitation_unit": "mm",
}
FORECAST = {
    "datetime": "2027-01-02T04:00:00-08:00",
    "condition": "rainy",
    "temperature": 4.0,
    "precipitation": 2.5,
}


def _llm_context() -> llm.LLMContext:
    """Return an LLM context for the conversation assistant."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language="*",
        assistant="conversation",
        device_id=None,
    )


def _set_weather(
    hass: HomeAssistant,
    entity_id: str,
    name: str,
    features: int,
    expose: bool = True,
) -> None:
    """Set the state of a weather entity and expose it."""
    hass.states.async_set(
        entity_id,
        "rainy",
        {ATTR_FRIENDLY_NAME: name, ATTR_SUPPORTED_FEATURES: features, **UNITS},
    )
    async_expose_entity(hass, "conversation", entity_id, expose)


def _mock_forecast_service(
    hass: HomeAssistant, entity_id: str, forecast: list[dict[str, Any]]
) -> list[ServiceCall]:
    """Mock the get forecasts action."""
    return async_mock_service(
        hass,
        domain=weather.DOMAIN,
        service=weather.WeatherService.GET_FORECASTS,
        response={entity_id: {"forecast": forecast}},
    )


async def _get_tool(hass: HomeAssistant) -> llm.Tool:
    """Return the get forecast tool of the Assist API."""
    result = await llm_component.async_get_tools(hass, _llm_context(), "assist")
    return next(tool for tool in result.tools if tool.name == TOOL_NAME)


@pytest.fixture(autouse=True)
async def setup_integrations(hass: HomeAssistant) -> None:
    """Set up the integrations."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "intent", {})
    assert await async_setup_component(hass, "weather", {})
    assert await async_setup_component(hass, "llm", {})


@pytest.mark.parametrize(
    ("features", "expose"),
    [
        pytest.param(WeatherEntityFeature.FORECAST_DAILY, False, id="not_exposed"),
        pytest.param(0, True, id="no_forecast"),
        pytest.param(
            WeatherEntityFeature.FORECAST_TWICE_DAILY, True, id="twice_daily_only"
        ),
    ],
)
async def test_no_tool_without_forecast_entity(
    hass: HomeAssistant, features: int, expose: bool
) -> None:
    """Test no tool is offered without an exposed weather entity with a forecast."""
    _set_weather(hass, ENTITY_ID, "Home", features, expose)

    assert weather_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_no_tool_without_names(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test no tool is offered when the weather entity has no names."""
    entity_registry.async_get_or_create(
        weather.DOMAIN, "test", "home", suggested_object_id="home"
    )
    entity_registry.async_update_entity(ENTITY_ID, aliases=[])
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)

    assert weather_llm.async_get_tools(hass, _llm_context(), "assist") is None


async def test_tool_skips_entity_without_names(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a weather entity without names adds no forecast types."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    entity_registry.async_get_or_create(
        weather.DOMAIN, "test", "cabin", suggested_object_id="cabin"
    )
    entity_registry.async_update_entity(OTHER_ENTITY_ID, aliases=[])
    _set_weather(hass, OTHER_ENTITY_ID, "Cabin", WeatherEntityFeature.FORECAST_HOURLY)

    tool = await _get_tool(hass)

    assert tool.parameters.schema["weather"].container == ["Home"]
    assert tool.parameters.schema["type"].container == ["daily"]


async def test_no_tool_for_other_api(hass: HomeAssistant) -> None:
    """Test the platform returns None for an unsupported API."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)

    assert weather_llm.async_get_tools(hass, _llm_context(), "other") is None


@pytest.mark.parametrize(
    ("features", "forecast_types"),
    [
        pytest.param(WeatherEntityFeature.FORECAST_DAILY, ["daily"], id="daily"),
        pytest.param(WeatherEntityFeature.FORECAST_HOURLY, ["hourly"], id="hourly"),
        pytest.param(
            WeatherEntityFeature.FORECAST_DAILY
            | WeatherEntityFeature.FORECAST_HOURLY
            | WeatherEntityFeature.FORECAST_TWICE_DAILY,
            ["daily", "hourly"],
            id="all",
        ),
    ],
)
async def test_tool_parameters(
    hass: HomeAssistant, features: int, forecast_types: list[str]
) -> None:
    """Test the tool offers the exposed weather entities and their forecast types."""
    _set_weather(hass, ENTITY_ID, "Home", features)
    # Not offered, because it has no forecast
    _set_weather(hass, "weather.current_only", "Current only", 0)

    tool = await _get_tool(hass)

    assert tool.parameters.schema["weather"].container == ["Home"]
    assert tool.parameters.schema["type"].container == forecast_types
    assert tool.title == "Get weather forecast"
    assert tool.integration == weather.DOMAIN
    assert tool.annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )


async def test_get_forecast(hass: HomeAssistant) -> None:
    """Test the tool returns the forecast with the units of the entity."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    tool = await _get_tool(hass)
    calls = _mock_forecast_service(hass, ENTITY_ID, [FORECAST])
    llm_context = _llm_context()

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "daily"}),
        llm_context,
    )

    assert [(call.data, call.context) for call in calls] == [
        ({"entity_id": ENTITY_ID, "type": "daily"}, llm_context.context)
    ]
    assert result == llm.ToolResult(data={"units": UNITS, "forecast": [FORECAST]})


@pytest.mark.parametrize(
    ("forecast_time", "expected"),
    [
        pytest.param(
            "2027-07-13T22:00:00+00:00", "2027-07-14T00:00:00+02:00", id="utc"
        ),
        pytest.param(
            "2027-07-13T18:00:00-04:00", "2027-07-14T00:00:00+02:00", id="other_offset"
        ),
        pytest.param("2027-07-14T00:00:00", "2027-07-14T00:00:00", id="no_offset"),
        pytest.param("2027-07-14", "2027-07-14", id="date"),
        pytest.param(
            datetime(2027, 7, 13, 22, tzinfo=UTC),
            "2027-07-14T00:00:00+02:00",
            id="datetime_object",
        ),
        pytest.param(
            datetime(2027, 7, 14),
            "2027-07-14T00:00:00",
            id="datetime_object_no_offset",
        ),
    ],
)
async def test_get_forecast_local_time(
    hass: HomeAssistant, forecast_time: str | datetime, expected: str
) -> None:
    """Test the tool returns the forecast in local time."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    tool = await _get_tool(hass)
    _mock_forecast_service(hass, ENTITY_ID, [{**FORECAST, "datetime": forecast_time}])

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "daily"}),
        _llm_context(),
    )

    assert result.data["forecast"] == [{**FORECAST, "datetime": expected}]


async def test_get_forecast_truncated(hass: HomeAssistant) -> None:
    """Test the tool returns at most 48 forecast entries."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_HOURLY)
    tool = await _get_tool(hass)
    forecast = [{**FORECAST, "temperature": float(hour)} for hour in range(50)]
    _mock_forecast_service(hass, ENTITY_ID, forecast)

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "hourly"}),
        _llm_context(),
    )

    assert result == llm.ToolResult(
        data={"units": UNITS, "forecast": forecast[:48], "truncated": True}
    )


async def test_get_forecast_unsupported_type(hass: HomeAssistant) -> None:
    """Test the tool reports a forecast type that the entity does not support."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    _set_weather(hass, OTHER_ENTITY_ID, "Cabin", WeatherEntityFeature.FORECAST_HOURLY)
    tool = await _get_tool(hass)
    calls = _mock_forecast_service(hass, ENTITY_ID, [FORECAST])

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "hourly"}),
        _llm_context(),
    )

    assert calls == []
    assert result == llm.ToolResult(
        data={
            "error": "This weather entity has no hourly forecast",
            "supported_types": ["daily"],
        },
        error=True,
    )


async def test_get_forecast_same_name_without_forecast(hass: HomeAssistant) -> None:
    """Test a weather entity without a forecast does not make the name ambiguous."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    _set_weather(hass, "weather.home_current", "Home", 0)
    tool = await _get_tool(hass)
    calls = _mock_forecast_service(hass, ENTITY_ID, [FORECAST])

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "daily"}),
        _llm_context(),
    )

    assert [call.data for call in calls] == [{"entity_id": ENTITY_ID, "type": "daily"}]
    assert result == llm.ToolResult(data={"units": UNITS, "forecast": [FORECAST]})


async def test_get_forecast_entity_removed(hass: HomeAssistant) -> None:
    """Test the tool reports a weather entity that was removed."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    tool = await _get_tool(hass)
    hass.states.async_remove(ENTITY_ID)

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "daily"}),
        _llm_context(),
    )

    assert result == llm.ToolResult(
        data={"error": "Weather entity not found"}, error=True
    )


async def test_get_forecast_removed_entity_with_same_name(
    hass: HomeAssistant,
) -> None:
    """Test a removed weather entity does not make the name ambiguous."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    _set_weather(hass, OTHER_ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    tool = await _get_tool(hass)
    hass.states.async_remove(OTHER_ENTITY_ID)
    calls = _mock_forecast_service(hass, ENTITY_ID, [FORECAST])

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "daily"}),
        _llm_context(),
    )

    assert [call.data for call in calls] == [{"entity_id": ENTITY_ID, "type": "daily"}]
    assert result == llm.ToolResult(data={"units": UNITS, "forecast": [FORECAST]})


async def test_get_forecast_unavailable(hass: HomeAssistant) -> None:
    """Test the tool reports an unavailable weather entity."""
    _set_weather(hass, ENTITY_ID, "Home", WeatherEntityFeature.FORECAST_DAILY)
    tool = await _get_tool(hass)
    hass.states.async_set(
        ENTITY_ID,
        STATE_UNAVAILABLE,
        {
            ATTR_FRIENDLY_NAME: "Home",
            ATTR_SUPPORTED_FEATURES: WeatherEntityFeature.FORECAST_DAILY,
        },
    )
    calls = _mock_forecast_service(hass, ENTITY_ID, [FORECAST])

    result = await tool.async_call(
        hass,
        llm.ToolInput(TOOL_NAME, {"weather": "Home", "type": "daily"}),
        _llm_context(),
    )

    assert calls == []
    assert result == llm.ToolResult(
        data={"error": "Weather entity is unavailable"}, error=True
    )
