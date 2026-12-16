"""Test pairing and owner recovery."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from schlage_ble.session import Declined

from homeassistant import config_entries
from homeassistant.components.schlage.const import DOMAIN
from homeassistant.const import CONF_ADDRESS, CONF_CODE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import ADDRESS


async def test_pair(
    hass: HomeAssistant, mock_commission: AsyncMock, mock_lock: AsyncMock
) -> None:
    """Reject invalid input and keep the programming code out of the entry."""
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "sense"}
    )
    assert result["step_id"] == "sense"
    result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: "bad"})
    assert result["errors"] == {CONF_ADDRESS: "invalid_address"}
    result = await flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS.lower()}
    )
    assert result["step_id"] == "pair"
    result = await flow.async_configure(result["flow_id"], {CONF_CODE: "0123"})
    assert result["errors"] == {CONF_CODE: "invalid_code"}
    mock_commission.assert_not_called()
    result = await flow.async_configure(result["flow_id"], {CONF_CODE: "012345"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: ADDRESS}
    assert result["result"].unique_id == ADDRESS
    assert mock_commission.await_args.args[3] == "012345"
    assert hass.states.get("lock.schlage_sense_eeff").state == "locked"


async def test_duplicate(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_commission: AsyncMock
) -> None:
    """Check identity before any pairing attempt."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "sense"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["reason"] == "already_configured"
    mock_commission.assert_not_called()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        pytest.param(Declined(145), "already_paired", id="owned"),
        pytest.param(Declined(7), "declined", id="declined"),
        pytest.param(ConnectionError(), "cannot_connect", id="offline"),
    ],
)
async def test_pair_failure(
    hass: HomeAssistant, mock_commission: AsyncMock, error: Exception, reason: str
) -> None:
    """Do not retry a failed owner operation."""
    mock_commission.side_effect = error
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "sense"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    result = await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    mock_commission.assert_awaited_once()


@pytest.mark.parametrize("stage", ["pairing", "claiming"])
async def test_interrupted(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_commission: AsyncMock,
    stage: str,
) -> None:
    """Never replay a commissioning operation with an uncertain outcome."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": stage},
    }
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "sense"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["reason"] == "uncertain"
    mock_commission.assert_not_called()


@pytest.mark.parametrize("stage", ["paired", "ready"])
async def test_resume(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_commission: AsyncMock,
    mock_lock: AsyncMock,
    stage: str,
) -> None:
    """Authenticate with saved credentials instead of asking for the code."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": stage},
    }
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "sense"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ADDRESS
    assert mock_commission.await_args.args[2:] == ({"stage": stage}, None)


async def test_storage_failure(hass: HomeAssistant, mock_commission: AsyncMock) -> None:
    """Do not accept an owner record that cannot be read back."""
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "sense"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    with patch("homeassistant.helpers.storage.Store.async_save", return_value=None):
        result = await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    assert result["reason"] == "cannot_connect"
