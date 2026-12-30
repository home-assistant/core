"""Tests for hassfest services."""

from pathlib import Path
from typing import Any

from hassfest.model import Config, Integration
import probatio
import pytest

from homeassistant.util.yaml.loader import parse_yaml
from script.hassfest import services


@pytest.mark.parametrize(
    "services_yaml",
    [
        pytest.param(
            """
            record:
              fields:
                snapshot:
                  selector:
                    constant:
                      value: true
                duration:
                  visible:
                    field: snapshot
                    operator: not_exists
                  selector:
                    duration:
            """,
            id="field",
        ),
        pytest.param(
            """
            record:
              fields:
                mode:
                  selector:
                    select:
                      options:
                        - clip
                        - snapshot
                advanced:
                  visible:
                    - field: mode
                      value: clip
                  fields:
                    duration:
                      selector:
                        duration:
                    fade:
                      visible:
                        field: duration
                        operator: exists
                      selector:
                        boolean:
            """,
            id="section",
        ),
        pytest.param(
            """
            record:
              fields:
                mode:
                  visible: false
                  selector:
                    text:
            """,
            id="boolean",
        ),
        pytest.param(
            """
            record:
              fields:
                source:
                  fields:
                    mode:
                      selector:
                        text:
                output:
                  fields:
                    duration:
                      visible:
                        field: mode
                        value: clip
                      selector:
                        duration:
            """,
            id="field_in_another_section",
        ),
    ],
)
@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(services.CORE_INTEGRATION_SERVICES_SCHEMA, id="core"),
        pytest.param(services.CUSTOM_INTEGRATION_SERVICES_SCHEMA, id="custom"),
    ],
)
def test_valid_visible(schema: probatio.Schema, services_yaml: str) -> None:
    """Test valid visible conditions."""
    schema(parse_yaml(services_yaml))


@pytest.mark.parametrize(
    ("services_yaml", "match"),
    [
        pytest.param(
            """
            record:
              fields:
                duration:
                  visible:
                    field: mode
                    value: clip
                  selector:
                    duration:
            """,
            "Visible condition of duration refers to unknown field mode",
            id="unknown_field",
        ),
        pytest.param(
            """
            record:
              fields:
                duration:
                  visible:
                    field: duration
                    operator: exists
                  selector:
                    duration:
            """,
            "Visible condition of duration cannot refer to its own field duration",
            id="itself",
        ),
        pytest.param(
            """
            record:
              fields:
                advanced:
                  visible:
                    field: duration
                    operator: exists
                  fields:
                    duration:
                      selector:
                        duration:
            """,
            "Visible condition of advanced cannot refer to its own field duration",
            id="section_own_field",
        ),
        pytest.param(
            """
            record:
              fields:
                options:
                  visible:
                    field: options
                    operator: exists
                  fields:
                    options:
                      selector:
                        text:
            """,
            "Visible condition of options cannot refer to its own field options",
            id="section_and_field_with_the_same_name",
        ),
        pytest.param(
            """
            record:
              fields:
                mode:
                  selector:
                    text:
                duration:
                  visible:
                    field: mode
                    operator: greater_than
                    value: 1
                  selector:
                    duration:
            """,
            "value must be one of .* at 'record.fields.duration.visible.operator'",
            id="unknown_operator",
        ),
        pytest.param(
            """
            record:
              fields:
                advanced:
                  fields:
                    duration:
                      selector:
                        duration:
                mode:
                  visible:
                    field: advanced
                    operator: exists
                  selector:
                    text:
            """,
            "Visible condition of mode refers to unknown field advanced",
            id="section_name",
        ),
        pytest.param(
            """
            record:
              fields:
                mode:
                  visible:
                    field: duration
                    operator: exists
                  selector:
                    text:
                duration:
                  visible:
                    field: mode
                    operator: exists
                  selector:
                    duration:
            """,
            "Visible conditions of duration, mode depend on each other",
            id="loop",
        ),
        pytest.param(
            """
            record:
              fields:
                mode:
                  visible:
                    field: duration
                    operator: exists
                  selector:
                    text:
                advanced:
                  visible:
                    field: mode
                    operator: exists
                  fields:
                    duration:
                      selector:
                        duration:
            """,
            "Visible conditions of duration, mode depend on each other",
            id="loop_through_section",
        ),
    ],
)
@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(services.CORE_INTEGRATION_SERVICES_SCHEMA, id="core"),
        pytest.param(services.CUSTOM_INTEGRATION_SERVICES_SCHEMA, id="custom"),
    ],
)
def test_invalid_visible(
    schema: probatio.Schema, services_yaml: str, match: str
) -> None:
    """Test invalid visible conditions are rejected."""
    with pytest.raises(probatio.Invalid, match=match):
        schema(parse_yaml(services_yaml))


@pytest.mark.parametrize(
    ("service_icons", "errors"),
    [
        pytest.param(
            {
                "record": {"service": "mdi:record", "sections": {"advanced": "mdi:a"}},
                "stop": {"service": "mdi:stop"},
            },
            [],
            id="valid",
        ),
        pytest.param(
            {
                "record": {"service": "mdi:record", "sections": {"mode": "mdi:a"}},
                "reboot": {"service": "mdi:restart"},
            },
            [
                "Service record has an icon for unknown section mode in icons.json",
                "Icon for unknown service reboot in icons.json",
            ],
            id="unknown",
        ),
    ],
)
def test_unknown_service_icons(
    config: Config,
    tmp_path: Path,
    service_icons: dict[str, Any],
    errors: list[str],
) -> None:
    """Test icons for unknown services and sections are reported."""
    integration = Integration(tmp_path, _config=config)
    services_yaml = parse_yaml(
        """
        record:
          fields:
            mode:
              selector:
                text:
            advanced:
              fields:
                duration:
                  selector:
                    duration:
        stop:
        """
    )

    services.check_unknown_service_icons(integration, services_yaml, service_icons)

    assert [error.error for error in integration.errors] == errors


@pytest.mark.usefixtures("mock_core_integration")
def test_service_icons_without_services(config: Config, tmp_path: Path) -> None:
    """Test service icons are reported when services.yaml is gone."""
    (tmp_path / "icons.json").write_text(
        '{"services": {"reboot": {"service": "mdi:restart"}}}'
    )
    integration = Integration(tmp_path, _config=config)

    services.validate_services(config, integration)

    assert [error.error for error in integration.errors] == [
        "Icon for unknown service reboot in icons.json"
    ]


@pytest.mark.parametrize(
    ("files", "errors"),
    [
        pytest.param({"icons.json": "[]"}, [], id="icons_without_services_yaml"),
        pytest.param(
            {"icons.json": '{"services": []}'},
            [],
            id="service_icons_without_services_yaml",
        ),
        pytest.param(
            {"services.yaml": "stop:", "icons.json": "[]"},
            ["Service stop has no icon in icons.json."],
            id="icons",
        ),
        pytest.param(
            {"services.yaml": "stop:", "icons.json": '{"services": []}'},
            ["Service stop has no icon in icons.json."],
            id="service_icons",
        ),
        pytest.param(
            {"services.yaml": "stop:", "icons.json": '{"services": {"stop": null}}'},
            [],
            id="service_icon",
        ),
        pytest.param(
            {
                "services.yaml": "stop:",
                "icons.json": '{"services": {"stop": {"sections": null}}}',
            },
            [],
            id="sections",
        ),
    ],
)
@pytest.mark.usefixtures("mock_core_integration")
def test_malformed_service_icons(
    config: Config, tmp_path: Path, files: dict[str, str], errors: list[str]
) -> None:
    """Test malformed icons, reported by the icons plugin, don't abort the check."""
    for name, content in files.items():
        (tmp_path / name).write_text(content)
    integration = Integration(tmp_path, _config=config)

    services.validate_services(config, integration)

    assert [error.error for error in integration.errors] == errors
