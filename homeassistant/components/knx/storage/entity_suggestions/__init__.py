"""Entity suggestions from KNX data sources."""

from typing import TYPE_CHECKING

from xknxproject.models import Space

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from ...const import DOMAIN
from .areas import async_suggested_areas
from .base import SuggestionProvider
from .const import (
    EntitySuggestion,
    EntitySuggestionsResult,
    ProviderSuggestion,
    SuggestionFilter,
)
from .existing_config import (
    ExistingConfigSuggestionProvider,
    iter_ga_configs,
    project_address,
)
from .functional_blocks import FunctionalBlockSuggestionProvider
from .functions import FunctionSuggestionProvider

if TYPE_CHECKING:
    from ...knx_module import KNXModule

# the order of the sources from the most reliable to the weakest: the frontend
# shows the providers and their groups in this order, and of overlapping
# suggestions the first one is preferred. Configured channels come first, as
# they carry options project data can't - eg. travel times or inverted states.
SUGGESTION_PROVIDERS: list[SuggestionProvider] = [
    ExistingConfigSuggestionProvider(),
    FunctionalBlockSuggestionProvider(),
    FunctionSuggestionProvider(),
]


def _entity_ids_by_group_address(
    hass: HomeAssistant, knx: KNXModule
) -> dict[str, list[str]]:
    """Map group addresses to the ids of entities using them, disabled ones included."""
    entity_registry = er.async_get(hass)
    return {
        group_address: [
            entity_id
            for entity in entities
            if (
                entity_id := entity_registry.async_get_entity_id(
                    entity["platform"], DOMAIN, entity["unique_id"]
                )
            )
            is not None
        ]
        for group_address, entities in knx.get_group_address_entities().items()
    }


def _existing_entity_ids(
    suggestion: ProviderSuggestion, entity_ids_by_group_address: dict[str, list[str]]
) -> list[str]:
    """Report entities already using the group addresses of a suggestion."""
    return sorted(
        {
            entity_id
            for platform_suggestion in suggestion["suggestions"].values()
            for group_address in platform_suggestion["matched_group_addresses"]
            for entity_id in entity_ids_by_group_address.get(
                group_address["address"], ()
            )
        }
    )


# keys of the `knx` config whose addresses identify the channel of an entity;
# other keys of these platforms - eg. an operation mode, a central heating/cooling
# switchover, a slat angle or a color temperature - are often shared by distinct
# channels. Platforms not listed are identified by all their addresses.
_CHANNEL_KEYS: dict[str, tuple[str, ...]] = {
    Platform.CLIMATE: ("target_temperature",),
    Platform.COVER: ("ga_up_down", "ga_position_set"),
    Platform.FAN: ("ga_switch", "speed"),
    Platform.LIGHT: ("ga_switch", "ga_brightness", "color"),
}


def _key_addresses(suggestion: ProviderSuggestion) -> set[str]:
    """Return the addresses identifying the channel a suggestion controls.

    These are the write addresses of its channel keys - or, if no platform of
    the suggestion writes, the state addresses.
    """
    ga_configs = [
        ga_config
        for platform, platform_suggestion in suggestion["suggestions"].items()
        for path, ga_config in iter_ga_configs(platform_suggestion["knx"])
        if platform not in _CHANNEL_KEYS or path[0] in _CHANNEL_KEYS[platform]
    ]
    for slot in ("write", "state"):
        if addresses := {
            address
            for ga_config in ga_configs
            if (address := project_address(ga_config.get(slot))) is not None
        }:
            return addresses
    return set()


def _set_overlapping_suggestion_ids(suggestions: list[EntitySuggestion]) -> None:
    """Relate suggestions that control the same channel."""
    key_addresses = [_key_addresses(suggestion) for suggestion in suggestions]
    positions_by_address: dict[str, list[int]] = {}
    for position, addresses in enumerate(key_addresses):
        for address in addresses:
            positions_by_address.setdefault(address, []).append(position)
    for position, suggestion in enumerate(suggestions):
        suggestion["overlapping_suggestion_ids"] = [
            suggestions[other]["id"]
            for other in sorted(
                {
                    other
                    for address in key_addresses[position]
                    for other in positions_by_address[address]
                }
                - {position}
            )
        ]


def _matches(suggestion: EntitySuggestion, suggestion_filter: SuggestionFilter) -> bool:
    """Check a suggestion against a filter."""
    if (
        suggestion_filter.platform is not None
        and suggestion_filter.platform not in suggestion["suggestions"]
    ):
        return False
    if (
        suggestion_filter.group_id is not None
        and suggestion_filter.group_id != suggestion["group_id"]
    ):
        return False
    return suggestion_filter.include_configured or not suggestion["existing_entity_ids"]


async def async_get_project_locations(knx: KNXModule) -> dict[str, Space]:
    """The building structure of the project; empty without a project."""
    project = await knx.project.get_knxproject()
    if project is None:
        return {}
    return project.get("locations") or {}


async def async_get_entity_suggestions(
    hass: HomeAssistant,
    knx: KNXModule,
    suggestion_filter: SuggestionFilter | None = None,
) -> EntitySuggestionsResult:
    """Generate entity suggestions from all providers.

    Providers generate everything they know about. Duplicate detection and
    filtering are done here so they behave the same for every source.
    Results are not windowed - a caller that has to bound its response
    applies its own limit.
    """
    suggestion_filter = suggestion_filter or SuggestionFilter()
    entity_ids_by_group_address = _entity_ids_by_group_address(hass, knx)
    suggested_areas = async_suggested_areas(
        hass, await async_get_project_locations(knx)
    )
    result = EntitySuggestionsResult(suggestions=[], providers={})
    suggestions: list[EntitySuggestion] = []
    for provider in SUGGESTION_PROVIDERS:
        provider_result = await provider.async_get_suggestions(hass, knx)
        result["providers"][provider.provider_id] = provider_result["hints"]
        for provider_suggestion in provider_result["suggestions"]:
            suggestion: EntitySuggestion = {
                **provider_suggestion,
                "id": f"{provider.provider_id}_{provider_suggestion['id']}",
                "source": provider.provider_id,
                "existing_entity_ids": _existing_entity_ids(
                    provider_suggestion, entity_ids_by_group_address
                ),
                "suggested_area": suggested_areas.get(space_id)
                if (space_id := provider_suggestion["space_id"]) is not None
                else None,
                "overlapping_suggestion_ids": [],
            }
            if _matches(suggestion, suggestion_filter):
                suggestions.append(suggestion)
    # related within the result, so every id can be resolved
    _set_overlapping_suggestion_ids(suggestions)
    result["suggestions"] = suggestions
    return result
