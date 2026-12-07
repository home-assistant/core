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
            ),
            id="duplicates_count_once",
        ),
    ],
)
def test_plan_consolidation(
    bridges: dict[str, list[str]], capacity: int, expected: Consolidation
) -> None:
    """Test the bridges are packed with as few moves as possible."""
    assert plan_consolidation(bridges, list(bridges), lambda _: capacity) == expected
