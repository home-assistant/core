"""Entity suggestions from KNX data sources."""

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from ...const import DOMAIN
from .areas import async_suggested_areas
from .base import SuggestionProvider
from .const import (
    EntitySuggestion,
    EntitySuggestionsResult,
    ProviderSuggestion,
    SuggestedArea,
    SuggestionFilter,
)
from .existing_config import ExistingConfigSuggestionProvider
from .functional_blocks import FunctionalBlockSuggestionProvider
from .functions import FunctionSuggestionProvider

if TYPE_CHECKING:
    from ...knx_module import KNXModule

# the order of the sources from the most reliable to the weakest: the frontend
# shows the providers and their groups in this order
SUGGESTION_PROVIDERS: list[SuggestionProvider] = [
    FunctionalBlockSuggestionProvider(),
    ExistingConfigSuggestionProvider(),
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


async def async_get_suggested_areas(
    hass: HomeAssistant, knx: KNXModule
) -> dict[str, SuggestedArea]:
    """The suggested area of each space of the project, by its identifier."""
    project = await knx.project.get_knxproject()
    if project is None:
        return {}
    return async_suggested_areas(hass, project.get("locations") or {})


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
    suggested_areas = await async_get_suggested_areas(hass, knx)
    result = EntitySuggestionsResult(suggestions=[], providers={})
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
            }
            if _matches(suggestion, suggestion_filter):
                result["suggestions"].append(suggestion)
    return result
