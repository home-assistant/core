"""Test the areas of KNX entity suggestions from the building structure."""

from typing import Any

from homeassistant.components.knx.storage.entity_suggestions.areas import (
    async_project_areas,
    async_suggested_areas,
    device_space_ids,
    space_names,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, floor_registry as fr


def _space(
    identifier: str,
    space_type: str,
    name: str,
    spaces: dict[str, Any] | None = None,
    devices: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": space_type,
        "identifier": identifier,
        "name": name,
        "usage_id": None,
        "usage_text": "",
        "number": "",
        "description": "",
        "project_uid": None,
        "devices": devices or [],
        "spaces": spaces or {},
        "functions": [],
    }


LOCATIONS: dict[str, Any] = {
    "B-1": _space(
        "B-1",
        "Building",
        "House",
        {
            "F-1": _space(
                "F-1",
                "Floor",
                "Ground floor",
                {
                    "R-1": _space(
                        "R-1",
                        "Room",
                        "Kitchen",
                        {
                            "S-1": _space("S-1", "Segment", "Island"),
                            "D-1": _space(
                                "D-1",
                                "DistributionBoard",
                                "Board",
                                {"S-2": _space("S-2", "Segment", "Field 1")},
                                devices=["1.1.2"],
                            ),
                        },
                        devices=["1.1.1"],
                    ),
                    "C-1": _space("C-1", "Corridor", "Hall"),
                    "T-1": _space("T-1", "Stairway", "Stairs"),
                    "D-2": _space("D-2", "DistributionBoard", "Main board"),
                    "S-3": _space("S-3", "Segment", "Niche"),
                    "R-5": _space("R-5", "Room", "Bath1"),
                    # a board named like its room doesn't make the room ambiguous
                    "R-7": _space(
                        "R-7",
                        "Room",
                        "Technical room",
                        {"D-3": _space("D-3", "DistributionBoard", "Technical room")},
                    ),
                },
            ),
            "F-2": _space(
                "F-2",
                "Floor",
                "First floor",
                {
                    "R-2": _space("R-2", "Room", "Kitchen"),
                    # the same name as "Bath1" for the area registry
                    "R-6": _space("R-6", "Room", "bath 1"),
                },
            ),
            "P-1": _space(
                "P-1",
                "BuildingPart",
                "Wing",
                {"R-3": _space("R-3", "Room", "Workshop")},
            ),
        },
    ),
    "B-2": _space(
        "B-2",
        "Building",
        "Annex",
        {
            "F-3": _space(
                "F-3",
                "Floor",
                "Ground floor",
                {"R-4": _space("R-4", "Room", "Bath", devices=["1.1.1"])},
            ),
            # floors and areas are told apart in their own registries
            "F-4": _space(
                "F-4",
                "Floor",
                "Attic",
                {
                    "R-8": _space("R-8", "Room", "Attic"),
                    # prefixes can't tell rooms of one floor apart
                    "R-9": _space("R-9", "Room", "Store"),
                    "R-10": _space("R-10", "Room", "store"),
                },
            ),
            # nor floors of one building
            "F-5": _space(
                "F-5", "Floor", "Cellar", {"R-11": _space("R-11", "Room", "Boiler")}
            ),
            "F-6": _space(
                "F-6", "Floor", "Cellar", {"R-12": _space("R-12", "Room", "Laundry")}
            ),
        },
    ),
    "G-1": _space(
        "G-1",
        "Ground",
        "Plot",
        {"A-1": _space("A-1", "Area", "Garden")},
    ),
}


def test_space_names() -> None:
    """Test repeated space names are told apart by the spaces containing them."""
    locations = {
        "P-1": _space(
            "P-1",
            "Building",
            "House",
            {
                "P-2": _space(
                    "P-2",
                    "Floor",
                    "Ground floor",
                    {
                        "P-3": _space("P-3", "Room", "Kitchen"),
                        "P-4": _space("P-4", "Room", "Hall"),
                    },
                ),
                "P-5": _space(
                    "P-5",
                    "Floor",
                    "First floor",
                    {
                        "P-6": _space("P-6", "Room", "Kitchen"),
                        "P-7": _space("P-7", "Room", "Bath"),
                    },
                ),
            },
        ),
        "P-8": _space(
            "P-8",
            "Building",
            "Annex",
            {
                "P-9": _space(
                    "P-9",
                    "Floor",
                    "Ground floor",
                    {"P-10": _space("P-10", "Room", "Kitchen")},
                ),
                "P-11": _space("P-11", "Room", "Hall"),
            },
        ),
    }
    assert space_names(locations) == {
        "P-1": "House",
        "P-2": "House / Ground floor",
        "P-3": "House / Ground floor / Kitchen",
        "P-4": "Ground floor / Hall",
        "P-5": "First floor",
        "P-6": "First floor / Kitchen",
        "P-7": "Bath",
        "P-8": "Annex",
        "P-9": "Annex / Ground floor",
        "P-10": "Annex / Ground floor / Kitchen",
        "P-11": "Annex / Hall",
    }


def test_space_names_numbered() -> None:
    """Test numbered names.

    A number doesn't take the name of another space, and names told apart by
    the number only don't get the prefixes.
    """
    locations = {
        "F-1": _space(
            "F-1",
            "Floor",
            "Attic",
            {
                "R-1": _space("R-1", "Room", "Store"),
                "R-2": _space("R-2", "Room", "Store"),
                "R-3": _space("R-3", "Room", "Store (2)"),
                "R-4": _space("R-4", "Room", "Store (2)"),
            },
        )
    }
    assert space_names(locations) == {
        "F-1": "Attic",
        "R-1": "Store",
        "R-2": "Store (3)",
        "R-3": "Store (2)",
        "R-4": "Store (2) (2)",
    }

    # prefixes still tell them apart from a room of that name on another floor
    locations["F-2"] = _space(
        "F-2", "Floor", "Cellar", {"R-5": _space("R-5", "Room", "Store")}
    )
    assert space_names(locations) == {
        "F-1": "Attic",
        "R-1": "Attic / Store",
        "R-2": "Attic / Store (2)",
        "R-3": "Store (2)",
        "R-4": "Store (2) (2)",
        "F-2": "Cellar",
        "R-5": "Cellar / Store",
    }


async def test_suggested_areas(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test the area of each space within a room, corridor, stairway or area.

    Spaces missing in the result - buildings, floors, distribution boards and
    everything outside of a room - have no area.
    """
    garden = area_registry.async_create("garden")
    # found by the name telling it apart first, then by the floor's own name
    house_ground_floor = floor_registry.async_create("House / Ground floor")
    ground_floor = floor_registry.async_create("ground floor")

    assert async_suggested_areas(hass, LOCATIONS) == {
        "R-1": {
            "name": "Ground floor / Kitchen",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": house_ground_floor.floor_id,
        },
        # a segment belongs to the room it is in
        "S-1": {
            "name": "Ground floor / Kitchen",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": house_ground_floor.floor_id,
        },
        "C-1": {
            "name": "Hall",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": house_ground_floor.floor_id,
        },
        "T-1": {
            "name": "Stairs",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": house_ground_floor.floor_id,
        },
        "R-2": {
            "name": "First floor / Kitchen",
            "floor": "First floor",
            "area_id": None,
            "floor_id": None,
        },
        "R-3": {"name": "Workshop", "floor": None, "area_id": None, "floor_id": None},
        "R-4": {
            "name": "Bath",
            "floor": "Annex / Ground floor",
            "area_id": None,
            "floor_id": ground_floor.floor_id,
        },
        "R-5": {
            "name": "Ground floor / Bath1",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": house_ground_floor.floor_id,
        },
        "R-6": {
            "name": "First floor / bath 1",
            "floor": "First floor",
            "area_id": None,
            "floor_id": None,
        },
        "R-7": {
            "name": "Technical room",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": house_ground_floor.floor_id,
        },
        "R-8": {"name": "Attic", "floor": "Attic", "area_id": None, "floor_id": None},
        "R-9": {"name": "Store", "floor": "Attic", "area_id": None, "floor_id": None},
        "R-10": {
            "name": "store (2)",
            "floor": "Attic",
            "area_id": None,
            "floor_id": None,
        },
        "R-11": {
            "name": "Boiler",
            "floor": "Cellar",
            "area_id": None,
            "floor_id": None,
        },
        "R-12": {
            "name": "Laundry",
            "floor": "Cellar (2)",
            "area_id": None,
            "floor_id": None,
        },
        # an existing area is found by its normalized name
        "A-1": {
            "name": "Garden",
            "floor": None,
            "area_id": garden.id,
            "floor_id": None,
        },
    }


async def test_project_areas(hass: HomeAssistant) -> None:
    """Test one entry per area space in project order, without spaces within them."""
    areas = async_project_areas(hass, LOCATIONS)
    suggested_areas = async_suggested_areas(hass, LOCATIONS)

    assert [area["space_id"] for area in areas] == [
        "R-1",
        "C-1",
        "T-1",
        "R-5",
        "R-7",
        "R-2",
        "R-6",
        "R-3",
        "R-4",
        "R-8",
        "R-9",
        "R-10",
        "R-11",
        "R-12",
        "A-1",
    ]
    assert all(
        area == {"space_id": area["space_id"], **suggested_areas[area["space_id"]]}
        for area in areas
    )


def test_device_space_ids() -> None:
    """Test the space listing a device, the first one if several list it."""
    assert device_space_ids(LOCATIONS) == {"1.1.1": "R-1", "1.1.2": "D-1"}
