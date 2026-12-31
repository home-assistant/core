"""Tests for the AquaLogic integration setup."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aqualogic import AquaLogicProcessor
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


async def test_load_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_processor: MagicMock,
) -> None:
    """Test loading and unloading the config entry starts and stops the processor."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_processor.start.assert_called_once()

    mock_processor.is_alive.return_value = False
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_processor.shutdown.assert_called_once()
    mock_processor.join.assert_called_once_with(timeout=5)


async def test_processor_run_exits_on_shutdown(
    processor_run: tuple[AquaLogicProcessor, MagicMock],
) -> None:
    """Test run() processes once then exits when shutdown is already set."""
    processor, mock_al = processor_run
    processor._shutdown = True
    processor.run()
    mock_al.return_value.connect.assert_called_once_with("1.2.3.4", 8899)


async def test_processor_run_continues_after_unexpected_exception(
    processor_run: tuple[AquaLogicProcessor, MagicMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the processor retries when process() raises an unexpected non-OSError exception."""
    processor, mock_al = processor_run
    connect_calls = 0

    def stop_on_second_connect(*_args: object, **_kwargs: object) -> None:
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls >= 2:
            processor._shutdown = True

    mock_al.return_value.connect.side_effect = stop_on_second_connect
    mock_al.return_value.process.side_effect = RuntimeError("unexpected error")
    processor.run()

    assert connect_calls == 2
    assert "Unexpected error in AquaLogic processor: RuntimeError" in caplog.text


async def test_processor_run_reconnects(
    processor_run: tuple[AquaLogicProcessor, MagicMock],
) -> None:
    """Test the processor reconnects after a dropped connection."""
    processor, mock_al = processor_run
    connect_calls = 0

    def stop_on_second_connect(*_args: object, **_kwargs: object) -> None:
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls >= 2:
            processor._shutdown = True

    mock_al.return_value.connect.side_effect = stop_on_second_connect
    processor.run()

    assert connect_calls == 2
