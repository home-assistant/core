"""Test services in Nord Pool."""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

from pynordpool import (
    API,
    NordPoolAuthenticationError,
    NordPoolEmptyResponseError,
    NordPoolError,
)
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.nordpool.cheapest_window import (
    ATTR_DURATION,
    ATTR_HORIZON,
    SERVICE_GET_CHEAPEST_WINDOW,
)
from homeassistant.components.nordpool.const import DOMAIN
from homeassistant.components.nordpool.services import (
    ATTR_AREAS,
    ATTR_CONFIG_ENTRY,
    ATTR_CURRENCY,
    ATTR_RESOLUTION,
    SERVICE_GET_PRICE_INDICES_FOR_DATE,
    SERVICE_GET_PRICES_FOR_DATE,
)
from homeassistant.const import ATTR_DATE, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from tests.common import MockConfigEntry, async_load_json_object_fixture
from tests.test_util.aiohttp import AiohttpClientMocker

TEST_SERVICE_DATA = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "EUR",
}
TEST_SERVICE_DATA2 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "se3",
    ATTR_CURRENCY: "eur",
}
TEST_SERVICE_DATA3 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: ["SE3", "SE4"],
    ATTR_CURRENCY: "EUR",
}
TEST_SERVICE_DATA_USE_DEFAULTS = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
}
TEST_SERVICE_INDICES_DATA_60 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "SEK",
    ATTR_RESOLUTION: 60,
}
TEST_SERVICE_INDICES_DATA_15 = {
    ATTR_CONFIG_ENTRY: "to_replace",
    ATTR_DATE: "2025-10-01",
    ATTR_AREAS: "SE3",
    ATTR_CURRENCY: "SEK",
    ATTR_RESOLUTION: 15,
}


@pytest.mark.parametrize(
    "test_config",
    [
        (TEST_SERVICE_DATA),
        (TEST_SERVICE_DATA2),
        (TEST_SERVICE_DATA3),
    ],
    ids=[
        "single_area_uppercase_currency_uppercase",
        "single_area_lowercase_currency_lowercase",
        "multiple_areas_uppercase_currency_uppercase",
    ],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
    test_config: dict[str, Any],
) -> None:
    """Test get_prices_for_date service call."""

    service_data = test_config.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response == snapshot


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_use_defaults(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get_prices_for_date service call using default values."""

    service_data = TEST_SERVICE_DATA_USE_DEFAULTS.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert "SE3" in response


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (NordPoolAuthenticationError, "authentication_error"),
        (NordPoolError, "connection_error"),
        (TimeoutError, "connection_error"),
    ],
)
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_failures(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    error: Exception,
    key: str,
) -> None:
    """Test get_prices_for_date service call when it fails."""
    service_data = TEST_SERVICE_DATA.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id

    with (
        patch(
            "homeassistant.components.nordpool.coordinator.NordPoolClient.async_get_delivery_period",
            side_effect=error,
        ),
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == key


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_empty_response_returns_empty_list(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get_prices_for_date service call return empty list for empty response."""
    service_data = TEST_SERVICE_DATA.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id

    with (
        patch(
            "homeassistant.components.nordpool.coordinator.NordPoolClient.async_get_delivery_period",
            side_effect=NordPoolEmptyResponseError,
        ),
    ):
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert response == snapshot


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_config_entry_bad_state(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Test get_prices_for_date service call when config entry bad state."""

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            TEST_SERVICE_DATA,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "service_config_entry_not_found"

    service_data = TEST_SERVICE_DATA.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    await hass.config_entries.async_unload(load_int.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_PRICES_FOR_DATE,
            service_data,
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "service_config_entry_not_loaded"


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_service_call_for_price_indices(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
    snapshot: SnapshotAssertion,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test get_price_indices_for_date service call."""

    fixture_60 = await async_load_json_object_fixture(hass, "indices_60.json", DOMAIN)
    fixture_15 = await async_load_json_object_fixture(hass, "indices_15.json", DOMAIN)

    aioclient_mock.request(
        "GET",
        url=API + "/DayAheadPriceIndices",
        params={
            "date": "2025-10-01",
            "market": "DayAhead",
            "indexNames": "SE3",
            "currency": "SEK",
            "resolutionInMinutes": "60",
        },
        json=fixture_60,
    )

    aioclient_mock.request(
        "GET",
        url=API + "/DayAheadPriceIndices",
        params={
            "date": "2025-10-01",
            "market": "DayAhead",
            "indexNames": "SE3",
            "currency": "SEK",
            "resolutionInMinutes": "15",
        },
        json=fixture_15,
    )

    service_data = TEST_SERVICE_INDICES_DATA_60.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICE_INDICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response == snapshot(name="get_price_indices_for_date_60")

    service_data = TEST_SERVICE_INDICES_DATA_15.copy()
    service_data[ATTR_CONFIG_ENTRY] = load_int.entry_id
    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_PRICE_INDICES_FOR_DATE,
        service_data,
        blocking=True,
        return_response=True,
    )

    assert response == snapshot(name="get_price_indices_for_date_15")


@pytest.mark.usefixtures("load_int")
@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
@pytest.mark.parametrize(
    ("entry_id", "expected_error"),
    [
        pytest.param(
            "missing_entry",
            "service_config_entry_not_found",
            id="unknown-entry",
        ),
        pytest.param(
            "other_entry",
            "service_config_entry_wrong_domain",
            id="wrong-domain",
        ),
    ],
)
async def test_cheapest_window_invalid_config_entry(
    hass: HomeAssistant,
    entry_id: str,
    expected_error: str,
) -> None:
    """Test cheapest window rejects missing entries and other integrations."""
    other_entry = MockConfigEntry(domain="demo", entry_id="other_entry")
    other_entry.add_to_hass(hass)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_CHEAPEST_WINDOW,
            {
                ATTR_CONFIG_ENTRY: entry_id,
                ATTR_DURATION: 3,
                ATTR_HORIZON: 12,
            },
            blocking=True,
            return_response=True,
        )

    assert err.value.translation_key == expected_error


@pytest.mark.freeze_time("2025-10-01T18:00:00+00:00")
async def test_cheapest_window_missing_area_prices(
    hass: HomeAssistant,
    load_int: MockConfigEntry,
) -> None:
    """Test missing prices affect only the corresponding area."""
    coordinator = load_int.runtime_data
    coordinator.async_set_updated_data(
        replace(
            coordinator.data,
            entries={
                day: replace(
                    period,
                    entries=[
                        replace(
                            price,
                            entry={
                                area: value
                                for area, value in price.entry.items()
                                if area != "SE3"
                            },
                        )
                        for price in period.entries
                    ],
                )
                for day, period in coordinator.data.entries.items()
            },
        )
    )
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_GET_CHEAPEST_WINDOW,
        {
            ATTR_CONFIG_ENTRY: load_int.entry_id,
            ATTR_DURATION: 3,
            ATTR_HORIZON: 12,
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    assert response is not None
    assert response["SE3"] is None
    assert response["SE4"] is not None
    assert response["SE4"]["average_price"] == pytest.approx(0.8224366666666667)

    state_se3 = hass.states.get("sensor.nord_pool_se3_cheapest_window")
    assert state_se3 is not None
    assert state_se3.state == STATE_UNAVAILABLE

    state_se4 = hass.states.get("sensor.nord_pool_se4_cheapest_window")
    assert state_se4 is not None
    assert float(state_se4.state) == pytest.approx(response["SE4"]["average_price"])
