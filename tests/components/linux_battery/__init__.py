"""Tests for the Linux Battery integration."""

from pathlib import Path

LINUX_BATTERY_STATS: dict[str, str] = {
    "type": "Battery",
    "alarm": "0",
    "capacity": "85",
    "capacity_level": "Normal",
    "cycle_count": "42",
    "energy_full": "50000000",
    "energy_full_design": "57000000",
    "energy_now": "42500000",
    "manufacturer": "ACME",
    "model_name": "5B10W13930",
    "power_now": "8000000",
    "serial_number": "1234",
    "status": "Discharging",
    "voltage_min_design": "11400000",
    "voltage_now": "12300000",
}

ANDROID_BATTERY_STATS: dict[str, str] = {
    "type": "Battery",
    "capacity": "60",
    "health": "Good",
    "status": "Charging",
}


def create_battery(power_supply_path: Path, name: str, stats: dict[str, str]) -> Path:
    """Create a battery in a fake sysfs power supply directory."""
    battery_path = power_supply_path / name
    battery_path.mkdir()
    for stat, value in stats.items():
        (battery_path / stat).write_text(f"{value}\n")
    return battery_path
