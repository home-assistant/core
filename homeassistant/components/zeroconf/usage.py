"""Zeroconf usage utility to warn about multiple instances."""

from collections.abc import Callable
from typing import Any

import zeroconf

from homeassistant.helpers.frame import ReportBehavior, report_usage

from .models import HaZeroconf


def install_multiple_zeroconf_catcher(hass_zc: HaZeroconf) -> Callable[[], None]:
    """Wrap the Zeroconf class to return the shared instance.

    Only if multiple instances are detected.

    Returns a callable that disables the catcher, so new instances can be
    created again once the shared instance is closed.
    """
    zc_class = zeroconf.Zeroconf
    original_new = zc_class.__dict__.get("__new__")
    original_init = zc_class.__init__
    shared_zc: HaZeroconf | None = hass_zc

    def new_zeroconf_new(cls: type[zeroconf.Zeroconf], *k: Any, **kw: Any) -> Any:
        if shared_zc is None:
            if original_new is None:
                # No arguments, object.__new__ rejects them once __new__ is patched
                return super(zc_class, cls).__new__(cls)
            return original_new(cls, *k, **kw)
        report_usage(
            (
                "attempted to create another Zeroconf instance. Please use the shared"
                " Zeroconf via await"
                " homeassistant.components.zeroconf.async_get_instance(hass)"
            ),
            exclude_integrations={"zeroconf"},
            core_behavior=ReportBehavior.LOG,
        )
        return shared_zc

    def new_zeroconf_init(self: zeroconf.Zeroconf, *k: Any, **kw: Any) -> None:
        if shared_zc is None:
            original_init(self, *k, **kw)

    zc_class.__new__ = new_zeroconf_new  # type: ignore[assignment]
    zc_class.__init__ = new_zeroconf_init  # type: ignore[method-assign]

    def disable() -> None:
        nonlocal shared_zc
        shared_zc = None

    return disable
