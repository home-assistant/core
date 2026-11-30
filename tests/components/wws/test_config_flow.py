"""Test the WWS config flow."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyenergiedock import EdAPIError, EdAuthError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant import config_entries
from homeassistant.components.wws.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component


async def test_config_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test the config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert "flow_id" in result

    # Submit login data for the user with the mocked API call
    with patch(
        "homeassistant.components.wws.config_flow.DynamiT.async_login",
        new_callable=AsyncMock,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                "username": "test@wws.de",
                "password": "test-password",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "WestfalenWIND Ökostrom smart"
    assert result["result"].unique_id == "test@wws.de"
    assert result["data"] == {
        "username": "test@wws.de",
        "password": "test-password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_config_flow_invalid_auth(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test invalid credentials are rejected."""
    with patch(
        "homeassistant.components.wws.config_flow.DynamiT.async_login",
        new_callable=AsyncMock,
    ) as mock_login:
        mock_login.side_effect = EdAuthError("Invalid credentials")
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_id = result["flow_id"]

        result = await hass.config_entries.flow.async_configure(
            flow_id,
            {
                "username": "wrong@example.com",
                "password": "wrong-password",
            },
        )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "invalid_auth"}

        mock_login.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            flow_id,
            {
                "username": "test@wws.de",
                "password": "test-password",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_setup_entry.mock_calls) == 1


async def test_config_flow_cannot_connect(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test connection errors are handled."""
    with patch(
        "homeassistant.components.wws.config_flow.DynamiT.async_login",
        new_callable=AsyncMock,
    ) as mock_login:
        mock_login.side_effect = EdAPIError("API unavailable")
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        flow_id = result["flow_id"]

        result = await hass.config_entries.flow.async_configure(
            flow_id,
            {
                "username": "test@example.com",
                "password": "test-password",
            },
        )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}

        mock_login.side_effect = None
        result = await hass.config_entries.flow.async_configure(
            flow_id,
            {
                "username": "test@wws.de",
                "password": "test-password",
            },
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_setup_entry.mock_calls) == 1


async def test_config_flow_already_configured(hass: HomeAssistant) -> None:
    """Test integration is already configured."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={
            "username": "test@wws.de",
            "password": "test-password",
        },
        unique_id="test@wws.de",
    )
    mock_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.wws.config_flow.DynamiT.async_login",
        new_callable=AsyncMock,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                "username": "test@wws.de",
                "password": "test-password",
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_setup_entry(hass: HomeAssistant) -> None:
    """Test the setup entry function."""
    mock_entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={
            "username": "test@wws.de",
            "password": "test-password",
        },
        unique_id="test@wws.de",
    )
    mock_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_prices",
            new_callable=AsyncMock,
            return_value=[],
        ),
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_measurements",
            new_callable=AsyncMock,
            return_value=[],
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)

    await hass.async_block_till_done()

    assert mock_entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("failed_call", "error", "expected_state"),
    [
        (
            "prices",
            EdAuthError("Invalid credentials"),
            config_entries.ConfigEntryState.SETUP_ERROR,
        ),
        (
            "prices",
            EdAPIError("API unavailable"),
            config_entries.ConfigEntryState.SETUP_RETRY,
        ),
        (
            "measurements",
            EdAuthError("Invalid credentials"),
            config_entries.ConfigEntryState.SETUP_ERROR,
        ),
    ],
)
async def test_setup_entry_api_errors(
    hass: HomeAssistant,
    failed_call: str,
    error: Exception,
    expected_state: config_entries.ConfigEntryState,
) -> None:
    """Test API errors during setup set the expected config entry state."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={"username": "test@example.com", "password": "test-password"},
        unique_id="test@example.com",
    )
    mock_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_prices",
            new_callable=AsyncMock,
            side_effect=error if failed_call == "prices" else None,
            return_value=[],
        ),
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_measurements",
            new_callable=AsyncMock,
            side_effect=error if failed_call == "measurements" else None,
            return_value=[],
        ),
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.state is expected_state


async def test_setup_entry_fetches_data_on_startup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the initial coordinator refresh creates sensors with API data."""
    freezer.move_to(datetime(2024, 1, 1, 12, 7, tzinfo=UTC))
    mock_entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={"username": "test@example.com", "password": "test-password"},
        unique_id="test@example.com",
    )
    mock_entry.add_to_hass(hass)
    prices = [
        {
            "start": (start := datetime(2024, 1, 1, 12, minute, tzinfo=UTC)),
            "end": start + timedelta(minutes=15),
            "price_eur_kwh": value,
        }
        for minute, value in ((0, 35), (15, 35), (30, 34), (45, 34))
    ]
    measurements = [
        {
            "start": datetime(2023, 12, 31, 12, 0, tzinfo=UTC),
            "end": datetime(2023, 12, 31, 12, 15, tzinfo=UTC),
            "consumption_kwh": 0.03,
        }
    ]
    with (
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_prices",
            new_callable=AsyncMock,
            return_value=prices,
        ),
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_measurements",
            new_callable=AsyncMock,
            return_value=measurements,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)

    await hass.async_block_till_done()

    assert hass.states.get("sensor.wws_price_eur_kwh").state == "0.35"
    assert hass.states.get("sensor.wws_next_price_eur_kwh").state == "0.35"
    assert hass.states.get("sensor.wws_consumption_kwh").state == "0.03"


@pytest.mark.parametrize("error", [EdAPIError("API unavailable"), TimeoutError])
async def test_measurement_fetch_failure_recovers(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, error: Exception
) -> None:
    """Test consumption recovers after a measurement fetch failure."""
    freezer.move_to(datetime(2024, 1, 1, 12, 7, tzinfo=UTC))
    assert await async_setup_component(hass, "homeassistant", {})
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={"username": "test@example.com", "password": "test-password"},
        unique_id="test@example.com",
    )
    mock_entry.add_to_hass(hass)
    prices = [
        {
            "start": (start := datetime(2024, 1, 1, 12, minute, tzinfo=UTC)),
            "end": start + timedelta(minutes=15),
            "price_eur_kwh": 35,
        }
        for minute in (0, 15, 30, 45)
    ]
    measurements = [
        {
            "start": datetime(2023, 12, 31, 12, 0, tzinfo=UTC),
            "end": datetime(2023, 12, 31, 12, 15, tzinfo=UTC),
            "consumption_kwh": 0.03,
        }
    ]

    with (
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_prices",
            new_callable=AsyncMock,
            return_value=prices,
        ),
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_measurements",
            new_callable=AsyncMock,
            side_effect=[error, measurements],
        ),
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("sensor.wws_price_eur_kwh").state == "0.35"
        assert hass.states.get("sensor.wws_consumption_kwh").state == "unknown"

        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {"entity_id": "sensor.wws_consumption_kwh"},
            blocking=True,
        )

    assert hass.states.get("sensor.wws_price_eur_kwh").state == "0.35"
    assert hass.states.get("sensor.wws_consumption_kwh").state == "0.03"


async def test_price_rolls_over_at_quarter_hour(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the current and next prices roll over at a quarter-hour boundary."""
    freezer.move_to(datetime(2024, 1, 1, 12, 29, 59, tzinfo=UTC))
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={"username": "test@example.com", "password": "test-password"},
        unique_id="test@example.com",
    )
    mock_entry.add_to_hass(hass)
    prices = [
        {
            "start": (start := datetime(2024, 1, 1, 12, minute, tzinfo=UTC)),
            "end": start + timedelta(minutes=15),
            "price_eur_kwh": value,
        }
        for minute, value in ((0, 35), (15, 35), (30, 34), (45, 34))
    ]
    with (
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_prices",
            new_callable=AsyncMock,
            return_value=prices,
        ) as mock_get_latest_prices,
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_measurements",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_get_latest_measurements,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("sensor.wws_price_eur_kwh").state == "0.35"
        assert hass.states.get("sensor.wws_next_price_eur_kwh").state == "0.34"

        freezer.move_to(datetime(2024, 1, 1, 12, 30, tzinfo=UTC))
        async_fire_time_changed(hass, datetime(2024, 1, 1, 12, 30, tzinfo=UTC))
        await hass.async_block_till_done()

    assert hass.states.get("sensor.wws_price_eur_kwh").state == "0.34"
    assert hass.states.get("sensor.wws_next_price_eur_kwh").state == "0.34"
    assert mock_get_latest_prices.await_count == 1
    assert mock_get_latest_measurements.await_count == 1


async def test_setup_entry_fetches_consumption_after_autumn_clock_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test yesterday's local-time measurement after the autumn clock change."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    # Freeze time after the clocks go back: 12:07 CET (UTC+1) on last sunday in October 2026.
    freezer.move_to(datetime(2026, 10, 25, 11, 7, tzinfo=UTC))
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        title="WestfalenWIND Ökostrom smart",
        data={"username": "test@example.com", "password": "test-password"},
        unique_id="test@example.com",
    )
    mock_entry.add_to_hass(hass)

    # Mock API response containing the expected measurement from the day before the clocks go back: 12:00-12:15 CEST (UTC+2).
    measurement_start = datetime(2026, 10, 24, 10, 0, tzinfo=UTC)
    measurement_end = datetime(2026, 10, 24, 10, 15, tzinfo=UTC)
    measurements = [
        {
            "dt": measurement_start.isoformat(),
            "measurement_kwh": 0.03,
        }
    ]
    with (
        patch(
            "homeassistant.components.wws.DynamiT.async_get_latest_prices",
            new_callable=AsyncMock,
            return_value=[],
        ),
        patch(
            "homeassistant.components.wws.DynamiT._get_authenticated_json",
            new_callable=AsyncMock,
            return_value={"data": {"values": measurements}},
        ) as mock_get_authenticated_json,
    ):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)

    await hass.async_block_till_done()

    assert hass.states.get("sensor.wws_consumption_kwh").state == "0.03"
    # Assert that the API requests start and end parameters cover the expected measurement.
    mock_get_authenticated_json.assert_awaited_once()
    request_params = mock_get_authenticated_json.await_args.kwargs["params"]
    assert datetime.fromisoformat(request_params["start"]) <= measurement_start
    assert datetime.fromisoformat(request_params["end"]) >= measurement_end
