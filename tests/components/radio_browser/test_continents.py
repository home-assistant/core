"""Tests for the Radio Browser continent mapping generator."""

import pytest

from script.radio_browser_continents import _build_mapping


def test_duplicate_territory_assignment() -> None:
    """Test that duplicate territory assignments raise an error."""
    containment = {
        "002": {"_contains": ["PL"]},
        "142": {"_contains": ["PL"]},
        "150": {"_contains": []},
        "003": {"_contains": []},
        "009": {"_contains": []},
        "005": {"_contains": []},
    }

    with pytest.raises(ValueError, match="Duplicate territory assignment: PL"):
        _build_mapping(containment)


def test_build_mapping() -> None:
    """Test building the continent mapping and applying overrides."""
    containment = {
        "002": {"_contains": ["NG"]},
        "142": {"_contains": ["CY", "TR", "JP"]},
        "150": {"_contains": ["DE"]},
        "003": {"_contains": ["021"]},
        "021": {"_contains": ["US"]},
        "009": {"_contains": ["053", "QO"]},
        "053": {"_contains": ["AU"]},
        "QO": {"_contains": ["AQ"]},
        "005": {"_contains": ["BR"]},
    }

    assert _build_mapping(containment) == {
        "NG": "africa",
        "CY": "europe",
        "TR": "europe",
        "JP": "asia",
        "DE": "europe",
        "US": "north_america",
        "AU": "oceania",
        "BR": "south_america",
    }
