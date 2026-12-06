"""Service registration for the OpenDisplay integration."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from enum import IntEnum, StrEnum
import io
from typing import TYPE_CHECKING, Any

import aiohttp
from opendisplay import (
    AuthenticationFailedError,
    AuthenticationRequiredError,
    DitherMode,
    FitMode,
    OpenDisplayError,
    RefreshMode,
    Rotation,
    Sec2KeyRequiredError,
    connect,
)
from PIL import Image as PILImage, ImageOps
import probatio

from homeassistant.components.bluetooth import (
    BluetoothReachabilityIntent,
    async_address_reachability_diagnostics,
    async_ble_device_from_address,
)
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_source import (
    async_get_media_image,
    async_resolve_media,
)
from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import get_url
from homeassistant.helpers.selector import MediaSelector, MediaSelectorConfig

from .const import CONF_ENCRYPTION_KEY, DOMAIN

if TYPE_CHECKING:
    from . import OpenDisplayConfigEntry


class OpenDisplayService(StrEnum):
    """Store keys for OpenDisplay services."""

    UPLOAD_IMAGE = "upload_image"


class OpenDisplayServiceArgument(StrEnum):
    """Store keys for OpenDisplay service arguments."""

    DITHER_MODE = "dither_mode"
    DRIVE_MODE = "drive_mode"
    FIT_MODE = "fit_mode"
    IMAGE = "image"
    REFRESH_MODE = "refresh_mode"
    ROTATION = "rotation"
    TONE_COMPRESSION = "tone_compression"


def _str_to_int_enum(enum_class: type[IntEnum]) -> Callable[[str], Any]:
    """Convert a lowercase enum name string to an enum member."""
    members = {m.name.lower(): m for m in enum_class}

    def validate(value: str) -> IntEnum:
        if (result := members.get(value)) is None:
            raise probatio.Invalid(f"Invalid value: {value}")
        return result

    return validate


SCHEMA_UPLOAD_IMAGE = probatio.Schema(
    {
        probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
        probatio.Required(OpenDisplayServiceArgument.IMAGE): MediaSelector(
            MediaSelectorConfig(accept=["image/*"])
        ),
        probatio.Optional(
            OpenDisplayServiceArgument.ROTATION, default=Rotation.ROTATE_0
        ): probatio.All(probatio.Coerce(int), probatio.Coerce(Rotation)),
        probatio.Optional(
            OpenDisplayServiceArgument.DITHER_MODE, default="burkes"
        ): probatio.Coerce(DitherMode),
        probatio.Optional(
            OpenDisplayServiceArgument.REFRESH_MODE, default="full"
        ): _str_to_int_enum(RefreshMode),
        probatio.Optional(
            OpenDisplayServiceArgument.FIT_MODE, default="contain"
        ): _str_to_int_enum(FitMode),
        probatio.Optional(OpenDisplayServiceArgument.TONE_COMPRESSION): probatio.All(
            probatio.Coerce(float), probatio.Range(min=0.0, max=100.0)
        ),
        probatio.Optional(OpenDisplayServiceArgument.DRIVE_MODE): cv.string,
    }
)


def _get_entry_for_device(call: ServiceCall) -> OpenDisplayConfigEntry:
    """Return the config entry for the device targeted by a service call."""
    config_entry: OpenDisplayConfigEntry
    _, config_entry = service.async_get_device_and_config_entry(
        call.hass, DOMAIN, call.data[CommonServiceArgument.DEVICE_ID]
    )
    return config_entry


def _load_image(path: str) -> PILImage.Image:
    """Load an image from disk and apply EXIF orientation."""
    image = PILImage.open(path)
    image.load()
    return ImageOps.exif_transpose(image)


def _load_image_from_bytes(data: bytes) -> PILImage.Image:
    """Load an image from bytes and apply EXIF orientation."""
    image = PILImage.open(io.BytesIO(data))
    image.load()
    return ImageOps.exif_transpose(image)


async def _async_download_image(hass: HomeAssistant, url: str) -> PILImage.Image:
    """Download an image from a URL and return a PIL Image."""
    if not url.startswith(("http://", "https://")):
        url = get_url(hass) + async_sign_path(
            hass, url, timedelta(minutes=5), use_content_user=True
        )
    session = async_get_clientsession(hass)
    try:
        async with session.get(url) as resp:
            resp.raise_for_status()
            data = await resp.read()
    except aiohttp.ClientError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="media_download_error",
            translation_placeholders={"error": str(err)},
        ) from err

    return await hass.async_add_executor_job(_load_image_from_bytes, data)


async def _async_get_pil_image(
    hass: HomeAssistant, image_data: dict[str, Any]
) -> PILImage.Image:
    """Return a PIL Image for the selected media."""
    media_content_id: str = image_data["media_content_id"]

    if (media_image := await async_get_media_image(hass, media_content_id)) is not None:
        return await hass.async_add_executor_job(
            _load_image_from_bytes, media_image.content
        )

    media = await async_resolve_media(hass, media_content_id, None)
    if media.path is not None:
        return await hass.async_add_executor_job(_load_image, str(media.path))
    return await _async_download_image(hass, media.url)


async def _async_upload_image(call: ServiceCall) -> None:
    """Handle the upload_image service call."""
    entry = _get_entry_for_device(call)
    address = entry.unique_id
    assert address is not None

    image_data: dict[str, Any] = call.data[OpenDisplayServiceArgument.IMAGE]
    rotation: Rotation = call.data[OpenDisplayServiceArgument.ROTATION]
    dither_mode: DitherMode = call.data[OpenDisplayServiceArgument.DITHER_MODE]
    refresh_mode: RefreshMode = call.data[OpenDisplayServiceArgument.REFRESH_MODE]
    fit_mode: FitMode = call.data[OpenDisplayServiceArgument.FIT_MODE]
    tone_compression_pct: float | None = call.data.get(
        OpenDisplayServiceArgument.TONE_COMPRESSION
    )
    tone_compression = (
        tone_compression_pct / 100.0 if tone_compression_pct is not None else 0.0
    )
    # An empty field means the default refresh, like an absent one.
    drive_mode: str | None = (
        call.data.get(OpenDisplayServiceArgument.DRIVE_MODE) or None
    )
    if drive_mode is not None and tone_compression_pct is not None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="drive_mode_tone_compression",
        )

    ble_device = async_ble_device_from_address(call.hass, address, connectable=True)
    if ble_device is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={
                "address": address,
                "reason": async_address_reachability_diagnostics(
                    call.hass,
                    address.upper(),
                    BluetoothReachabilityIntent.CONNECTION,
                ),
            },
        )

    current = asyncio.current_task()
    if (prev := entry.runtime_data.upload_task) is not None and not prev.done():
        prev.cancel()
        await asyncio.wait({prev})
    entry.runtime_data.upload_task = current

    try:
        pil_image = await _async_get_pil_image(call.hass, image_data)

        raw_key = entry.data.get(CONF_ENCRYPTION_KEY)
        if raw_key is not None and len(raw_key) != 32:
            entry.async_start_reauth(call.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="authentication_error"
            )
        try:
            encryption_key = bytes.fromhex(raw_key) if raw_key is not None else None
        except ValueError as err:
            entry.async_start_reauth(call.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="authentication_error"
            ) from err

        async with connect(
            address=address,
            ble_device=ble_device,
            encryption_key=encryption_key,
        ) as device:
            if device.legacy.capabilities is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="display_not_supported",
                )
            if drive_mode is None:
                await device.legacy.upload_image(
                    pil_image,
                    refresh_mode=refresh_mode,
                    dither_mode=dither_mode,
                    tone=tone_compression,
                    fit=fit_mode,
                    rotate=rotation,
                )
            else:
                try:
                    device.display.drive_mode(drive_mode)
                except ValueError as err:
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="unknown_drive_mode",
                        translation_placeholders={
                            "drive_mode": drive_mode,
                            "available": ", ".join(device.profile.drive_mode_names)
                            or "-",
                        },
                    ) from err
                await device.display.show(
                    pil_image,
                    mode=drive_mode,
                    refresh_mode=refresh_mode,
                    dither_mode=dither_mode,
                    fit=fit_mode,
                    rotate=rotation,
                )
    except asyncio.CancelledError:
        return
    except (
        AuthenticationFailedError,
        AuthenticationRequiredError,
        Sec2KeyRequiredError,
    ) as err:
        entry.async_start_reauth(call.hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="authentication_error"
        ) from err
    except OpenDisplayError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="upload_error"
        ) from err
    finally:
        if entry.runtime_data.upload_task is current:
            entry.runtime_data.upload_task = None


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register OpenDisplay services."""
    hass.services.async_register(
        DOMAIN,
        OpenDisplayService.UPLOAD_IMAGE,
        _async_upload_image,
        schema=SCHEMA_UPLOAD_IMAGE,
    )
