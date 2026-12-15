"""What the integration keeps in ``hass.data``, as one typed object."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

if TYPE_CHECKING:
    from aioespweaver import ESPWeaverApi
    from aioespweaver.profiles import RegistryCache

    from .profiles import ProfileStore


@dataclass
class DomainData:
    """What the integration holds for the lifetime of a run.

    The device API and the profile caches are shared by every entry, read on
    first use, and dropped once no entry owns the API anymore.
    """

    api: ESPWeaverApi | None = None
    api_owners: set[str] = field(default_factory=set)
    store: ProfileStore | None = None
    # The registries already built, over the library's service layer.
    registries: RegistryCache | None = None


DATA_KEY: HassKey[DomainData] = HassKey(DOMAIN)


@callback
def domain_data(hass: HomeAssistant) -> DomainData:
    """Return the integration's data, creating it on first use."""
    data = hass.data.get(DATA_KEY)
    if data is None:
        data = hass.data[DATA_KEY] = DomainData()
    return data


@callback
def drop_domain_data(hass: HomeAssistant) -> None:
    """Forget everything kept for this run."""
    hass.data.pop(DATA_KEY, None)
