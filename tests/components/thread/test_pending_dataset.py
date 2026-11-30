"""Test the pending dataset bookkeeping shared by border router integrations."""

from homeassistant.components.thread import async_get_dataset_lock
from homeassistant.core import HomeAssistant

XPAN_A = "f642646da209b1c0"
XPAN_B = "1111111122222222"


async def test_dataset_lock_is_shared(hass: HomeAssistant) -> None:
    """Every caller gets the same lock."""
    assert async_get_dataset_lock(hass) is async_get_dataset_lock(hass)
