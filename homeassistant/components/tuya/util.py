"""Utility methods for the Tuya integration."""

from tuya_device_handlers.const import DPType
from tuya_device_handlers.device import TuyaDevice
from tuya_device_handlers.device_wrapper.common import DPCodeIntegerWrapper

from homeassistant.const import UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo

from .const import CELSIUS_ALIASES, DOMAIN, FAHRENHEIT_ALIASES, DeviceCategory, DPCode

_TEMP_UNIT_CONVERT_MAPPING = {
    "c": UnitOfTemperature.CELSIUS,
    "f": UnitOfTemperature.FAHRENHEIT,
}


def get_temperature_unit(
    device: TuyaDevice, dpcode_uom: str | None
) -> UnitOfTemperature | None:
    """Convert the DPCode unit of measurement to a temperature unit."""
    if not dpcode_uom:
        return get_device_temp_unit_convert(device)

    dpcode_uom = dpcode_uom.lower()
    if dpcode_uom in CELSIUS_ALIASES:
        return UnitOfTemperature.CELSIUS
    if dpcode_uom in FAHRENHEIT_ALIASES:
        return UnitOfTemperature.FAHRENHEIT
    return None


def get_device_temp_unit_convert(device: TuyaDevice) -> UnitOfTemperature | None:
    """Return the temperature unit from TEMP_UNIT_CONVERT, or None if unrecognised."""
    if temp_unit_convert := device.status.get(DPCode.TEMP_UNIT_CONVERT):
        return _TEMP_UNIT_CONVERT_MAPPING.get(temp_unit_convert)
    return None


class ActionDPCodeNotFoundError(ServiceValidationError):
    """Custom exception for action DP code not found errors."""

    def __init__(
        self, device: TuyaDevice, expected: str | tuple[str, ...] | None
    ) -> None:
        """Initialize the error with device and expected DP codes."""
        if expected is None:
            expected = ()  # empty tuple for no expected codes
        elif not isinstance(expected, tuple):
            expected = (expected,)

        super().__init__(
            translation_domain=DOMAIN,
            translation_key="action_dpcode_not_found",
            translation_placeholders={
                "expected": str(
                    sorted(
                        [dp.value if isinstance(dp, DPCode) else dp for dp in expected]
                    )
                ),
                "available": str(sorted(device.function.keys())),
            },
        )


def get_device_info(device: TuyaDevice) -> DeviceInfo:
    """Get device info."""
    manufacturer = "Tuya"
    model: str | None = device.sdk_device.product_name
    model_id: str | None = device.product_id

    if (quirk := device.quirk) and quirk.manufacturer:
        # If the manufacturer is not set, we cannot trust the model/model_id
        manufacturer = quirk.manufacturer
        model = quirk.model
        model_id = quirk.model_id

    return DeviceInfo(
        identifiers={(DOMAIN, device.id)},
        manufacturer=manufacturer,
        name=device.sdk_device.name,
        model=model,
        model_id=model_id,
    )


def has_multiple_switch_channels(device: TuyaDevice, channels: int) -> bool:
    """Return if the device reports more than one indexed switch channel."""
    return (
        sum(
            f"switch_{index}" in device.status_range for index in range(1, channels + 1)
        )
        > 1
    )


def supports_thermostat_setting(device: TuyaDevice, key: str) -> bool:
    """Filter thermostat controls whose datapoints are missing or ambiguous."""
    if device.category != DeviceCategory.WK or key not in {
        DPCode.BRIGHTNESS,
        DPCode.ECO,
        DPCode.ECO_COOL_TEMP,
        DPCode.ECO_HEAT_TEMP,
        DPCode.LOWER_TEMP,
        DPCode.UPPER_TEMP,
    }:
        return True

    # Default definitions also accept status-only datapoints.
    expected = DPType.BOOLEAN if key == DPCode.ECO else DPType.INTEGER
    if (
        not (command := device.function.get(key))
        or DPType.try_parse(command.type) is not expected
    ):
        return False

    if key not in {DPCode.LOWER_TEMP, DPCode.UPPER_TEMP}:
        return True
    if (
        not (target := device.function.get(DPCode.TEMP_SET))
        or DPType.try_parse(target.type) is not DPType.INTEGER
    ):
        return False

    # Climate uses upper_temp as the room temperature when temp_current is absent.
    return (
        key != DPCode.UPPER_TEMP
        or DPCodeIntegerWrapper.find_dpcode(device, DPCode.TEMP_CURRENT) is not None
    )
