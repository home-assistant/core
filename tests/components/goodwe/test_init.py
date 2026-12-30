"""Test the GoodWe initialization."""

from unittest.mock import MagicMock, patch

from goodwe import InverterError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.goodwe import CONF_MODEL_FAMILY, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import CoreState, HomeAssistant

from .conftest import TEST_HOST, TEST_PORT


async def test_migration(
    hass: HomeAssistant,
    mock_inverter: MagicMock,
) -> None:
    """Test config entry migration."""

    config_entry = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_MODEL_FAMILY: "MagicMock",
        },
        entry_id="3bd2acb0e4f0476d40865546d0d91921",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.version == 2
    assert config_entry.data[CONF_HOST] == TEST_HOST
    assert config_entry.data[CONF_MODEL_FAMILY] == "MagicMock"
    assert config_entry.data[CONF_PORT] == TEST_PORT


async def test_setup_connect_not_ready(hass: HomeAssistant) -> None:
    """Test that an unreachable inverter triggers port discovery only after startup."""
    hass.set_state(CoreState.not_running)
    config_entry = MockConfigEntry(
        version=2,
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_MODEL_FAMILY: "ET",
        },
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.goodwe.connect",
            side_effect=InverterError,
        ) as mock_connect,
        patch(
            "homeassistant.components.goodwe.config_flow.connect",
            side_effect=InverterError,
        ) as mock_discover,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        assert config_entry.state is ConfigEntryState.SETUP_RETRY
        mock_discover.assert_not_awaited()

        await hass.async_start()
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_discover.assert_awaited()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    # Verify connect is called with limited retries to avoid blocking startup
    assert mock_connect.call_args.kwargs["retries"] <= 3


@pytest.mark.parametrize(
    ("connect_error", "detect_error"),
    [
        (InverterError, OSError(101, "Network unreachable")),
        (OSError(101, "Network unreachable"), OSError(101, "Network unreachable")),
        (OSError(101, "Network unreachable"), InverterError),
    ],
)
async def test_setup_connect_oserror_not_ready(
    hass: HomeAssistant,
    connect_error: Exception | type[Exception],
    detect_error: Exception | type[Exception],
) -> None:
    """Test that setup retries when connect or port detection raises OSError."""
    config_entry = MockConfigEntry(
        version=2,
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_MODEL_FAMILY: "ET",
        },
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.goodwe.connect",
            side_effect=connect_error,
        ),
        patch(
            "homeassistant.components.goodwe.config_flow.connect",
            side_effect=detect_error,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
