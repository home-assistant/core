"""Entity suggestions from KNX data sources."""

from typing import TYPE_CHECKING

from xknxproject.models import Space

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from ..const import CONF_GA_STATE, CONF_GA_WRITE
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
# Building functions come before functional blocks, as they carry the name, the
# room and the type from the planning.
SUGGESTION_PROVIDERS: list[SuggestionProvider] = [
    ExistingConfigSuggestionProvider(),
    FunctionSuggestionProvider(),
    FunctionalBlockSuggestionProvider(),
]


def _entity_ids_by_group_address(knx: KNXModule) -> dict[str, list[str]]:
    """Map group addresses to the ids of entities using them, disabled ones included."""
    return {
        group_address: [
            entity_id
            for entity in entities
            if (entity_id := entity["entity_id"]) is not None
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
# of these, the main command - other channel keys, eg. a brightness or a
# position, may be central addresses of several channels
_MAIN_KEYS: dict[str, tuple[str, ...]] = {
    **_CHANNEL_KEYS,
    Platform.COVER: ("ga_up_down",),
    Platform.FAN: ("ga_switch",),
    Platform.LIGHT: ("ga_switch",),
}


def _addresses(
    suggestion: ProviderSuggestion,
    keys: dict[str, tuple[str, ...]],
    slot: str,
    platform_filter: str | None,
) -> set[str]:
    """Return the addresses of a slot of the given keys of a suggestion."""
    return {
        address
        for platform, platform_suggestion in suggestion["suggestions"].items()
        if platform_filter in (None, platform)
        for path, ga_config in iter_ga_configs(platform_suggestion["knx"])
        if platform not in keys or path[0] in keys[platform]
        if (address := project_address(ga_config.get(slot))) is not None
    }


def _key_addresses(
    suggestion: ProviderSuggestion, platform_filter: str | None
) -> tuple[set[str], set[str]]:
    """Return the main and the channel addresses of a suggestion.

    These are write addresses - or, if no platform of the suggestion writes,
    state addresses. A suggestion without a main command, eg. a cover only
    moved by position, is identified by its channel addresses.
    """
    for slot in (CONF_GA_WRITE, CONF_GA_STATE):
        if channel := _addresses(suggestion, _CHANNEL_KEYS, slot, platform_filter):
            main = _addresses(suggestion, _MAIN_KEYS, slot, platform_filter)
            return main or channel, channel
    return set(), set()


def _set_overlapping_suggestion_ids(
    suggestions: list[EntitySuggestion], platform_filter: str | None
) -> None:
    """Relate suggestions that may control the same channel.

    Two suggestions are related if a main address of one is a channel address
    of the other - a shared central brightness or position alone doesn't
    relate them. With a platform filter, only that platform's config counts.
    """
    key_addresses = [
        _key_addresses(suggestion, platform_filter) for suggestion in suggestions
    ]
    positions_by_main: dict[str, set[int]] = {}
    positions_by_channel: dict[str, set[int]] = {}
    for position, (main, channel) in enumerate(key_addresses):
        for address in main:
            positions_by_main.setdefault(address, set()).add(position)
        for address in channel:
            positions_by_channel.setdefault(address, set()).add(position)
    for position, suggestion in enumerate(suggestions):
        main, channel = key_addresses[position]
        related = {
            other for address in main for other in positions_by_channel.get(address, ())
        } | {
            other for address in channel for other in positions_by_main.get(address, ())
        }
        suggestion["overlapping_suggestion_ids"] = [
            suggestions[other]["id"] for other in sorted(related - {position})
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
    entity_ids_by_group_address = _entity_ids_by_group_address(knx)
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
    _set_overlapping_suggestion_ids(suggestions, suggestion_filter.platform)
    result["suggestions"] = suggestions
    return result
