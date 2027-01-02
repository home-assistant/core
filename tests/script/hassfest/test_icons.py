"""Tests for hassfest icons."""

import json
from pathlib import Path
from typing import Any

from hassfest.model import Config, Integration
import pytest

from script.hassfest import icons

INTEGRATION_CATEGORY_STRINGS = {
    "integration_category": {
        "energy": {
            "name": "Energy",
            "description": "Solar panels, home batteries and energy meters.",
            "subcategory": {
                "meters_monitoring": {"name": "Meters & monitoring"},
            },
        },
        "pets": {
            "name": "Pets",
            "description": "Feeders, litter boxes and pet doors.",
        },
    },
}

INTEGRATION_CATEGORY_ICONS = {
    "integration_category": {
        "energy": {
            "default": "mdi:lightning-bolt",
            "subcategory": {
                "meters_monitoring": {"default": "mdi:meter-electric"},
            },
        },
        "pets": {"default": "mdi:paw"},
    },
}


def _write_integration(
    config: Config,
    path: Path,
    icon_data: dict[str, Any],
    strings: str = json.dumps(INTEGRATION_CATEGORY_STRINGS),
) -> Integration:
    """Write an integration with strings and icons, and return it."""
    path.mkdir()
    (path / "strings.json").write_text(strings)
    (path / "icons.json").write_text(json.dumps(icon_data))
    return Integration(
        path,
        _config=config,
        _manifest={
            "domain": path.name,
            "name": path.name,
            "documentation": "https://example.com",
            "codeowners": ["@awesome"],
            "integration_type": "system",
        },
    )


def test_integration_category_icons(config: Config, tmp_path: Path) -> None:
    """Test valid integration category icons pass."""
    integration = _write_integration(
        config, tmp_path / "homeassistant", INTEGRATION_CATEGORY_ICONS
    )

    icons.validate_icon_file(config, integration)

    assert integration.errors == []


def test_integration_category_icons_only_for_homeassistant(
    config: Config, tmp_path: Path
) -> None:
    """Test other integrations can't define integration category icons."""
    integration = _write_integration(
        config, tmp_path / "test_integration", INTEGRATION_CATEGORY_ICONS
    )

    icons.validate_icon_file(config, integration)

    assert len(integration.errors) == 1
    assert "integration_category" in integration.errors[0].error


@pytest.mark.parametrize(
    ("icon_data", "expected_errors"),
    [
        (
            {
                "integration_category": {
                    "energy": {"default": "mdi:lightning-bolt"},
                    "pets": {"default": "mdi:paw"},
                }
            },
            ["Integration category `energy.meters_monitoring` has no icon"],
        ),
        (
            {
                "integration_category": {
                    **INTEGRATION_CATEGORY_ICONS["integration_category"],
                    "finance": {"default": "mdi:finance"},
                }
            },
            ["Icon for unknown integration category `finance`"],
        ),
        (
            {
                "integration_category": {
                    "energy": {
                        "default": "mdi:lightning-bolt",
                        "subcategory": {
                            "meters_monitoring": {"default": "mdi:meter-electric"},
                            "ev_charging": {"default": "mdi:ev-station"},
                        },
                    },
                }
            },
            [
                "Integration category `pets` has no icon",
                "Icon for unknown integration category `energy.ev_charging`",
            ],
        ),
    ],
)
def test_integration_category_icons_mismatch(
    config: Config,
    tmp_path: Path,
    icon_data: dict[str, Any],
    expected_errors: list[str],
) -> None:
    """Test categories and icons have to match."""
    integration = _write_integration(config, tmp_path / "homeassistant", icon_data)

    icons.validate_icon_file(config, integration)

    assert [error.error for error in integration.errors] == expected_errors


@pytest.mark.parametrize(
    "integration_category",
    [
        {"energy": {}},
        {"energy": {"default": "lightning-bolt"}},
        {
            "energy": {
                "default": "mdi:lightning-bolt",
                "subcategory": {"meters_monitoring": {}},
            }
        },
    ],
)
def test_integration_category_icons_invalid(
    config: Config, tmp_path: Path, integration_category: dict[str, Any]
) -> None:
    """Test invalid integration category icons are rejected."""
    integration = _write_integration(
        config,
        tmp_path / "homeassistant",
        {"integration_category": integration_category},
    )

    icons.validate_icon_file(config, integration)

    assert len(integration.errors) == 1
    assert integration.errors[0].error.startswith("Invalid icons.json")


@pytest.mark.parametrize(
    "strings",
    [
        pytest.param("{", id="invalid_json"),
        pytest.param("[]", id="not_an_object"),
        pytest.param('{"integration_category": []}', id="categories_not_an_object"),
        pytest.param('{"integration_category": {"energy": null}}', id="category_null"),
        pytest.param(
            '{"integration_category": {"energy": {"subcategory": null}}}',
            id="subcategory_null",
        ),
    ],
)
def test_integration_category_icons_invalid_strings(
    config: Config, tmp_path: Path, strings: str
) -> None:
    """Test invalid strings skip the comparison, other plugins report them."""
    integration = _write_integration(
        config, tmp_path / "homeassistant", INTEGRATION_CATEGORY_ICONS, strings
    )

    icons.validate_icon_file(config, integration)

    assert integration.errors == []


INTEGRATION_CONNECTIVITY_STRINGS = {
    "integration_connectivity": {
        "cloud": {
            "name": "Cloud",
            "description": "Services on the internet, like a manufacturer's cloud.",
        },
        "zigbee": {
            "name": "Zigbee",
            "description": "Zigbee devices, through a Zigbee radio or a bridge.",
        },
    },
}

INTEGRATION_CONNECTIVITY_ICONS = {
    "integration_connectivity": {
        "cloud": {"default": "mdi:cloud"},
        "zigbee": {"default": "mdi:zigbee"},
    },
}


def test_integration_connectivity_icons(config: Config, tmp_path: Path) -> None:
    """Test valid connectivity icons pass."""
    integration = _write_integration(
        config,
        tmp_path / "homeassistant",
        INTEGRATION_CONNECTIVITY_ICONS,
        json.dumps(INTEGRATION_CONNECTIVITY_STRINGS),
    )

    icons.validate_icon_file(config, integration)

    assert integration.errors == []


def test_integration_connectivity_icons_only_for_homeassistant(
    config: Config, tmp_path: Path
) -> None:
    """Test other integrations can't define connectivity icons."""
    integration = _write_integration(
        config,
        tmp_path / "test_integration",
        INTEGRATION_CONNECTIVITY_ICONS,
        json.dumps(INTEGRATION_CONNECTIVITY_STRINGS),
    )

    icons.validate_icon_file(config, integration)

    assert len(integration.errors) == 1
    assert "integration_connectivity" in integration.errors[0].error


@pytest.mark.parametrize(
    ("icon_data", "expected_errors"),
    [
        (
            {"integration_connectivity": {"cloud": {"default": "mdi:cloud"}}},
            ["Connectivity `zigbee` has no icon"],
        ),
        (
            {
                "integration_connectivity": {
                    **INTEGRATION_CONNECTIVITY_ICONS["integration_connectivity"],
                    "x10": {"default": "mdi:power-plug"},
                }
            },
            ["Icon for unknown connectivity `x10`"],
        ),
    ],
)
def test_integration_connectivity_icons_mismatch(
    config: Config,
    tmp_path: Path,
    icon_data: dict[str, Any],
    expected_errors: list[str],
) -> None:
    """Test connectivity values and icons have to match."""
    integration = _write_integration(
        config,
        tmp_path / "homeassistant",
        icon_data,
        json.dumps(INTEGRATION_CONNECTIVITY_STRINGS),
    )

    icons.validate_icon_file(config, integration)

    assert [error.error for error in integration.errors] == expected_errors


@pytest.mark.parametrize(
    "integration_connectivity",
    [
        {"zigbee": {}},
        {"zigbee": {"default": "zigbee"}},
        {"Zigbee": {"default": "mdi:zigbee"}},
    ],
)
def test_integration_connectivity_icons_invalid(
    config: Config, tmp_path: Path, integration_connectivity: dict[str, Any]
) -> None:
    """Test invalid connectivity icons are rejected."""
    integration = _write_integration(
        config,
        tmp_path / "homeassistant",
        {"integration_connectivity": integration_connectivity},
        json.dumps(INTEGRATION_CONNECTIVITY_STRINGS),
    )

    icons.validate_icon_file(config, integration)

    assert len(integration.errors) == 1
    assert integration.errors[0].error.startswith("Invalid icons.json")


@pytest.mark.parametrize(
    "strings",
    [
        pytest.param("{", id="invalid_json"),
        pytest.param("[]", id="not_an_object"),
    ],
)
def test_integration_connectivity_icons_invalid_strings(
    config: Config, tmp_path: Path, strings: str
) -> None:
    """Test invalid strings skip the comparison, other plugins report them."""
    integration = _write_integration(
        config, tmp_path / "homeassistant", INTEGRATION_CONNECTIVITY_ICONS, strings
    )

    icons.validate_icon_file(config, integration)

    assert integration.errors == []


ENTITY_STRINGS = {
    "entity_component": {
        "_": {"name": "Test", "state": {"on": "On", "off": "Off"}},
        "battery": {"name": "Battery", "state": {"low": "Low"}},
    },
    "entity": {
        "select": {
            "mode": {
                "name": "Mode",
                "state": {"eco": "Eco"},
                "state_attributes": {"level": {"state": {"high": "High"}}},
            }
        },
    },
}

SWITCH_COMPONENT_STRINGS = {"entity_component": {"_": {"state": {"on": "On"}}}}
SENSOR_COMPONENT_STRINGS = {
    "entity_component": {
        "_": {
            "state": {"on": "On"},
            "state_attributes": {"state_class": {"state": {"total": "Total"}}},
        }
    }
}


@pytest.mark.parametrize(
    ("icon_data", "errors"),
    [
        pytest.param(
            {
                "entity_component": {
                    "_": {
                        "default": "mdi:test",
                        "state": {"off": "mdi:off", "unavailable": "mdi:help"},
                    },
                    "battery": {"default": "mdi:battery", "state": {"low": "mdi:low"}},
                },
                "entity": {
                    "select": {
                        "mode": {
                            "state": {"eco": "mdi:leaf", "unknown": "mdi:help"},
                            "state_attributes": {
                                "level": {"state": {"high": "mdi:high"}}
                            },
                        },
                        "no_strings": {"state": {"any": "mdi:any"}},
                    },
                    "switch": {"power": {"state": {"on": "mdi:power"}}},
                    "sensor": {
                        "count": {
                            "state": {"0": "mdi:numeric-0"},
                            "state_attributes": {
                                "state_class": {"state": {"total": "mdi:sigma"}}
                            },
                        }
                    },
                },
            },
            [],
            id="valid",
        ),
        pytest.param(
            {
                "entity_component": {
                    "_": {"default": "mdi:test", "state": {"idle": "mdi:sleep"}},
                    "sulfur": {"default": "mdi:molecule"},
                    "battery": {"default": "mdi:battery", "state": {"on": "mdi:on"}},
                }
            },
            [
                "Icon for unknown state `idle` of `entity_component._`",
                "Icon for unknown entity component `sulfur`",
            ],
            id="entity_component",
        ),
        pytest.param(
            {
                "entity_component": {"_": {"default": "mdi:test"}},
                "entity": {
                    "select": {
                        "mode": {
                            "state": {"ecomode": "mdi:leaf"},
                            "state_attributes": {
                                "level": {"state": {"highest": "mdi:high"}},
                                "speed": {"state": {"fast": "mdi:fast"}},
                            },
                        }
                    },
                    "switch": {"power": {"state": {"true": "mdi:power"}}},
                    "sensor": {
                        "count": {
                            "state_attributes": {
                                "state_class": {"state": {"totl": "mdi:sigma"}}
                            }
                        }
                    },
                },
            },
            [
                "Icon for unknown state `ecomode` of `entity.select.mode`",
                "Icon for unknown state `highest` of attribute `level`"
                " of `entity.select.mode`",
                "Icon for unknown state attribute `speed` of `entity.select.mode`",
                "Icon for unknown state `true` of `entity.switch.power`",
                "Icon for unknown state `totl` of attribute `state_class`"
                " of `entity.sensor.count`",
            ],
            id="entity",
        ),
    ],
)
@pytest.mark.usefixtures("mock_core_integration")
def test_entity_icons_match_strings(
    config: Config,
    tmp_path: Path,
    icon_data: dict[str, Any],
    errors: list[str],
) -> None:
    """Test entity and entity component icons are checked against the strings."""
    for platform, strings in (
        ("switch", SWITCH_COMPONENT_STRINGS),
        ("sensor", SENSOR_COMPONENT_STRINGS),
    ):
        (tmp_path / platform).mkdir()
        (tmp_path / platform / "strings.json").write_text(json.dumps(strings))
    integration = _write_integration(
        config, tmp_path / "test_integration", icon_data, json.dumps(ENTITY_STRINGS)
    )

    icons.validate_icon_file(config, integration)

    assert [error.error for error in integration.errors] == errors


SELECT_COMPONENT_STRINGS = {
    "entity_component": {
        "_": {"state_attributes": {"level": {"state": {"high": "High"}}}}
    }
}


@pytest.mark.parametrize(
    ("strings", "select_strings"),
    [
        pytest.param([], SELECT_COMPONENT_STRINGS, id="strings"),
        pytest.param(
            {"entity_component": None}, SELECT_COMPONENT_STRINGS, id="entity_component"
        ),
        pytest.param(
            {"entity_component": {"_": None}},
            SELECT_COMPONENT_STRINGS,
            id="device_class",
        ),
        pytest.param(
            {"entity_component": {"_": {"state": None}}},
            SELECT_COMPONENT_STRINGS,
            id="state",
        ),
        pytest.param({"entity": None}, SELECT_COMPONENT_STRINGS, id="entity"),
        pytest.param(
            {"entity": {"select": []}}, SELECT_COMPONENT_STRINGS, id="platform"
        ),
        pytest.param(
            {"entity": {"select": {"mode": None}}},
            SELECT_COMPONENT_STRINGS,
            id="translation_key",
        ),
        pytest.param(
            {"entity": {"select": {"mode": {"state_attributes": {"level": None}}}}},
            {"entity_component": None},
            id="state_attribute_and_platform_strings",
        ),
    ],
)
@pytest.mark.usefixtures("mock_core_integration")
def test_entity_icons_malformed_strings(
    config: Config, tmp_path: Path, strings: Any, select_strings: dict[str, Any]
) -> None:
    """Test malformed strings, reported by other plugins, don't abort the check."""
    (tmp_path / "select").mkdir()
    (tmp_path / "select" / "strings.json").write_text(json.dumps(select_strings))
    integration = _write_integration(
        config,
        tmp_path / "test_integration",
        {
            "entity_component": {
                "_": {"default": "mdi:test", "state": {"on": "mdi:power"}}
            },
            "entity": {
                "select": {
                    "mode": {
                        "state": {"eco": "mdi:leaf"},
                        "state_attributes": {"level": {"state": {"high": "mdi:high"}}},
                    }
                }
            },
        },
        json.dumps(strings),
    )

    icons.validate_icon_file(config, integration)

    assert integration.errors == []
