"""Tests for the Xiaomi Miio integration setup."""

from unittest.mock import patch

from miio.integrations.airpurifier.zhimi.airpurifier_miot import AirPurifierMiotStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.xiaomi_miio.const import (
    CONF_FLOW_TYPE,
    DOMAIN,
    MODEL_AIRPURIFIER_3,
    MODEL_AIRPURIFIER_3H,
    MODEL_AIRPURIFIER_4_LITE_RMB1,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_DEVICE,
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_TOKEN,
    Platform,
)
from homeassistant.core import HomeAssistant


async def test_setup_unsupported_model(hass: HomeAssistant) -> None:
    """Test setup fails for an unsupported device model."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        title="Unsupported device",
        data={
            CONF_FLOW_TYPE: CONF_DEVICE,
            CONF_HOST: "192.168.1.100",
            CONF_TOKEN: "12345678901234567890123456789012",
            CONF_MODEL: "unsupported.model.v1",
            CONF_MAC: "AA:BB:CC:DD:EE:FF",
        },
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == "Unsupported Xiaomi Miio device model: unsupported.model.v1"


@pytest.mark.parametrize(
    ("model", "lazy_discover"),
    [
        pytest.param(MODEL_AIRPURIFIER_3H, True, id="3h"),
        pytest.param(MODEL_AIRPURIFIER_4_LITE_RMB1, True, id="4_lite_rmb1"),
        pytest.param(MODEL_AIRPURIFIER_3, False, id="default"),
    ],
)
async def test_purifier_lazy_discover(
    hass: HomeAssistant, model: str, lazy_discover: bool
) -> None:
    """Test the purifier is created with the lazy_discover setting of its model."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="123456",
        title="Air Purifier",
        data={
            CONF_FLOW_TYPE: CONF_DEVICE,
            CONF_HOST: "192.168.1.100",
            CONF_TOKEN: "12345678901234567890123456789012",
            CONF_MODEL: model,
            CONF_MAC: "AA:BB:CC:DD:EE:FF",
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.xiaomi_miio.get_platforms",
            return_value=[Platform.FAN],
        ),
        patch("homeassistant.components.xiaomi_miio.AirPurifierMiot") as mock_class,
    ):
        mock_class.return_value.status.return_value = AirPurifierMiotStatus(
            {"power": True, "mode": 0, "fan_level": 1}, model
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_class.assert_called_once_with(
        "192.168.1.100",
        "12345678901234567890123456789012",
        lazy_discover=lazy_discover,
    )
