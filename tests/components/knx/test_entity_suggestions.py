"""Test the KNX entity suggestion API."""

from typing import Any, override
from unittest.mock import patch

import pytest

from homeassistant.components.knx.project import STORAGE_KEY as KNX_PROJECT_STORAGE_KEY
from homeassistant.components.knx.storage.entity_suggestions import SUGGESTION_PROVIDERS
from homeassistant.components.knx.storage.entity_suggestions.base import (
    SuggestionProvider,
)
from homeassistant.components.knx.storage.entity_suggestions.const import (
    PlatformSuggestion,
    ProviderResult,
    ProviderSuggestion,
    SuggestedGroupAddress,
    SuggestedRegistryOptions,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er

from . import KnxEntityGenerator, KnxSuggestionGetter
from .conftest import KNXTestKit

# an entity is created on this address to test duplicate reporting
CONFIGURED_ADDRESS = "1/2/5"


def _suggestion(
    suggestion_id: str,
    platform: Platform,
    address: str,
    group_id: str = "1.1.1",
    space_id: str | None = None,
    device_class: str | None = None,
) -> ProviderSuggestion:
    """Build a suggestion as a provider would return it."""
    return ProviderSuggestion(
        id=suggestion_id,
        suggested_name=f"Entity {suggestion_id}",
        group_id=group_id,
        group_name="Device",
        space_id=space_id,
        secondary_info="Channel",
        platform_options=[platform.value],
        suggestions={
            platform.value: PlatformSuggestion(
                knx={"ga_switch": {"write": address}},
                registry=SuggestedRegistryOptions(device_class=device_class)
                if device_class
                else SuggestedRegistryOptions(),
                matched_group_addresses=[
                    SuggestedGroupAddress(address=address, name=f"GA {address}")
                ],
                unmatched=[],
            )
        },
        metadata={},
    )


class _StubProvider(SuggestionProvider):
    """Provider returning a fixed set of suggestions."""

    provider_id = "stub"

    @override
    async def async_get_suggestions(
        self, hass: HomeAssistant, knx: Any
    ) -> ProviderResult:
        """Return suggestions covering every filterable property."""
        return ProviderResult(
            suggestions=[
                _suggestion("light", Platform.LIGHT, "1/2/3", space_id="R-1"),
                _suggestion(
                    "cover",
                    Platform.COVER,
                    "1/2/4",
                    group_id="1.1.2",
                    space_id="B-1",
                    device_class="shutter",
                ),
                _suggestion("configured", Platform.LIGHT, CONFIGURED_ADDRESS),
            ],
            hints={"state": "ok"},
        )


def test_provider_requires_provider_id() -> None:
    """Test a provider without `provider_id` can not be instantiated."""

    class _IncompleteProvider(SuggestionProvider):
        @override
        async def async_get_suggestions(
            self, hass: HomeAssistant, knx: Any
        ) -> ProviderResult:
            return ProviderResult(suggestions=[], hints={})

    with pytest.raises(TypeError):
        _IncompleteProvider()  # type: ignore[abstract]


def test_provider_order() -> None:
    """Test the providers are ordered from the most reliable source to the weakest."""
    assert [provider.provider_id for provider in SUGGESTION_PROVIDERS] == [
        "cfg",
        "fn",
        "fb",
    ]


async def test_ws_get_entity_suggestions(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test suggestions of a provider are returned with their hints."""
    await knx.setup_integration()
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider()],
    ):
        result = await get_entity_suggestions()

    # ids are prefixed with the provider id so they stay unique across providers
    assert [suggestion["id"] for suggestion in result["suggestions"]] == [
        "stub_light",
        "stub_cover",
        "stub_configured",
    ]
    assert result["providers"] == {"stub": {"state": "ok"}}
    assert all(s["source"] == "stub" for s in result["suggestions"])
    # no entity uses these addresses yet
    assert all(not s["existing_entity_ids"] for s in result["suggestions"])
    # without a project there is no building structure to take areas from
    assert all(s["suggested_area"] is None for s in result["suggestions"])
    # registry options are suggested per platform, next to its `knx` options
    assert [
        platform_suggestion["registry"]
        for suggestion in result["suggestions"]
        for platform_suggestion in suggestion["suggestions"].values()
    ] == [{}, {"device_class": "shutter"}, {}]


async def test_ws_get_entity_suggestions_areas(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
    hass_storage: dict[str, Any],
    area_registry: ar.AreaRegistry,
) -> None:
    """Test suggestions get the area of the space they are placed in."""
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {
        "version": 1,
        "data": {
            "info": {
                "xknxproject_version": "3.11.1",
                "group_address_style": "ThreeLevel",
            },
            "group_addresses": {},
            "devices": {},
            "communication_objects": {},
            "locations": {
                "B-1": {
                    "type": "Building",
                    "identifier": "B-1",
                    "name": "House",
                    "spaces": {
                        "R-1": {
                            "type": "Room",
                            "identifier": "R-1",
                            "name": "Kitchen",
                            "spaces": {},
                        }
                    },
                }
            },
        },
    }
    kitchen = area_registry.async_create("Kitchen")
    await knx.setup_integration()
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider()],
    ):
        result = await get_entity_suggestions()

    assert {s["id"]: s["suggested_area"] for s in result["suggestions"]} == {
        "stub_light": {
            "name": "Kitchen",
            "floor": None,
            "area_id": kitchen.id,
            "floor_id": None,
        },
        # a building is no area
        "stub_cover": None,
        "stub_configured": None,
    }


async def test_ws_get_entity_suggestions_existing_entities(
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test entities using a suggested group address are reported centrally."""
    await knx.setup_integration()
    entity = await create_ui_entity(
        Platform.SWITCH, {"ga_switch": {"write": CONFIGURED_ADDRESS}}
    )
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider()],
    ):
        result = await get_entity_suggestions()

    by_id = {suggestion["id"]: suggestion for suggestion in result["suggestions"]}
    assert by_id["stub_configured"]["existing_entity_ids"] == [entity.entity_id]
    assert by_id["stub_light"]["existing_entity_ids"] == []


async def test_ws_get_entity_suggestions_disabled_existing_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    create_ui_entity: KnxEntityGenerator,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test a disabled entity still counts as using its group addresses."""
    await knx.setup_integration()
    entity = await create_ui_entity(
        Platform.SWITCH, {"ga_switch": {"write": CONFIGURED_ADDRESS}}
    )
    entity_registry.async_update_entity(
        entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity.entity_id) is None

    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider()],
    ):
        result = await get_entity_suggestions()
        unconfigured = await get_entity_suggestions(include_configured=False)

    by_id = {suggestion["id"]: suggestion for suggestion in result["suggestions"]}
    assert by_id["stub_configured"]["existing_entity_ids"] == [entity.entity_id]
    assert "stub_configured" not in [
        suggestion["id"] for suggestion in unconfigured["suggestions"]
    ]


async def test_ws_get_entity_suggestions_without_providers(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test an empty result when no provider generates suggestions."""
    await knx.setup_integration()
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [],
    ):
        result = await get_entity_suggestions()

    assert result == {"suggestions": [], "providers": {}}


async def test_ws_get_entity_suggestions_filtered(
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test narrowing down suggestions."""
    await knx.setup_integration()
    await create_ui_entity(
        Platform.SWITCH, {"ga_switch": {"write": CONFIGURED_ADDRESS}}
    )
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider()],
    ):
        by_platform = await get_entity_suggestions(platform=Platform.COVER)
        by_group = await get_entity_suggestions(group_id="1.1.1")
        unconfigured = await get_entity_suggestions(include_configured=False)

    assert [suggestion["id"] for suggestion in by_platform["suggestions"]] == [
        "stub_cover"
    ]
    # hints are reported no matter how narrow the filter is
    assert by_platform["providers"] == {"stub": {"state": "ok"}}

    assert [suggestion["id"] for suggestion in by_group["suggestions"]] == [
        "stub_light",
        "stub_configured",
    ]
    # suggestions whose group addresses are already used are dropped
    assert [suggestion["id"] for suggestion in unconfigured["suggestions"]] == [
        "stub_light",
        "stub_cover",
    ]


class _OverlappingProvider(SuggestionProvider):
    """Provider suggesting channels of `_StubProvider` once more."""

    provider_id = "other"

    @override
    async def async_get_suggestions(
        self, hass: HomeAssistant, knx: Any
    ) -> ProviderResult:
        """Return suggestions overlapping those of `_StubProvider`."""
        # a channel suggested three times, twice by the same provider
        same_switch = _suggestion("same_switch", Platform.SWITCH, "1/2/3")
        copied_switch = _suggestion("copied_switch", Platform.SWITCH, "1/2/3")
        # another write address isn't the same channel, even if the state is shared
        other_switch = _suggestion("other_switch", Platform.SWITCH, "1/2/9")
        for switch in (same_switch, other_switch):
            switch["suggestions"]["switch"]["knx"]["ga_switch"]["state"] = "1/2/8"
        sensors = []
        for suggestion_id in ("sensor", "same_sensor"):
            sensor = _suggestion(suggestion_id, Platform.BINARY_SENSOR, "1/3/1")
            sensor["suggestions"]["binary_sensor"]["knx"] = {
                "ga_sensor": {"state": "1/3/1", "passive": []}
            }
            sensors.append(sensor)
        # rooms with their own setpoint share an operation mode, a central
        # heating/cooling switchover and - offered as sensor - a temperature
        climates = []
        for suggestion_id, setpoint in (
            ("climate", "1/5/1"),
            ("other_climate", "1/5/2"),
        ):
            climate = _suggestion(suggestion_id, Platform.CLIMATE, setpoint)
            climate["suggestions"]["climate"]["knx"] = {
                "ga_temperature_current": {"state": "1/5/9"},
                "target_temperature": {
                    "ga_temperature_target": {"write": setpoint, "state": setpoint}
                },
                "ga_operation_mode": {"write": "1/5/8"},
                "ga_heat_cool": {"write": "1/5/7"},
            }
            climate["suggestions"]["climate"]["matched_group_addresses"] = [
                SuggestedGroupAddress(address=address, name=f"GA {address}")
                for address in (setpoint, "1/5/8", "1/5/9")
            ]
            climate["platform_options"].append(Platform.SENSOR.value)
            climate["suggestions"]["sensor"] = PlatformSuggestion(
                knx={"ga_sensor": {"state": "1/5/9"}},
                matched_group_addresses=[],
                unmatched=[],
            )
            climates.append(climate)
        # a cover moved by up/down and position and one only by position
        cover = _suggestion("same_cover", Platform.COVER, "1/6/1")
        cover["suggestions"]["cover"]["knx"] = {
            "ga_up_down": {"write": "1/6/1"},
            "ga_position_set": {"write": "1/6/2"},
            "ga_angle": {"write": "1/6/9"},
        }
        position_cover = _suggestion("position_cover", Platform.COVER, "1/6/2")
        position_cover["suggestions"]["cover"]["knx"] = {
            "ga_position_set": {"write": "1/6/2"}
        }
        # a slat angle is no channel of its own
        other_cover = _suggestion("other_cover", Platform.COVER, "1/6/3")
        other_cover["suggestions"]["cover"]["knx"] = {
            "ga_up_down": {"write": "1/6/3"},
            "ga_angle": {"write": "1/6/9"},
        }
        # covers of a room share a central position
        central_covers = []
        for suggestion_id, up_down in (
            ("central_cover", "1/6/4"),
            ("other_central_cover", "1/6/5"),
        ):
            central_cover = _suggestion(suggestion_id, Platform.COVER, up_down)
            central_cover["suggestions"]["cover"]["knx"] = {
                "ga_up_down": {"write": up_down},
                "ga_position_set": {"write": "1/6/7"},
            }
            central_covers.append(central_cover)
        # lights of a room share a color temperature and a central brightness
        lights = []
        for suggestion_id, switch_address in (
            ("light", "1/7/1"),
            ("other_light", "1/7/2"),
        ):
            light = _suggestion(suggestion_id, Platform.LIGHT, switch_address)
            light["suggestions"]["light"]["knx"]["ga_color_temp"] = {"write": "1/7/9"}
            light["suggestions"]["light"]["knx"]["ga_brightness"] = {"write": "1/7/8"}
            lights.append(light)
        return ProviderResult(
            suggestions=[
                *lights,
                same_switch,
                copied_switch,
                other_switch,
                *sensors,
                *climates,
                cover,
                position_cover,
                other_cover,
                *central_covers,
            ],
            hints={},
        )


async def test_ws_get_entity_suggestions_overlapping(
    knx: KNXTestKit,
    get_entity_suggestions: KnxSuggestionGetter,
) -> None:
    """Test suggestions controlling the same channel are related."""
    await knx.setup_integration()
    with patch(
        "homeassistant.components.knx.storage.entity_suggestions.SUGGESTION_PROVIDERS",
        [_StubProvider(), _OverlappingProvider()],
    ):
        result = await get_entity_suggestions()
        by_platform = await get_entity_suggestions(platform=Platform.SWITCH)
        by_sensor = await get_entity_suggestions(platform=Platform.SENSOR)

    assert {
        s["id"]: s["overlapping_suggestion_ids"] for s in result["suggestions"]
    } == {
        "stub_light": ["other_same_switch", "other_copied_switch"],
        "stub_cover": [],
        "stub_configured": [],
        "other_light": [],
        "other_other_light": [],
        "other_same_switch": ["stub_light", "other_copied_switch"],
        "other_copied_switch": ["stub_light", "other_same_switch"],
        "other_other_switch": [],
        # sensors without a write address are related by their state address
        "other_sensor": ["other_same_sensor"],
        "other_same_sensor": ["other_sensor"],
        "other_climate": [],
        "other_other_climate": [],
        "other_same_cover": ["other_position_cover"],
        "other_position_cover": ["other_same_cover"],
        "other_other_cover": [],
        "other_central_cover": [],
        "other_other_central_cover": [],
    }
    # overlaps are related within the result, so every id can be resolved
    assert {
        s["id"]: s["overlapping_suggestion_ids"] for s in by_platform["suggestions"]
    } == {
        "other_same_switch": ["other_copied_switch"],
        "other_copied_switch": ["other_same_switch"],
        "other_other_switch": [],
    }
    # filtered by a platform, only its config relates them: both climates offer
    # their shared room temperature as the same sensor
    assert {
        s["id"]: s["overlapping_suggestion_ids"] for s in by_sensor["suggestions"]
    } == {
        "other_climate": ["other_other_climate"],
        "other_other_climate": ["other_climate"],
    }
