"""Code to handle the Plenticore API."""

from collections.abc import Callable
from typing import Any


class PlenticoreDataFormatter:
    """Provides method to format values of process or settings data."""

    INVERTER_STATES = {
        0: "off",
        1: "init",
        2: "iso_meas",
        3: "grid_check",
        4: "start_up",
        6: "feed_in",
        7: "throttled",
        8: "ext_switch_off",
        9: "update",
        10: "standby",
        11: "grid_sync",
        12: "grid_pre_check",
        13: "grid_switch_off",
        14: "overheating",
        15: "shutdown",
        16: "improper_dc_voltage",
        17: "esb",
        18: "dc_check",
    }

    # Kostal documents the values 1 and 4 as "n/a", so they are reported as unknown
    EM_STATES = {
        0: "idle",
        2: "emergency_battery_charge",
        8: "winter_mode_step_1",
        16: "winter_mode_step_2",
    }

    @classmethod
    def get_method(cls, name: str) -> Callable[[Any], Any]:
        """Return a callable formatter of the given name."""
        return getattr(cls, name)

    @staticmethod
    def format_round(state: str) -> int | str:
        """Return the given state value as rounded integer."""
        try:
            return round(float(state))
        except TypeError, ValueError:
            return state

    @staticmethod
    def format_round_back(value: float) -> str:
        """Return a rounded integer value from a float."""
        try:
            if isinstance(value, float) and value.is_integer():
                int_value = int(value)
            elif isinstance(value, int):
                int_value = value
            else:
                int_value = round(value)

            return str(int_value)
        except TypeError, ValueError:
            return ""

    @staticmethod
    def format_float(state: str) -> float | str:
        """Return the given state value as float rounded to three decimal places."""
        try:
            return round(float(state), 3)
        except TypeError, ValueError:
            return state

    @staticmethod
    def format_energy(state: str) -> float | str:
        """Return the given state value as energy value, scaled to kWh."""
        try:
            return round(float(state) / 1000, 1)
        except TypeError, ValueError:
            return state

    @staticmethod
    def format_inverter_state(state: str) -> str | None:
        """Return the option of the inverter state."""
        try:
            value = int(state)
        except TypeError, ValueError:
            return None

        return PlenticoreDataFormatter.INVERTER_STATES.get(value)

    @staticmethod
    def format_em_manager_state(state: str) -> str | None:
        """Return the option of the energy manager state."""
        try:
            value = int(state)
        except TypeError, ValueError:
            return None

        return PlenticoreDataFormatter.EM_STATES.get(value)
