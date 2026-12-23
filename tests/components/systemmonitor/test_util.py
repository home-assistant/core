"""Test System Monitor utils."""

from unittest.mock import Mock

from psutil._ntuples import sdiskpart
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant


@pytest.mark.parametrize(
    ("side_effect", "error_text"),
    [
        (PermissionError("No permission"), "No permission for running user to access"),
        (OSError("OS error"), "was excluded because of: OS error"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_disk_setup_failure(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    error_text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the disk failures."""

    mock_psutil.disk_usage.side_effect = side_effect
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    disk_sensor = hass.states.get("sensor.system_monitor_disk_free_media_share")
    assert disk_sensor is None

    assert error_text in caplog.text


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_disk_util(
    hass: HomeAssistant,
    mock_psutil: Mock,
    mock_os: Mock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the disk failures."""

    mock_psutil.disk_partitions.return_value = [
        sdiskpart("test", "/", "ext4", ""),  # Should be ok
        sdiskpart("test2", "/media/share", "ext4", ""),  # Should be ok
        sdiskpart(
            "proc", "/proc/run", "proc", ""
        ),  # Should be skipped as in skipped disk types
        sdiskpart(
            "test4",
            "/tmpfs/",  # noqa: S108
            "tmpfs",
            "",
        ),  # Should be skipped as in skipped disk types
        sdiskpart(
            "/dev/loop0", "/snap/core/1", "squashfs", ""
        ),  # Should be skipped as in skipped disk types
    ]

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    disk_sensor1 = hass.states.get("sensor.system_monitor_disk_free")
    disk_sensor2 = hass.states.get("sensor.system_monitor_disk_free_media_share")
    disk_sensor3 = hass.states.get("sensor.system_monitor_disk_free_proc_run")
    disk_sensor4 = hass.states.get("sensor.system_monitor_disk_free_tmpfs")
    disk_sensor5 = hass.states.get("sensor.system_monitor_disk_free_snap_core_1")
    assert disk_sensor1 is not None
    assert disk_sensor2 is not None
    assert disk_sensor3 is None
    assert disk_sensor4 is None
    assert disk_sensor5 is None
