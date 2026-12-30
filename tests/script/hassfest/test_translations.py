"""Tests for hassfest translations."""

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from hassfest.model import Config
import probatio
import pytest

from script.hassfest import translations

from . import get_integration


@pytest.mark.parametrize(
    ("reference", "expected_errors"),
    [
        ("common::test", []),
        (
            "common::missing",
            [
                "strings.json::config::error::cannot_connect contains invalid reference"
                "common::missing: Could not find missing"
            ],
        ),
    ],
)
def test_validate_uses_core_path(
    config: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reference: str,
    expected_errors: list[str],
) -> None:
    """Resolve translation references from the configured Core path, not the cwd."""
    core_path = tmp_path / "core"
    integration_path = core_path / "homeassistant/components/test_integration"
    integration_path.mkdir(parents=True)
    (core_path / "homeassistant/strings.json").write_text(
        json.dumps({"common": {"test": "Test"}})
    )
    (integration_path / "strings.json").write_text(
        json.dumps(
            {
                "config": {
                    "step": {"user": {"title": "Test"}},
                    "error": {"cannot_connect": f"[%key:{reference}%]"},
                }
            }
        )
    )
    config = replace(config, root=core_path)
    integration = replace(
        get_integration("test_integration", config), path=integration_path
    )
    monkeypatch.chdir(tmp_path)

    translations.validate({integration.domain: integration}, config)

    assert [error.error for error in integration.errors] == expected_errors


def test_string_with_no_placeholders_in_single_quotes() -> None:
    """Test string with no placeholders in single quotes."""
    schema = probatio.Schema(translations.string_no_single_quoted_placeholders)

    with pytest.raises(probatio.Invalid):
        schema("This has '{placeholder}' in single quotes")

    for value in (
        'This has "{placeholder}" in double quotes',
        "Simple {placeholder}",
        "No placeholder",
    ):
        schema(value)


SAMPLE_STRINGS = {
    "title": "Test Integration",
    "config": {
        "flow_title": "Configure {name}",
        "step": {
            "user": {
                "title": "Set up Test Integration",
                "description": "Enter your credentials for {name}",
                "data": {
                    "host": "Host",
                    "username": "Username",
                    "password": "Password",
                },
                "data_description": {
                    "host": "The hostname or IP address of your device",
                    "password": "The password for authentication",
                },
                "menu_options": {
                    "option_one": "First option",
                    "option_two": "Second option",
                },
                "menu_option_descriptions": {
                    "option_one": "Description of first option",
                    "option_two": "Description of second option",
                },
                "submit": "Connect",
                "sections": {
                    "advanced": {
                        "name": "Advanced settings",
                        "description": "Configure advanced options",
                        "data": {
                            "timeout": "Timeout",
                        },
                        "data_description": {
                            "timeout": "Connection timeout in seconds",
                        },
                    },
                },
            },
            "reauth_confirm": {
                "title": "Reauthenticate",
                "description": "Please reauthenticate with {name}",
                "data": {
                    "password": "Password",
                },
            },
        },
        "error": {
            "cannot_connect": "Failed to connect",
            "invalid_auth": "Invalid authentication",
            "unknown": "Unexpected error",
        },
        "abort": {
            "already_configured": "Device is already configured",
            "reauth_successful": "Reauthentication successful",
        },
        "progress": {
            "discovery": "Discovering devices",
        },
        "create_entry": {
            "default": "Successfully configured {name}",
        },
    },
    "config_subentries": {
        "device": {
            "entry_type": "Device",
            "initiate_flow": {
                "user": "Add device",
                "discovery": "Add discovered device",
            },
            "step": {
                "user": {
                    "title": "Add device",
                    "description": "Enter device details",
                    "data": {
                        "device_id": "Device ID",
                    },
                },
            },
            "error": {
                "invalid_device": "Invalid device",
            },
            "abort": {
                "device_exists": "Device already exists",
            },
        },
    },
    "options": {
        "step": {
            "init": {
                "title": "Options",
                "description": "Configure options for {name}",
                "data": {
                    "scan_interval": "Scan interval",
                },
                "data_description": {
                    "scan_interval": "How often to poll the device",
                },
            },
        },
        "error": {
            "invalid_interval": "Invalid scan interval",
        },
        "abort": {
            "cannot_connect": "Cannot connect to device",
        },
    },
    "preview_features": {
        "new_feature": {
            "name": "New feature",
            "description": "This is a new experimental feature, see https://example.com",
            "enable_confirmation": "Are you sure you want to enable this feature?",
            "disable_confirmation": "Are you sure you want to disable this feature?",
        },
    },
    "selector": {
        "mode": {
            "options": {
                "auto": "Automatic",
                "manual": "Manual",
                "eco": "Eco mode",
            },
        },
        "speed": {
            "choices": {
                "low": "Low",
                "medium": "Medium",
                "high": "High",
            },
        },
        "temperature": {
            "unit_of_measurement": {
                "celsius": "Celsius",
                "fahrenheit": "Fahrenheit",
            },
        },
        "field_new": {
            "fields": {
                "field_one": {
                    "name": "Field one",
                    "description": "Description of field one",
                    "overview_label": "Field one: {value}",
                },
                "field_two": {
                    "name": "Field two",
                },
            },
        },
        "field_old": {
            "fields": {
                "field_old": "Description of field old",
            },
        },
        "_": {
            "options": {
                "default_option": "Default option",
            },
        },
    },
    "device_automation": {
        "action_type": {
            "turn_on": "Turn on {entity_name}",
            "turn_off": "Turn off {entity_name}",
        },
        "condition_type": {
            "is_on": "{entity_name} is on",
            "is_off": "{entity_name} is off",
        },
        "trigger_type": {
            "turned_on": "{entity_name} turned on",
            "turned_off": "{entity_name} turned off",
        },
        "trigger_subtype": {
            "button_one": "Button one",
            "button_two": "Button two",
        },
        "extra_fields": {
            "brightness": "Brightness",
        },
        "extra_fields_descriptions": {
            "brightness": "The brightness level to set",
        },
    },
    "system_health": {
        "info": {
            "api_status": "API status",
            "connected_devices": "Connected devices",
        },
    },
    "config_panel": {
        "section_one": {
            "title": "Section one title",
            "subsection": {
                "item": "Subsection item",
            },
        },
        "_": {
            "common_key": "Common value",
        },
    },
    "application_credentials": {
        "description": (
            "To configure this integration, you need to create an application"
        ),
    },
    "issues": {
        "firmware_update_required": {
            "title": "Firmware update required",
            "fix_flow": {
                "step": {
                    "confirm": {
                        "title": "Confirm firmware update",
                        "description": "Your device needs a firmware update",
                        "data": {
                            "confirm": "I understand",
                        },
                    },
                },
                "abort": {
                    "update_failed": "Update failed",
                },
            },
        },
        "deprecated_yaml": {
            "title": "Deprecated YAML configuration",
            "short_title": "Deprecated YAML",
            "description": "YAML configuration is deprecated, please use the UI",
        },
    },
    "entity_component": {
        "_": {
            "name": "Test Integration",
            "state": {
                "on": "On",
                "off": "Off",
            },
            "state_attributes": {
                "mode": {
                    "name": "Mode",
                    "state": {
                        "auto": "Automatic",
                        "manual": "Manual",
                    },
                },
            },
        },
        "sensor": {
            "name": "Test Sensor",
            "state": {
                "idle": "Idle",
                "active": "Active",
            },
            "state_attributes": {
                "status": {
                    "name": "Status",
                    "state": {
                        "ok": "OK",
                        "error": "Error",
                    },
                },
            },
        },
    },
    "device": {
        "main_device": {
            "name": "Main device",
        },
        "secondary_device": {
            "name": "Secondary device",
        },
    },
    "entity": {
        "sensor": {
            "temperature": {
                "name": "Temperature",
                "state": {
                    "low": "Low",
                    "high": "High",
                },
                "state_attributes": {
                    "trend": {
                        "name": "Trend",
                        "state": {
                            "rising": "Rising",
                            "falling": "Falling",
                        },
                    },
                },
                "unit_of_measurement": "degrees",
            },
            "humidity": {
                "name": "Humidity",
            },
        },
        "binary_sensor": {
            "motion": {
                "name": "Motion",
                "state": {
                    "on": "Detected",
                    "off": "Clear",
                },
            },
        },
        "switch": {
            "power": {
                "name": "Power",
            },
        },
        "update": {
            "manual_actions": {
                "press_button": {
                    "description": (
                        "During the update, someone has to press {button} on "
                        "the device."
                    ),
                    "instruction": "Press {button} on the device.",
                },
            },
            "release_notes_messages": {
                "network_reliability": (
                    "Review {docs_url} before starting the update."
                ),
            },
        },
    },
    "exceptions": {
        "cannot_connect": {
            "message": "Cannot connect to {host}",
        },
        "invalid_credentials": {
            "message": "Invalid credentials for {username}",
        },
    },
    "services": {
        "set_value": {
            "name": "Set value",
            "description": "Sets a value on the device",
            "fields": {
                "value": {
                    "name": "Value",
                    "description": "The value to set",
                    "example": "100",
                },
                "target": {
                    "name": "Target",
                },
            },
            "sections": {
                "advanced": {
                    "name": "Advanced options",
                    "description": "Advanced configuration options",
                },
            },
        },
        "reload": {
            "name": "Reload",
            "description": "Reloads the integration",
        },
    },
    "conditions": {
        "is_on": {
            "name": "Is on",
            "description": "Test if the device is on",
            "fields": {
                "entity_id": {
                    "name": "Entity",
                    "description": "The entity to check",
                    "example": "light.living_room",
                },
                "some_option": {
                    "name": "Some option",
                },
            },
        },
    },
    "triggers": {
        "turned_on": {
            "name": "Turned on",
            "description": "When the device turns on",
            "fields": {
                "entity_id": {
                    "name": "Entity",
                    "description": "The entity to monitor",
                    "example": "light.living_room",
                },
                "some_option": {
                    "name": "Some option",
                },
            },
        },
    },
    "conversation": {
        "agent": {
            "done": "Done",
        },
    },
    "common": {
        "on": "On",
        "off": "Off",
        "unknown": "Unknown",
    },
}


def test_gen_strings_schema(
    config: Config,
) -> None:
    """Test gen_strings_schema validates all string types."""
    integration = get_integration("test_integration", config)
    schema = translations.gen_strings_schema(config, integration)

    # Validate the sample strings - should not raise
    validated = schema(SAMPLE_STRINGS)

    assert validated == SAMPLE_STRINGS


RELEASE_NOTES_MESSAGES_STRINGS = {
    "entity_component": {
        "release_notes_messages": {
            "battery_powered_update": "Battery powered devices may take longer to update.",
        },
    },
}


def test_release_notes_messages_entity_component_update(config: Config) -> None:
    """Test the update integration can define shared release notes messages."""
    integration = get_integration("update", config)
    schema = translations.gen_strings_schema(config, integration)

    assert schema(RELEASE_NOTES_MESSAGES_STRINGS) == RELEASE_NOTES_MESSAGES_STRINGS


def test_release_notes_messages_entity_component_only_for_update(
    config: Config,
) -> None:
    """Test other integrations can't define shared release notes messages."""
    integration = get_integration("test_integration", config)
    schema = translations.gen_strings_schema(config, integration)

    with pytest.raises(
        probatio.Invalid, match="entity::update::release_notes_messages"
    ):
        schema(RELEASE_NOTES_MESSAGES_STRINGS)


@pytest.mark.usefixtures("mock_core_integration")
def test_step_title_brand_name_shared_schema(config: Config) -> None:
    """Test the brand name step title check uses the validated integration."""
    blocked = get_integration("test_integration", config)
    allowed = get_integration("cert_expiry", config)
    assert "cert_expiry" in translations.ALLOW_NAME_TRANSLATION

    hits = translations._gen_strings_schema.cache_info().hits
    blocked_schema = translations.gen_strings_schema(config, blocked)
    allowed_schema = translations.gen_strings_schema(config, allowed)
    # Both integrations share one cached schema
    assert translations._gen_strings_schema.cache_info().hits > hits

    with pytest.raises(probatio.Invalid, match="Do not set title of step user"):
        blocked_schema({"config": {"step": {"user": {"title": blocked.name}}}})

    strings = {"config": {"step": {"user": {"title": allowed.name}}}}
    assert allowed_schema(strings) == strings


def test_removed_title_warning_shared_schema(config: Config) -> None:
    """Test the removed config.title warning lands on the validated integration."""
    config = replace(config, specific_integrations=[Path("first"), Path("second")])
    first = get_integration("first", config)
    second = get_integration("second", config)
    second_schema = translations.gen_strings_schema(config, second)
    first_schema = translations.gen_strings_schema(config, first)

    second_schema({"config": {"title": "Old title", "step": {}}})
    first_schema({"config": {"step": {}}})

    assert [warning.error for warning in second.warnings] == [
        translations.REMOVED_TITLE_MSG
    ]
    assert first.warnings == []


@pytest.mark.parametrize(
    "translation_string",
    [
        "An example is: https://example.com.",
        "www.example.com",
        "http://example.com:8080",
        "WWW.EXAMPLE.COM",
        "HTTPS://www.example.com",
    ],
)
def test_no_placeholders_used_for_urls(translation_string: str) -> None:
    """Test that translation strings containing URLs are rejected."""
    schema = probatio.Schema(translations.translation_value_validator)

    with pytest.raises(probatio.Invalid):
        schema(translation_string)


@pytest.mark.parametrize(
    "translation_string",
    [
        "An example is: https://example.com.",
        "www.example.com",
        "http://example.com:8080",
        "WWW.EXAMPLE.COM",
        "HTTPS://www.example.com",
    ],
)
def test_allow_urls_in_translation_value(translation_string: str) -> None:
    """Test that URLs are allowed when allow_urls=True."""
    schema = probatio.Schema(
        translations.custom_translation_value_validator(allow_urls=True)
    )

    # Should not raise
    schema(translation_string)


@pytest.mark.parametrize(
    "translation_string",
    [
        "Field one",
        "Field one: {name}",
        "Field one: {value} {name}",
    ],
)
def test_overview_label_requires_value_placeholder(translation_string: str) -> None:
    """Test that overview labels must only use the value placeholder."""
    schema = probatio.Schema(translations.overview_label_validator)

    with pytest.raises(probatio.Invalid):
        schema(translation_string)

    schema("Field one: {value}")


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


def test_homeassistant_schema_integration_category(config: Config) -> None:
    """Test the homeassistant integration accepts integration categories."""
    integration = get_integration("homeassistant", config)
    schema = translations.gen_homeassistant_schema(config, integration)

    assert schema(INTEGRATION_CATEGORY_STRINGS) == INTEGRATION_CATEGORY_STRINGS


def test_integration_category_only_for_homeassistant(config: Config) -> None:
    """Test other integrations can't define integration categories."""
    integration = get_integration("test_integration", config)
    schema = translations.gen_strings_schema(config, integration)

    with pytest.raises(probatio.Invalid, match="not a valid option"):
        schema(INTEGRATION_CATEGORY_STRINGS)


@pytest.mark.parametrize(
    "integration_category",
    [
        {"Energy": {"name": "Energy", "description": "Energy things."}},
        {"energy": {"name": "Energy"}},
        {"energy": {"description": "Energy things."}},
        {
            "energy": {
                "name": "Energy",
                "description": "Energy things.",
                "subcategory": {"Meters": {"name": "Meters"}},
            }
        },
        {
            "energy": {
                "name": "Energy",
                "description": "Energy things.",
                "subcategory": {"meters": {}},
            }
        },
    ],
)
def test_homeassistant_schema_invalid_integration_category(
    config: Config, integration_category: dict
) -> None:
    """Test invalid integration categories are rejected."""
    integration = get_integration("homeassistant", config)
    schema = translations.gen_homeassistant_schema(config, integration)

    with pytest.raises(probatio.Invalid):
        schema({"integration_category": integration_category})


INTEGRATION_CONNECTIVITY_STRINGS = {
    "integration_connectivity": {
        "zigbee": {
            "name": "Zigbee",
            "description": "Zigbee devices, through a Zigbee radio or a bridge.",
        },
        "cloud": {
            "name": "Cloud",
            "description": "Services on the internet, like a manufacturer's cloud.",
        },
    },
}


def test_homeassistant_schema_integration_connectivity(config: Config) -> None:
    """Test the homeassistant integration accepts connectivity values."""
    integration = get_integration("homeassistant", config)
    schema = translations.gen_homeassistant_schema(config, integration)

    assert schema(INTEGRATION_CONNECTIVITY_STRINGS) == INTEGRATION_CONNECTIVITY_STRINGS


def test_integration_connectivity_only_for_homeassistant(config: Config) -> None:
    """Test other integrations can't define connectivity values."""
    integration = get_integration("test_integration", config)
    schema = translations.gen_strings_schema(config, integration)

    with pytest.raises(probatio.Invalid, match="not a valid option"):
        schema(INTEGRATION_CONNECTIVITY_STRINGS)


@pytest.mark.parametrize(
    "integration_connectivity",
    [
        {"Zigbee": {"name": "Zigbee", "description": "Zigbee devices."}},
        {"zigbee": {"name": "Zigbee"}},
        {"zigbee": {"description": "Zigbee devices."}},
        {
            "zigbee": {
                "name": "Zigbee",
                "description": "Zigbee devices.",
                "subcategory": {"coordinators": {"name": "Coordinators"}},
            }
        },
    ],
)
def test_homeassistant_schema_invalid_integration_connectivity(
    config: Config, integration_connectivity: dict
) -> None:
    """Test invalid connectivity values are rejected."""
    integration = get_integration("homeassistant", config)
    schema = translations.gen_homeassistant_schema(config, integration)

    with pytest.raises(probatio.Invalid):
        schema({"integration_connectivity": integration_connectivity})


@pytest.mark.parametrize(
    ("strings", "expected_errors"),
    [
        pytest.param(
            {
                "config": {
                    "step": {
                        "user": {"data_description": {"password": "Your password"}},
                        "reauth_confirm": {
                            "data_description": {"password": "Your password"}
                        },
                    }
                }
            },
            [
                "config.step.reauth_confirm.data_description.password duplicates "
                "config.step.user.data_description.password; use "
                "[%key:component::test_integration::config::step::user"
                "::data_description::password%]"
            ],
            id="data_description_copy",
        ),
        pytest.param(
            {
                "config": {
                    "step": {
                        "reconfigure": {"description": "Enter the details"},
                        "credentials": {"description": "Enter the details"},
                    }
                }
            },
            [
                "config.step.reconfigure.description duplicates "
                "config.step.credentials.description; use "
                "[%key:component::test_integration::config::step::credentials"
                "::description%]"
            ],
            id="description_copy_alphabetical_source",
        ),
        pytest.param(
            {
                "config": {"step": {"user": {"data": {"interval": "Interval"}}}},
                "options": {"step": {"init": {"data": {"interval": "Interval"}}}},
            },
            [
                "options.step.init.data.interval duplicates "
                "config.step.user.data.interval; use "
                "[%key:component::test_integration::config::step::user"
                "::data::interval%]"
            ],
            id="options_copies_config",
        ),
        pytest.param(
            {
                "config": {
                    "error": {"invalid_mac": "Invalid MAC address"},
                    "abort": {"invalid_mac": "Invalid MAC address"},
                },
                "options": {"error": {"invalid_mac": "Invalid MAC address"}},
            },
            [
                "config.error.invalid_mac duplicates config.abort.invalid_mac; use "
                "[%key:component::test_integration::config::abort::invalid_mac%]",
                "options.error.invalid_mac duplicates config.abort.invalid_mac; use "
                "[%key:component::test_integration::config::abort::invalid_mac%]",
            ],
            id="abort_error_copy",
        ),
        pytest.param(
            {
                "config": {
                    "step": {
                        "user": {"data_description": {"password": "Your password"}},
                        "reauth_confirm": {
                            "data_description": {
                                "password": "[%key:component::test_integration::"
                                "config::step::user::data_description::password%]"
                            }
                        },
                    }
                }
            },
            [],
            id="reference",
        ),
        pytest.param(
            {
                "config": {
                    "step": {
                        "user": {"data_description": {"api_key": "Your secret"}},
                        "reauth_confirm": {
                            "data_description": {"token": "Your secret"}
                        },
                    },
                    "error": {"cannot_connect": "Failed"},
                    "abort": {"connection_failed": "Failed"},
                }
            },
            [
                "config.step.reauth_confirm.data_description.token duplicates "
                "config.step.user.data_description.api_key; use "
                "[%key:component::test_integration::config::step::user"
                "::data_description::api_key%]",
                "config.error.cannot_connect duplicates "
                "config.abort.connection_failed; use "
                "[%key:component::test_integration::config::abort"
                "::connection_failed%]",
            ],
            id="different_key",
        ),
        pytest.param(
            {
                "config": {
                    "step": {
                        "user": {
                            "description": "Host",
                            "data": {"host": "Host"},
                            "data_description": {"host": "Host"},
                        }
                    },
                    "error": {"host": "Host"},
                }
            },
            [],
            id="different_kind",
        ),
        pytest.param(
            {
                "config": {
                    "step": {
                        "user": {"data_description": {"password": "Your password"}},
                        "reauth_confirm": {
                            "data_description": {"password": "Your password"}
                        },
                        "reconfigure": {
                            "data_description": {
                                "password": "[%key:component::test_integration::"
                                "config::step::reauth_confirm::data_description"
                                "::password%]"
                            }
                        },
                    }
                }
            },
            [],
            id="copy_already_referenced",
        ),
    ],
)
@pytest.mark.usefixtures("mock_core_integration")
def test_find_duplicate_strings(
    config: Config, strings: dict[str, Any], expected_errors: list[str]
) -> None:
    """Test literal copies of flow strings are flagged."""
    integration = get_integration("test_integration", config)
    referenced: set[str] = set()
    translations.find_referenced_keys(strings, referenced)

    translations.find_duplicate_strings(integration, strings, referenced)

    assert [error.error for error in integration.errors] == expected_errors


def test_find_duplicate_strings_custom_integration(config: Config) -> None:
    """Test copies in custom integrations are only a warning."""
    integration = get_integration("test_integration", config)
    strings = {
        "config": {
            "error": {"invalid_mac": "Invalid MAC address"},
            "abort": {"invalid_mac": "Invalid MAC address"},
        }
    }

    translations.find_duplicate_strings(integration, strings, set())

    assert integration.errors == []
    assert [warning.error for warning in integration.warnings] == [
        "config.error.invalid_mac duplicates config.abort.invalid_mac; use "
        "[%key:component::test_integration::config::abort::invalid_mac%]"
    ]


@pytest.mark.parametrize(
    ("other_reference", "expected_errors"),
    [
        pytest.param(
            "common::test",
            [
                "config.step.reauth_confirm.description duplicates "
                "config.step.user.description; use "
                "[%key:component::test_integration::config::step::user::description%]"
            ],
            id="copy_not_referenced",
        ),
        pytest.param(
            "component::test_integration::config::step::reauth_confirm::description",
            [],
            id="copy_referenced_by_other_integration",
        ),
    ],
)
@pytest.mark.usefixtures("mock_core_integration")
def test_validate_duplicate_strings_other_integration(
    config: Config,
    tmp_path: Path,
    other_reference: str,
    expected_errors: list[str],
) -> None:
    """Test copies that another integration references are not flagged."""
    components_path = tmp_path / "homeassistant/components"
    integration_path = components_path / "test_integration"
    other_path = components_path / "other_integration"
    integration_path.mkdir(parents=True)
    other_path.mkdir()
    (tmp_path / "homeassistant/strings.json").write_text(
        json.dumps({"common": {"test": "Test"}})
    )
    (integration_path / "strings.json").write_text(
        json.dumps(
            {
                "config": {
                    "step": {
                        "user": {"description": "Enter the details"},
                        "reauth_confirm": {"description": "Enter the details"},
                    }
                }
            }
        )
    )
    (other_path / "strings.json").write_text(
        json.dumps(
            {
                "config": {
                    "step": {"user": {"description": f"[%key:{other_reference}%]"}}
                }
            }
        )
    )
    config = replace(config, root=tmp_path)
    integration = replace(
        get_integration("test_integration", config), path=integration_path
    )

    translations.validate({integration.domain: integration}, config)

    assert [error.error for error in integration.errors] == expected_errors
