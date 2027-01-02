"""LLM tools for the search integration."""

from collections.abc import Callable, Iterable, Iterator
from functools import partial
import heapq
from itertools import chain
from typing import override

import probatio

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.group import DOMAIN as GROUP_DOMAIN
from homeassistant.components.llm import LLMTools
from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
from homeassistant.helpers.entity import entity_sources
from homeassistant.helpers.group import get_group_entities
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    async_resolve_short_config_entry_id,
    format_short_config_entry_ids,
    rank_name_match,
)
from homeassistant.util.json import JsonObjectType

from . import DOMAIN, ItemType, Searcher

SEARCH_LLM_PROMPT = (
    "When you use an existing entity, get its entity_id from a result first, for "
    "example with search__search. Never guess it from the name. Home Assistant "
    "also saves a configuration with an entity_id that does not exist, and does "
    "not warn you."
)

_LIMIT = 5
_OWN_TYPE_DOMAINS = {AUTOMATION_DOMAIN, SCRIPT_DOMAIN, SCENE_DOMAIN}

_RELATED_LIMIT = 50
_RELATED_INSTRUCTIONS = (
    f"Each type shows at most {_RELATED_LIMIT} results. To get the next results "
    "of one type, call this tool again with the same item, set type to that "
    "type, and set offset to its next_offset."
)
_ITEM_TYPES = [item_type.value for item_type in ItemType]

type _Item = tuple[str, str | None, Iterable[str], Iterable[str], Iterable[str]]
"""ID, display name, names, aliases and other fields of an item."""


def _set(*values: str | None) -> Iterator[str]:
    """Yield the values that are set."""
    return (value for value in values if value)


def _entity_aliases(
    hass: HomeAssistant, ent_reg: er.EntityRegistry, entity_id: str
) -> Iterator[str]:
    """Yield the aliases of an entity."""
    if entry := ent_reg.async_get(entity_id):
        yield from er.async_get_entity_aliases(hass, entry)


def _entity_item(
    hass: HomeAssistant, ent_reg: er.EntityRegistry, state: State
) -> _Item:
    """Return the item for an entity."""
    return (
        state.entity_id,
        state.name,
        (state.name,),
        _entity_aliases(hass, ent_reg, state.entity_id),
        (state.entity_id,),
    )


def _disabled_entities(
    hass: HomeAssistant, ent_reg: er.EntityRegistry, include: Callable[[str], bool]
) -> Iterator[_Item]:
    """Yield the disabled entities of the included domains.

    Disabled entities have no state, so they come from the entity registry.
    """
    for entry in ent_reg.entities.values():
        if (
            entry.disabled
            and include(entry.domain)
            and hass.states.get(entry.entity_id) is None
        ):
            name = er.async_get_full_entity_name(hass, entry) or None
            yield (
                entry.entity_id,
                name,
                _set(name),
                er.async_get_entity_aliases(hass, entry),
                (entry.entity_id,),
            )


def _entities(hass: HomeAssistant, include_disabled: bool) -> Iterator[_Item]:
    """Yield the entities that are not automations, scripts or scenes."""
    ent_reg = er.async_get(hass)
    for state in hass.states.async_all():
        if state.domain not in _OWN_TYPE_DOMAINS:
            yield _entity_item(hass, ent_reg, state)
    if include_disabled:
        yield from _disabled_entities(
            hass, ent_reg, lambda domain: domain not in _OWN_TYPE_DOMAINS
        )


def _devices(hass: HomeAssistant, include_disabled: bool) -> Iterator[_Item]:
    """Yield the devices, including child devices."""
    dev_reg = dr.async_get(hass)
    for device in chain(dev_reg.devices, dev_reg.child_devices):
        if device.disabled and not include_disabled:
            continue
        yield (
            device.id,
            device.name_by_user or device.name,
            _set(device.name_by_user, device.name),
            (),
            # Child devices have no model or manufacturer.
            _set(device.model, device.manufacturer)
            if isinstance(device, dr.DeviceEntry)
            else (),
        )


def _areas(hass: HomeAssistant, include_disabled: bool) -> Iterator[_Item]:
    """Yield the areas."""
    for area in ar.async_get(hass).async_list_areas():
        yield area.id, area.name, (area.name,), area.aliases, ()


def _floors(hass: HomeAssistant, include_disabled: bool) -> Iterator[_Item]:
    """Yield the floors."""
    for floor in fr.async_get(hass).async_list_floors():
        yield floor.floor_id, floor.name, (floor.name,), floor.aliases, ()


def _labels(hass: HomeAssistant, include_disabled: bool) -> Iterator[_Item]:
    """Yield the labels."""
    for label in lr.async_get(hass).async_list_labels():
        yield label.label_id, label.name, (label.name,), (), ()


def _domain_entities(
    domain: str, hass: HomeAssistant, include_disabled: bool
) -> Iterator[_Item]:
    """Yield the entities of a domain."""
    ent_reg = er.async_get(hass)
    for state in hass.states.async_all(domain):
        yield _entity_item(hass, ent_reg, state)
    if include_disabled:
        yield from _disabled_entities(hass, ent_reg, domain.__eq__)


_ITEMS: dict[str, Callable[[HomeAssistant, bool], Iterator[_Item]]] = {
    "entity": _entities,
    "device": _devices,
    "area": _areas,
    "floor": _floors,
    "label": _labels,
    "automation": partial(_domain_entities, AUTOMATION_DOMAIN),
    "script": partial(_domain_entities, SCRIPT_DOMAIN),
    "scene": partial(_domain_entities, SCENE_DOMAIN),
}


def _search(
    items: Iterator[_Item], query: str, offset: int
) -> tuple[int, JsonObjectType]:
    """Return the number of matches and the matches after the offset.

    Only the best offset + limit matches are kept in memory.
    """
    total = 0

    def matches() -> Iterator[tuple[int, str, str, str | None]]:
        nonlocal total
        for item_id, name, names, aliases, other in items:
            if (rank := rank_name_match(query, names, aliases, other)) is not None:
                total += 1
                yield rank, (name or "").casefold(), item_id, name

    best = heapq.nsmallest(offset + _LIMIT, matches())
    return total, {item_id: name for _, _, item_id, name in best[offset:]}


class SearchTool(Tool):
    """LLM Tool to search Home Assistant by name."""

    name = "search__search"
    title = "Search Home Assistant"
    description = (
        "Search entities, devices, areas, floors, labels, automations, scripts and "
        "scenes by name. Returns the ID and name of each match, grouped by type."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "query", description="Text to find, case-insensitive."
            ): probatio.All(str, probatio.NonEmpty()),
            probatio.Optional(
                "type", description="Return only results of this type."
            ): probatio.In(list(_ITEMS)),
            probatio.Optional(
                "offset",
                description=(
                    "Number of results to skip. Requires type. Use the "
                    "next_offset of the previous result."
                ),
                default=0,
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=0)),
            probatio.Optional(
                "include_disabled",
                description="Also return disabled entities and devices.",
                default=False,
            ): probatio.All(probatio.Boolean(), bool),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Search Home Assistant."""
        args = self.parameters(tool_input.tool_args)
        query: str = args["query"].casefold()
        item_type: str | None = args.get("type")
        offset: int = args["offset"]
        include_disabled: bool = args["include_disabled"]

        if offset and item_type is None:
            return ToolResult(
                data={"error": "Set type to get more results of that type."},
                error=True,
            )

        result: JsonObjectType = {}
        for type_ in [item_type] if item_type else _ITEMS:
            total, results = _search(
                _ITEMS[type_](hass, include_disabled), query, offset
            )
            if not total:
                continue
            group: JsonObjectType = {"total": total, "results": results}
            if (next_offset := offset + _LIMIT) < total:
                # Models overlook this when it comes after the results.
                group = {
                    "incomplete": (
                        f"Only {len(results)} of {total} results. If the request is "
                        "about all of them, first call this tool again with type "
                        f"'{type_}' and offset {next_offset}."
                    ),
                    "next_offset": next_offset,
                    **group,
                }
            result[type_] = group

        return ToolResult(data=result)


def _name(hass: HomeAssistant, item_type: ItemType, item_id: str) -> str | None:
    """Return the name of an item.

    Raises KeyError if the item does not exist.
    """
    match item_type:
        case ItemType.AREA:
            return ar.async_get(hass).areas[item_id].name
        case ItemType.FLOOR:
            return fr.async_get(hass).floors[item_id].name
        case ItemType.LABEL:
            return lr.async_get(hass).labels[item_id].name
        case ItemType.DEVICE:
            if device := dr.async_get(hass).async_get(item_id):
                return device.name_by_user or device.name
        case ItemType.CONFIG_ENTRY:
            if entry := hass.config_entries.async_get_entry(item_id):
                return entry.title
        case ItemType.INTEGRATION:
            if (
                item_id in hass.config.all_components
                or hass.config_entries.async_has_entries(item_id)
            ):
                return None
        case ItemType.AUTOMATION_BLUEPRINT | ItemType.SCRIPT_BLUEPRINT:
            # A blueprint is a file, it is only known when something uses it
            return None
        case _:
            entity = er.async_get(hass).async_get(item_id)
            if item_type != ItemType.ENTITY and not item_id.startswith(f"{item_type}."):
                # Modern groups use the domain of their members.
                if item_type != ItemType.GROUP or (
                    item_id not in get_group_entities(hass)
                    and (entity is None or entity.platform != GROUP_DOMAIN)
                ):
                    raise KeyError(item_id)
            if state := hass.states.get(item_id):
                return state.name
            if entity:
                return er.async_get_full_entity_name(hass, entity) or None
    raise KeyError(item_id)


class GetRelatedTool(Tool):
    """LLM Tool to get the items that are related to an item."""

    name = "search__get_related"
    title = "Get related items"
    description = (
        "Get the items that are related to an item. For an entity, device, area, "
        "floor or label: the automations, scripts, scenes and groups that use it. "
        "For an automation, script or scene: the entities, devices and areas that "
        "it uses. For a config entry or an integration: its devices and entities. "
        "Before renaming or deleting an entity, use item_type='entity' and "
        "include_disabled=true to look for references, even for an automation, "
        "script or scene. This also finds what still uses an entity that no longer "
        "exists. The search skips dashboards and automations disabled "
        "in the entity registry. An empty result does not rule out references. "
        "Returns the ID and name of each related item, grouped by type."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "item_type", description="The type of the item."
            ): probatio.In(_ITEM_TYPES),
            probatio.Required(
                "item_id",
                description=(
                    "The ID of the item. This is the entity_id for an entity, "
                    "automation, script, scene, group or person, the entry_id "
                    "from config__get_config_entries for a config entry, the "
                    "domain for an integration, and the path for a blueprint."
                ),
            ): probatio.All(str, probatio.NonEmpty()),
            probatio.Optional(
                "type", description="Return only related items of this type."
            ): probatio.In(_ITEM_TYPES),
            probatio.Optional(
                "offset",
                description=(
                    "Number of results to skip. Requires type. Use the "
                    "next_offset of the previous result."
                ),
                default=0,
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=0)),
            probatio.Optional(
                "include_disabled",
                description="Also return disabled entities.",
                default=False,
            ): probatio.All(probatio.Boolean(), bool),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the related items."""
        args = self.parameters(tool_input.tool_args)
        item_type = ItemType(args["item_type"])
        item_id: str = args["item_id"]
        related_type: str | None = args.get("type")
        offset: int = args["offset"]

        if offset and related_type is None:
            return ToolResult(
                data={"error": "Set type to get more results of that type."},
                error=True,
            )

        try:
            if item_type is ItemType.CONFIG_ENTRY and ":" in item_id:
                item_id = async_resolve_short_config_entry_id(hass, item_id).entry_id
            else:
                _name(hass, item_type, item_id)
            exists = True
        except KeyError, HomeAssistantError:
            exists = False

        related: dict[str, set[str]] = {}
        # An entity that no longer exists can still be in use
        if exists or item_type is ItemType.ENTITY:
            related = Searcher(
                hass,
                entity_sources(hass),
                include_disabled_entities=args["include_disabled"],
            ).async_search(item_type, item_id)
        if not exists and not related:
            return ToolResult(
                data={"error": f"The {item_type} '{item_id}' does not exist."},
                error=True,
            )

        result: JsonObjectType = {}
        has_more = False
        entity_registry = er.async_get(hass)
        for type_, item_ids in sorted(related.items()):
            if related_type is not None and type_ != related_type:
                continue
            # Searcher filters disabled entities only when it traverses a device.
            if not args["include_disabled"] and (
                type_ == ItemType.ENTITY or type_ in Searcher.EXIST_AS_ENTITY
            ):
                item_ids = {
                    entity_id
                    for entity_id in item_ids
                    if (entry := entity_registry.async_get(entity_id)) is None
                    or not entry.disabled
                }
                if not item_ids:
                    continue
            results: JsonObjectType = {}
            for related_id in sorted(item_ids)[offset : offset + _RELATED_LIMIT]:
                try:
                    results[related_id] = _name(hass, ItemType(type_), related_id)
                except KeyError:
                    # An automation can use an entity that does not exist
                    results[related_id] = None
            if type_ == ItemType.CONFIG_ENTRY:
                short_ids = format_short_config_entry_ids(
                    hass.config_entries.async_entries()
                )
                results = {
                    short_ids.get(key, key): name for key, name in results.items()
                }
            group: JsonObjectType = {"total": len(item_ids), "results": results}
            if (next_offset := offset + _RELATED_LIMIT) < len(item_ids):
                group["next_offset"] = next_offset
                has_more = True
            # The types of the searcher are enum members
            result[str(type_)] = group

        if related_type is None and has_more:
            result["instructions"] = _RELATED_INSTRUCTIONS
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the search LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[SearchTool(), GetRelatedTool()], prompt=SEARCH_LLM_PROMPT)
