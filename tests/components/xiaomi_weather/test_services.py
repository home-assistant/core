"""Test cached actions on Xiaomi Weather entities."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from xiaomi_weather import parse_weather

from homeassistant.components.xiaomi_weather.const import DOMAIN
from homeassistant.components.xiaomi_weather.services import XiaomiWeatherService
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

ENTITY_ID = "weather.beijing"


@pytest.mark.parametrize(
    ("action", "data"),
    [
        pytest.param(
            XiaomiWeatherService.GET_ALERTS,
            {
                "alerts": [
                    {
                        "alertId": "weathercn:101010100-1797504000000-大风蓝色",
                        "locationKey": "weathercn:101010100",
                        "pubTime": "2026-12-17T16:00:00+08:00",
                        "type": "大风",
                        "level": "蓝色",
                        "title": "大风蓝色预警",
                        "detail": "预计未来24小时内有大风。",
                        "defense": [{"defenseText": "注意防风。"}],
                    },
                    {"title": "大雾预警"},
                ]
            },
            id="bulletins",
        ),
        pytest.param(
            XiaomiWeatherService.GET_ALERTS, {"alerts": []}, id="no-bulletins"
        ),
        pytest.param(
            XiaomiWeatherService.GET_MINUTE_FORECAST,
            {
                "minutely": {
                    "precipitation": {
                        "pubTime": "2026-12-20T16:03:21+08:00",
                        "value": [0, -999, 0.0299404, 0.031345],
                        "probability": [0, 0, 0, 0],
                        "description": "一个半小时后会下小雨",
                        "shortDescription": "2小时内有降雨",
                        "kmNum": 0,
                    }
                }
            },
            id="precipitation",
        ),
        pytest.param(
            XiaomiWeatherService.GET_MINUTE_FORECAST,
            {"minutely": {"probability": {"probabilityDescV2": "降雪带在44公里外"}}},
            id="description-only",
        ),
        pytest.param(
            XiaomiWeatherService.GET_AIR_QUALITY_FORECAST,
            {
                "forecastDaily": {
                    "aqi": {
                        "pubTime": "2026-12-20T00:00:00+08:00",
                        "value": [15, 18, 26],
                    },
                },
                "forecastHourly": {
                    "aqi": {
                        "pubTime": "2026-12-20T16:00:00+08:00",
                        "value": [17, -999, 0],
                    },
                },
            },
            id="air-quality",
        ),
        pytest.param(
            XiaomiWeatherService.GET_AIR_QUALITY_FORECAST,
            {"forecastHourly": {"aqi": {"value": [0, 7]}}},
            id="hourly-only",
        ),
    ],
)
async def test_cached_action(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    payload: dict[str, Any],
    action: XiaomiWeatherService,
    data: dict[str, Any],
    snapshot: SnapshotAssertion,
) -> None:
    """Return the selected location's data without making another request."""
    client.get_weather.return_value = parse_weather({**payload, **data})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    response = await hass.services.async_call(
        DOMAIN, action, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True, return_response=True
    )
    assert response == snapshot
    client.get_weather.assert_awaited_once()


@pytest.mark.parametrize(
    ("action", "error"),
    [
        pytest.param(
            XiaomiWeatherService.GET_ALERTS, "alerts_unavailable", id="alerts"
        ),
        pytest.param(
            XiaomiWeatherService.GET_MINUTE_FORECAST,
            "minute_forecast_unavailable",
            id="minute_forecast",
        ),
        pytest.param(
            XiaomiWeatherService.GET_AIR_QUALITY_FORECAST,
            "air_quality_forecast_unavailable",
            id="air_quality_forecast",
        ),
    ],
)
async def test_unavailable_data(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    action: XiaomiWeatherService,
    error: str,
) -> None:
    """Distinguish missing optional data from an empty response."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            DOMAIN,
            action,
            {ATTR_ENTITY_ID: ENTITY_ID},
            blocking=True,
            return_response=True,
        )
    assert exc.value.translation_key == error
    client.get_weather.assert_awaited_once()
