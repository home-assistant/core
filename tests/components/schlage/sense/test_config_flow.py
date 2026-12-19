"""Test Sense pairing."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from schlage_ble.session import Declined

from homeassistant import config_entries
from homeassistant.components.schlage.const import DOMAIN
from homeassistant.const import CONF_ADDRESS, CONF_CODE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.util.file import WriteError

from .conftest import ADDRESS


async def _start_sense(
    hass: HomeAssistant, address: str = ADDRESS
) -> config_entries.ConfigFlowResult:
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "sense"})
    return await flow.async_configure(result["flow_id"], {CONF_ADDRESS: address})


async def test_pair(
    hass: HomeAssistant, mock_commission: AsyncMock, mock_lock: AsyncMock
) -> None:
    """Test pairing and input validation."""
    flow = hass.config_entries.flow
    result = await _start_sense(hass, "bad")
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
    """Test duplicate address rejection."""
    mock_config_entry.add_to_hass(hass)
    result = await _start_sense(hass)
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
    """Test retries after pairing failures."""

    async def fail(
        connect: AsyncMock, save: AsyncMock, record: dict | None, code: str
    ) -> None:
        if reason != "already_paired":
            await save({"stage": "pairing"})
        raise error

    mock_commission.side_effect = fail
    flow = hass.config_entries.flow
    result = await _start_sense(hass)
    result = await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    mock_commission.assert_awaited_once()
    retry = await _start_sense(hass)
    if isinstance(error, Declined):
        assert retry["step_id"] == "pair"
    else:
        assert retry["step_id"] == "reset"


async def test_out_of_range(hass: HomeAssistant) -> None:
    """A lock outside Bluetooth range can be retried."""
    result = await _start_sense(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )
    assert result["reason"] == "cannot_connect"
    assert (await _start_sense(hass))["step_id"] == "pair"


async def test_cancel_pairing(hass: HomeAssistant, mock_commission: AsyncMock) -> None:
    """Test cancellation before pairing confirmation."""
    flow = hass.config_entries.flow
    result = await _start_sense(hass)

    async def cancel(
        connect: AsyncMock, save: AsyncMock, record: dict | None, code: str
    ) -> None:
        flow.async_abort(result["flow_id"])
        await save({"stage": "pairing"})
        pytest.fail("Pairing continued after cancellation")

    mock_commission.side_effect = cancel
    with pytest.raises(UnknownFlow):
        await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    assert (await _start_sense(hass))["step_id"] == "pair"


@pytest.mark.parametrize("stage", ["pairing", "claiming"])
async def test_interrupted(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_commission: AsyncMock,
    stage: str,
) -> None:
    """Test interrupted commissioning."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": stage},
    }
    result = await _start_sense(hass)
    assert result["step_id"] == "reset"
    mock_commission.assert_not_called()


@pytest.mark.parametrize("stage", ["paired", "ready"])
async def test_resume(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_commission: AsyncMock,
    mock_lock: AsyncMock,
    stage: str,
) -> None:
    """Test setup with a saved pairing."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": stage},
    }
    result = await _start_sense(hass)
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ADDRESS
    assert mock_commission.await_args.args[2:] == ({"stage": stage}, None)


async def test_storage_failure(hass: HomeAssistant, mock_commission: AsyncMock) -> None:
    """Test failed pairing storage."""
    flow = hass.config_entries.flow
    result = await _start_sense(hass)
    with patch(
        "homeassistant.helpers.storage.Store.async_save", side_effect=WriteError()
    ):
        result = await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    assert result["reason"] == "storage_failed"


async def test_reconfigure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_commission: AsyncMock,
    mock_lock: AsyncMock,
) -> None:
    """Re-pair a reset lock without replacing its config entry."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reset"
    flow = hass.config_entries.flow
    result = await flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "pair"
    result = await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert mock_commission.await_args.args[2:] == (None, "123456")
    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]


@pytest.mark.parametrize("error", [Declined(7), ConnectionError()])
async def test_failed_resume(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_commission: AsyncMock,
    error: Exception,
) -> None:
    """A failed reconnect or rejected replacement preserves the old pairing."""
    key = f"{DOMAIN}.aabbccddeeff.owner"
    hass_storage[key] = {"version": 1, "data": {"stage": "ready"}}
    mock_commission.side_effect = error
    result = await _start_sense(hass)
    assert result["step_id"] == "reset"
    assert hass_storage[key]["data"] == {"stage": "ready"}

    async def decline(
        connect: AsyncMock, save: AsyncMock, record: dict | None, code: str
    ) -> None:
        assert record is None
        await save({"stage": "pairing"})
        raise Declined(7)

    mock_commission.side_effect = decline
    flow = hass.config_entries.flow
    result = await flow.async_configure(result["flow_id"], {})
    result = await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})
    assert result["reason"] == "declined"
    assert hass_storage[key]["data"] == {"stage": "ready"}


async def test_double_submit(
    hass: HomeAssistant, mock_commission: AsyncMock, mock_lock: AsyncMock
) -> None:
    """Only one submission can pair the lock."""
    flow = hass.config_entries.flow
    result = await _start_sense(hass)

    submitted = asyncio.Event()

    async def commission(
        connect: AsyncMock, save: AsyncMock, record: dict | None, code: str
    ) -> None:
        await submitted.wait()
        await save({"stage": "ready"})

    mock_commission.side_effect = commission

    async def submit() -> config_entries.ConfigFlowResult:
        return await flow.async_configure(result["flow_id"], {CONF_CODE: "123456"})

    first = hass.async_create_task(submit(), eager_start=True)
    second = hass.async_create_task(submit(), eager_start=True)
    submitted.set()
    result = await first
    with pytest.raises(UnknownFlow):
        await second
    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_commission.assert_awaited_once()
