"""Test packing the shared entities onto as few bridges as they need."""

import pytest

from homeassistant.components.homekit.consolidation import (
    Consolidation,
    plan_consolidation,
)


@pytest.mark.parametrize(
    ("bridges", "capacity", "expected"),
    [
        pytest.param(
            {"main": ["light.a"], "other": ["light.b"]},
            10,
            Consolidation(
                entities={"main": ["light.a", "light.b"]},
                removed_bridges=["other"],
                moves={"light.b": ("other", "main")},
            ),
            id="everything_fits_on_main",
        ),
        pytest.param(
            {"main": ["light.a"], "small": ["light.b"], "big": ["light.c", "light.d"]},
            2,
            Consolidation(
                entities={
                    "main": ["light.a", "light.b"],
                    "big": ["light.c", "light.d"],
                },
                removed_bridges=["small"],
                moves={"light.b": ("small", "main")},
            ),
            id="fullest_bridges_stay",
        ),
        pytest.param(
            {"main": ["light.a"], "other": ["light.a", "light.b"]},
            1,
            Consolidation(
                entities={"main": ["light.a"], "other": ["light.b"]},
                removed_bridges=[],
                dropped={"light.a"},
            ),
            id="duplicates_count_once",
        ),
        pytest.param(
            {
                "main": ["light.a", "light.b", "light.c"],
                "other": ["light.d"],
                "small": ["light.e"],
            },
            2,
            Consolidation(
                entities={
                    "main": ["light.a", "light.b", "light.c"],
                    "other": ["light.d", "light.e"],
                },
                removed_bridges=["small"],
                moves={"light.e": ("small", "other")},
            ),
            id="bridge_over_its_limit_has_no_room",
        ),
        pytest.param(
            {
                "main": ["light.a", "light.b", "light.c"],
                "copy": ["light.a", "light.b", "light.c"],
                "other": ["light.d", "light.e"],
            },
            3,
            Consolidation(
                entities={
                    "main": ["light.a", "light.b", "light.c"],
                    "other": ["light.d", "light.e"],
                },
                removed_bridges=["copy"],
                dropped={"light.a", "light.b", "light.c"},
            ),
            id="copies_do_not_count",
        ),
    ],
)
def test_plan_consolidation(
    bridges: dict[str, list[str]], capacity: int, expected: Consolidation
) -> None:
    """Test the bridges are packed with as few moves as possible."""
    assert (
        plan_consolidation(bridges, list(bridges), lambda _: capacity, {}) == expected
    )


@pytest.mark.parametrize(
    ("bridges", "capacity", "expected"),
    [
        pytest.param(
            {"main": ["light.a"], "other": ["light.b"]},
            {"main": 4, "other": 2},
            Consolidation(
                entities={"main": ["light.a", "light.b"]},
                removed_bridges=["other"],
                moves={"light.b": ("other", "main")},
                device_moves={"button_1": "main", "button_2": "main"},
            ),
            id="devices_fit",
        ),
        # One button to each bridge, rather than keep a bridge for them
        pytest.param(
            {"main": ["light.a", "light.b"], "big": ["light.c", "light.d"]},
            {"main": 3, "big": 3, "other": 2},
            Consolidation(
                entities={
                    "main": ["light.a", "light.b"],
                    "big": ["light.c", "light.d"],
                },
                removed_bridges=["other"],
                device_moves={"button_1": "main", "button_2": "big"},
            ),
            id="devices_spread",
        ),
        pytest.param(
            {"main": ["light.a", "light.b"], "other": ["light.c"]},
            {"main": 3, "other": 1},
            Consolidation(
                entities={"main": ["light.a", "light.b"], "other": ["light.c"]},
                removed_bridges=[],
            ),
            id="both_bridges_needed",
        ),
    ],
)
def test_plan_consolidation_moves_devices(
    bridges: dict[str, list[str]],
    capacity: dict[str, int],
    expected: Consolidation,
) -> None:
    """Test buttons and doorbells of a removed bridge take room where they go."""
    bridges = {**bridges, "other": bridges.get("other", [])}
    assert (
        plan_consolidation(
            bridges,
            list(bridges),
            capacity.__getitem__,
            {"other": ["button_1", "button_2"]},
        )
        == expected
    )
