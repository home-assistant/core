"""Support for LIFX."""

from ipaddress import ip_address
import re
from socket import SOCK_DGRAM
from typing import TYPE_CHECKING, Any, TypedDict

from lifx import HSBK, Colors, LifxError, Theme, ThemeLibrary

from homeassistant.components.light import LightServiceArgument
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import color as color_util

from .const import CONF_SERIAL, DOMAIN, LOGGER

if TYPE_CHECKING:
    from .coordinator import LIFXConfigEntry


def _theme_sort_key(slug: str) -> tuple[str, str]:
    """Order themes as the LIFX app does: by category, then by name."""
    theme = ThemeLibrary.get(slug)
    if TYPE_CHECKING:
        # Only custom themes lack these; every library theme has both
        assert theme.category is not None
        assert theme.unicode_name is not None
    return theme.category, theme.unicode_name.casefold()


# A rename alias would repeat its successor's label, so dropdowns leave it out
THEME_OPTIONS = sorted(
    (
        slug
        for slug in ThemeLibrary.get_available_themes()
        if ThemeLibrary.get(slug).disposition != "renamed"
    ),
    key=_theme_sort_key,
)


def _theme_select_sort_key(slug: str) -> tuple[str, str, bool]:
    """Order themes as the app does, with each rename alias after its successor."""
    return *_theme_sort_key(slug), ThemeLibrary.get(slug).disposition == "renamed"


# The Theme select offered rename aliases before the rename, so automations may
# still pick them
THEME_SELECT_OPTIONS = sorted(
    ThemeLibrary.get_available_themes(), key=_theme_select_sort_key
)


def resolve_renamed_theme(name: str) -> Theme:
    """Return a library theme, following a rename to the theme it became.

    The library records the slug it paints, and the dropdowns only offer the
    successor, so painting the alias itself would leave the selects blank.
    """
    theme = ThemeLibrary.get(name)
    if theme.disposition == "renamed" and theme.replaced_by is not None:
        return ThemeLibrary.get(theme.replaced_by)
    return theme


_SERIAL_PATTERN = re.compile(
    r"(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2})", re.IGNORECASE
)


def normalize_serial(value: str) -> str:
    """Return a raw twelve-character LIFX protocol serial."""
    if not isinstance(value, str) or _SERIAL_PATTERN.fullmatch(value) is None:
        raise ValueError(f"Invalid LIFX serial: {value}")
    return value.replace(":", "").lower()


async def async_resolve_host(hass: HomeAssistant, host: str) -> str:
    """Return the literal address of a host, which the library requires."""
    try:
        ip_address(host)
    except ValueError:
        pass
    else:
        return host
    results = await hass.loop.getaddrinfo(host, None, type=SOCK_DGRAM)
    sockaddr = results[0][4]
    address = sockaddr[0]
    if TYPE_CHECKING:
        assert isinstance(address, str)
    # The library rejects a link-local address without its interface
    if len(sockaddr) == 4 and sockaddr[3]:
        return f"{address}%{sockaddr[3]}"
    return address


@callback
def async_entry_serial(entry: LIFXConfigEntry) -> str | None:
    """Return a raw serial for an entry of either version, if it holds one."""
    serial = entry.data.get(CONF_SERIAL, entry.unique_id) or ""
    try:
        return normalize_serial(serial)
    except ValueError:
        return None


class HSBKChanges(TypedDict):
    """Color components requested by a Home Assistant service call."""

    hue: float | None
    saturation: float | None
    brightness: float | None
    kelvin: int | None


def parse_hsbk_changes(
    *,
    color_name: str | None = None,
    hs_color: tuple[float, float] | None = None,
    rgb_color: tuple[int, int, int] | None = None,
    xy_color: tuple[float, float] | None = None,
    color_temp_kelvin: int | None = None,
    brightness: int | None = None,
    brightness_pct: float | None = None,
    **_: Any,
) -> HSBKChanges:
    """Return the public-unit color components a service call asks to change."""
    hue: float | None = None
    saturation: float | None = None
    fraction: float | None = None
    kelvin: int | None = None

    if color_name is not None:
        try:
            hue, saturation = color_util.color_RGB_to_hs(
                *color_util.color_name_to_rgb(color_name)
            )
        except ValueError:
            LOGGER.warning(
                "Got unknown color %s, falling back to neutral white", color_name
            )
            hue, saturation = (0.0, 0.0)

    if hs_color is not None:
        hue, saturation = hs_color
    elif rgb_color is not None:
        hue, saturation = color_util.color_RGB_to_hs(*rgb_color)
    elif xy_color is not None:
        hue, saturation = color_util.color_xy_to_hs(*xy_color)

    if hue is not None:
        assert saturation is not None
        saturation /= 100
        kelvin = Colors.WHITE_NEUTRAL.kelvin

    if color_temp_kelvin is not None:
        kelvin = color_temp_kelvin
        saturation = 0.0

    if brightness is not None:
        fraction = brightness / 255
    elif brightness_pct is not None:
        fraction = brightness_pct / 100

    return HSBKChanges(
        hue=hue, saturation=saturation, brightness=fraction, kelvin=kelvin
    )


def device_error(err: LifxError) -> HomeAssistantError:
    """Return the error to raise when a device rejects or ignores a command."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="device_error",
        translation_placeholders={"error": str(err)},
    )


def replace_hsbk(base: HSBK, changes: HSBKChanges) -> HSBK:
    """Apply requested changes to a color, rejecting values the device cannot take."""
    try:
        return base.replace(**changes)
    except ValueError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_color",
            translation_placeholders={"error": str(err)},
        ) from err


def overwrites_existing_color(changes: HSBKChanges) -> bool:
    """Return whether a change leaves nothing of the color it is applied to.

    Such a change does not depend on what was there before, so the device does
    not have to be read first. Hue only has to be given when the result ends up
    saturated enough to show it.
    """
    return (
        changes["brightness"] is not None
        and changes["saturation"] is not None
        and changes["kelvin"] is not None
        and (changes["hue"] is not None or changes["saturation"] == 0)
    )


def requested(changes: HSBKChanges) -> bool:
    """Return whether a service call asked for any color component."""
    return any(value is not None for value in changes.values())


def changes_only_brightness(changes: HSBKChanges) -> bool:
    """Return whether a service call asked for brightness and no other component."""
    return changes["brightness"] is not None and all(
        value is None for name, value in changes.items() if name != "brightness"
    )


def find_hsbk(base: HSBK, **kwargs: Any) -> HSBK | None:
    """Return a requested color merged onto a base color, or None if unchanged."""
    changes = parse_hsbk_changes(**kwargs)
    if not requested(changes):
        return None
    return replace_hsbk(base, changes)


def palette_fraction(value: float) -> float:
    """Return a palette saturation or brightness as a fraction of one."""
    # The action examples give these as either a fraction or a percentage, so a
    # value of one or less is a fraction and anything larger is a percentage
    return value if value <= 1 else value / 100


def resolve_brightness_step(kwargs: dict[str, Any], current_brightness: int) -> None:
    """Turn a relative brightness step into the absolute brightness it asks for."""
    if LightServiceArgument.BRIGHTNESS_STEP in kwargs:
        brightness = current_brightness + kwargs.pop(
            LightServiceArgument.BRIGHTNESS_STEP
        )
    elif LightServiceArgument.BRIGHTNESS_STEP_PCT in kwargs:
        brightness_pct = round(current_brightness / 255 * 100)
        brightness = round(
            (brightness_pct + kwargs.pop(LightServiceArgument.BRIGHTNESS_STEP_PCT))
            / 100
            * 255
        )
    else:
        return
    kwargs[LightServiceArgument.BRIGHTNESS] = max(0, min(255, brightness))
