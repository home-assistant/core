"""Tests for hassfest quality scale validation."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from hassfest.model import Config, Integration
import pytest
import yaml

from script.hassfest import quality_scale

DOMAIN = "test_quality_scale"

type ValidateQualityScale = Callable[..., list[str]]


@pytest.fixture
def validate_quality_scale(
    config: Config, tmp_path: Path, mock_core_integration: None
) -> ValidateQualityScale:
    """Return a function that validates a quality scale file.

    By default the integration is Bronze, and every rule is exempt. Pass rules
    to override, config_flow_code to add a config_flow.py, and manifest keys to
    change the manifest.
    """

    def _validate(
        rules: dict[str, Any] | None = None,
        *,
        config_flow_code: str | None = None,
        **manifest: Any,
    ) -> list[str]:
        path = tmp_path / DOMAIN
        path.mkdir()
        if config_flow_code is not None:
            (path / "config_flow.py").write_text(config_flow_code)
        (path / "quality_scale.yaml").write_text(
            yaml.safe_dump(
                {
                    "rules": {
                        rule.name: {"status": "exempt", "comment": "Not applicable."}
                        for rule in quality_scale.ALL_RULES
                    }
                    | (rules or {})
                }
            )
        )
        integration = Integration(
            path,
            _config=config,
            _manifest={
                "domain": DOMAIN,
                "name": "Test",
                "quality_scale": "bronze",
                **manifest,
            },
        )

        quality_scale.validate({DOMAIN: integration}, config)

        return [error.error for error in integration.errors]

    return _validate


def _pull_request_error(reference: str) -> str:
    """Return the error for a comment on the brands rule with a reference."""
    return (
        f"[brands] The comment refers to a pull request ({reference})."
        " Describe what is missing or why the rule is exempt instead, and"
        " update the status in the pull request that completes the rule."
    )


@pytest.mark.parametrize(
    ("comment", "errors"),
    [
        pytest.param(
            "See https://github.com/home-assistant/core/pull/134027",
            [_pull_request_error("github.com/home-assistant/core/pull/134027")],
            id="pull_request_url",
        ),
        pytest.param(
            "The icon is in home-assistant/brands#11237.",
            [_pull_request_error("home-assistant/brands#11237")],
            id="repository_reference",
        ),
        pytest.param(
            "Will be fixed in PR #147064.",
            [_pull_request_error("PR #147064")],
            id="pr_with_hash",
        ),
        pytest.param(
            "Future enhancements. PR 153958",
            [_pull_request_error("PR 153958")],
            id="pr_without_hash",
        ),
        pytest.param(
            "Will be fixed in #12345.",
            [_pull_request_error("#12345")],
            id="bare_number",
        ),
        pytest.param(
            "Reauthentication will be added in a follow-up PR.",
            [],
            id="follow_up_without_number",
        ),
        pytest.param(
            "Blocked by https://github.com/home-assistant/core/issues/123456",
            [],
            id="issue_url",
        ),
        pytest.param("The device supports Wi-Fi 802.11#5.", [], id="hash_in_word"),
        pytest.param("The light reports the color #fff when off.", [], id="color"),
    ],
)
def test_pull_request_reference_in_comment(
    validate_quality_scale: ValidateQualityScale, comment: str, errors: list[str]
) -> None:
    """Test comments that refer to a pull request are rejected."""
    assert (
        validate_quality_scale({"brands": {"status": "exempt", "comment": comment}})
        == errors
    )


@pytest.mark.parametrize(
    ("config_flow", "expect_error"),
    [
        pytest.param(True, True, id="with-config-flow"),
        pytest.param(False, False, id="without-config-flow"),
    ],
)
def test_config_flow_cannot_have_legacy_quality_scale(
    validate_quality_scale: ValidateQualityScale,
    config_flow: bool,
    expect_error: bool,
) -> None:
    """Test that config flows cannot use the legacy quality scale."""
    errors = validate_quality_scale(config_flow=config_flow, quality_scale="legacy")

    assert (
        "Integrations with a config flow cannot have a legacy quality scale." in errors
    ) is expect_error


@pytest.mark.parametrize(
    ("rule", "config_flow_code"),
    [
        pytest.param(
            "unique-config-entry",
            "def step(self):\n    self._async_abort_entries_match({})\n",
            id="unique_config_entry_abort_entries_match",
        ),
        pytest.param(
            "unique-config-entry",
            "async def step(self):\n"
            "    await self.async_set_unique_id('id')\n"
            "    self._abort_if_unique_id_configured()\n",
            id="unique_config_entry_unique_id",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(InfraredConsumerConfigFlow, domain='test'):\n    pass\n",
            id="unique_config_entry_infrared_consumer_flow",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(infrared.InfraredConsumerConfigFlow, domain='test'):\n"
            "    pass\n",
            id="unique_config_entry_infrared_consumer_flow_module",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(InfraredConsumerConfigFlow, domain='test'):\n"
            "    async def async_step_user(self, user_input=None):\n"
            "        self._async_abort_infrared_entities_match(user_input)\n",
            id="unique_config_entry_infrared_consumer_own_user_step",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(RadioFrequencyConsumerConfigFlow, domain='test'):\n    pass\n",
            id="unique_config_entry_rf_consumer_flow",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(RadioFrequencyConsumerConfigFlow, domain='test'):\n"
            "    async def async_step_user(self, user_input=None):\n"
            "        self._async_abort_rf_entities_match(user_input)\n",
            id="unique_config_entry_rf_consumer_own_user_step",
        ),
        pytest.param(
            "reconfiguration-flow",
            "class Flow(ConfigFlow, domain='test'):\n"
            "    async def async_step_reconfigure(self, user_input=None):\n"
            "        pass\n",
            id="reconfiguration_flow_async_step_reconfigure",
        ),
        pytest.param(
            "reconfiguration-flow",
            "class Flow(InfraredConsumerConfigFlow, domain='test'):\n    pass\n",
            id="reconfiguration_flow_infrared_consumer_flow",
        ),
        pytest.param(
            "reconfiguration-flow",
            "class Flow(infrared.InfraredConsumerConfigFlow, domain='test'):\n"
            "    pass\n",
            id="reconfiguration_flow_infrared_consumer_flow_module",
        ),
        pytest.param(
            "reconfiguration-flow",
            "class Flow(RadioFrequencyConsumerConfigFlow, domain='test'):\n    pass\n",
            id="reconfiguration_flow_rf_consumer_flow",
        ),
    ],
)
def test_config_flow_rule_done(
    validate_quality_scale: ValidateQualityScale, rule: str, config_flow_code: str
) -> None:
    """Test config flows that follow a done rule pass."""
    assert (
        validate_quality_scale({rule: "done"}, config_flow_code=config_flow_code) == []
    )


@pytest.mark.parametrize(
    ("rule", "config_flow_code", "error"),
    [
        pytest.param(
            "unique-config-entry",
            "def step(self):\n    self.async_create_entry()\n",
            "Integration doesn't prevent the same device or service from being"
            " set up twice in {config_flow_file}",
            id="unique_config_entry_no_check",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(InfraredConsumerConfigFlow, domain='test'):\n"
            "    async def async_step_user(self, user_input=None):\n"
            "        return self.async_create_entry()\n",
            "Integration doesn't prevent the same device or service from being"
            " set up twice in {config_flow_file}",
            id="unique_config_entry_infrared_consumer_own_user_step_no_check",
        ),
        pytest.param(
            "unique-config-entry",
            "class Flow(RadioFrequencyConsumerConfigFlow, domain='test'):\n"
            "    async def async_step_user(self, user_input=None):\n"
            "        return self.async_create_entry()\n",
            "Integration doesn't prevent the same device or service from being"
            " set up twice in {config_flow_file}",
            id="unique_config_entry_rf_consumer_own_user_step_no_check",
        ),
        pytest.param(
            "reconfiguration-flow",
            "class Flow(ConfigFlow, domain='test'):\n    pass\n",
            "Integration does not support a reconfiguration flow"
            " (is missing `async_step_reconfigure` in {config_flow_file})",
            id="reconfiguration_flow_config_flow",
        ),
    ],
)
def test_config_flow_rule_done_not_met(
    validate_quality_scale: ValidateQualityScale,
    tmp_path: Path,
    rule: str,
    config_flow_code: str,
    error: str,
) -> None:
    """Test config flows that do not follow a done rule fail."""
    config_flow_file = tmp_path / DOMAIN / "config_flow.py"

    assert validate_quality_scale(
        {rule: "done"}, config_flow_code=config_flow_code
    ) == [
        f"[{rule}] {error.format(config_flow_file=config_flow_file)}",
        quality_scale.RULE_URL.format(rule_name=rule),
    ]


DEVICE_ENTITY = """
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity


class TestEntity(Entity):
    def __init__(self) -> None:
        self._attr_device_info = DeviceInfo(identifiers={("test", "1")})
"""

INIT = """
async def async_setup_entry(hass, entry):
    return True


async def async_unload_entry(hass, entry):
    return True
"""


def _get_integration(
    tmp_path: Path,
    config: Config,
    rules: dict[str, str | dict[str, str]],
    files: dict[str, str],
) -> Integration:
    """Create an integration with a quality scale file and source files."""
    path = tmp_path / "test"
    path.mkdir()
    for name, content in files.items():
        (path / name).write_text(content)

    all_rules: dict[str, str | dict[str, str]] = {
        rule.name: {"status": "exempt", "comment": "Not relevant for this test"}
        for rule in quality_scale.ALL_RULES
    }
    all_rules.update(rules)
    lines = ["rules:"]
    for name, value in all_rules.items():
        if isinstance(value, str):
            lines.append(f"  {name}: {value}")
        else:
            lines.append(f"  {name}:")
            lines.extend(f"    {key}: {val}" for key, val in value.items())
    (path / "quality_scale.yaml").write_text("\n".join(lines) + "\n")

    return Integration(
        path,
        _config=config,
        _manifest={
            "domain": "test",
            "name": "Test",
            "documentation": "https://example.com",
            "codeowners": ["@awesome"],
            "quality_scale": "bronze",
        },
    )


@pytest.mark.usefixtures("mock_core_integration")
@pytest.mark.parametrize(
    ("rules", "files", "expected_warnings"),
    [
        pytest.param(
            {"devices": "todo", "config-entry-unloading": "todo"},
            {"__init__.py": INIT, "entity.py": DEVICE_ENTITY},
            [
                "[config-entry-unloading] Rule is marked as todo, but the "
                "integration appears to implement it. Mark it as done, or add "
                "a comment explaining what is still missing",
                "[devices] Rule is marked as todo, but the integration appears "
                "to implement it. Mark it as done, or add a comment explaining "
                "what is still missing",
            ],
            id="todo_but_implemented",
        ),
        pytest.param(
            {
                "devices": {"status": "todo", "comment": "Not all entities"},
                "config-entry-unloading": {
                    "status": "todo",
                    "comment": "Not everything is cleaned up",
                },
            },
            {"__init__.py": INIT, "entity.py": DEVICE_ENTITY},
            [],
            id="todo_with_comment",
        ),
        pytest.param(
            {"devices": "todo", "config-entry-unloading": "todo"},
            {"__init__.py": "async def async_setup_entry(hass, entry): ..."},
            [],
            id="todo_not_implemented",
        ),
        pytest.param(
            {"devices": "done", "config-entry-unloading": "done"},
            {"__init__.py": INIT, "entity.py": DEVICE_ENTITY},
            [],
            id="done_and_implemented",
        ),
    ],
)
def test_todo_rule_implemented(
    config: Config,
    tmp_path: Path,
    rules: dict[str, str | dict[str, str]],
    files: dict[str, str],
    expected_warnings: list[str],
) -> None:
    """Test that a bare todo for an implemented rule raises a warning."""
    integration = _get_integration(tmp_path, config, rules, files)
    quality_scale.validate_iqs_file(config, integration)
    assert integration.errors == []
    assert [warning.error for warning in integration.warnings] == expected_warnings


@pytest.mark.usefixtures("mock_core_integration")
def test_done_rule_not_implemented(config: Config, tmp_path: Path) -> None:
    """Test that a done rule that is not implemented is flagged."""
    integration = _get_integration(
        tmp_path,
        config,
        {"devices": "done", "config-entry-unloading": "done"},
        {"__init__.py": "async def async_setup_entry(hass, entry): ..."},
    )
    quality_scale.validate_iqs_file(config, integration)
    errors = {error.error for error in integration.errors}
    assert errors == {
        "[config-entry-unloading] Integration does not support config entry "
        f"unloading (is missing `async_unload_entry` in {integration.path / '__init__.py'})",
        quality_scale.RULE_URL.format(rule_name="config-entry-unloading"),
        "[devices] Integration does not create any devices (no `DeviceInfo`, "
        "`_attr_device_info` or `device_info` found)",
        quality_scale.RULE_URL.format(rule_name="devices"),
    }


def _get_validator_integration(
    tmp_path: Path, config: Config, files: dict[str, str], manifest: dict[str, Any]
) -> Integration:
    """Create an integration with the given source files and manifest keys."""
    path = tmp_path / "test"
    path.mkdir()
    for name, content in files.items():
        (path / name).write_text(content)
    return Integration(
        path,
        _config=config,
        _manifest={"domain": "test", "name": "Test", **manifest},
    )


@pytest.mark.parametrize(
    ("rule", "files", "manifest", "implemented"),
    [
        pytest.param(
            "devices",
            {"entity.py": DEVICE_ENTITY},
            {},
            True,
            id="devices_device_info",
        ),
        pytest.param(
            "devices",
            {
                "entity.py": """
class TestEntity:
    _attr_device_info: DeviceInfo | None
    _attr_device_info = None

    def __init__(self) -> None:
        self._attr_device_info = None
"""
            },
            {},
            False,
            id="devices_none_or_annotation_only",
        ),
        pytest.param(
            "config-entry-unloading",
            {"sensor.py": ""},
            {},
            False,
            id="config_entry_unloading_missing_init",
        ),
        pytest.param(
            "reconfiguration-flow",
            {
                "config_flow.py": """
class TestConfigFlow(ConfigFlow, domain="test"):
    async def async_step_reconfigure(self, user_input=None): ...
"""
            },
            {},
            True,
            id="reconfiguration_flow_config_entry",
        ),
        pytest.param(
            "reconfiguration-flow",
            {
                "config_flow.py": """
class TestConfigFlow(ConfigFlow, domain="test"):
    async def async_step_user(self, user_input=None): ...


class TestSubentryFlow(ConfigSubentryFlow):
    async def async_step_reconfigure(self, user_input=None): ...
"""
            },
            {},
            False,
            id="reconfiguration_flow_subentry_only",
        ),
        pytest.param(
            "discovery",
            {"config_flow.py": ""},
            {"dhcp": [{"macaddress": "AABBCC*"}]},
            True,
            id="discovery_dhcp",
        ),
        pytest.param(
            "discovery",
            {
                "config_flow.py": """
class TestConfigFlow(ConfigFlow, domain="test"):
    async def async_step_dhcp(self, discovery_info): ...
"""
            },
            {"dhcp": [{"registered_devices": True}]},
            False,
            id="discovery_dhcp_registered_devices_only",
        ),
        pytest.param(
            "discovery",
            {"config_flow.py": ""},
            {"dhcp": [{"registered_devices": True, "macaddress": "AABBCC*"}]},
            False,
            id="discovery_dhcp_registered_devices_with_macaddress",
        ),
        pytest.param(
            "diagnostics",
            {
                "diagnostics.py": "async def async_get_config_entry_diagnostics(hass, entry): ..."
            },
            {},
            True,
            id="diagnostics_config_entry",
        ),
        pytest.param(
            "diagnostics",
            {
                "diagnostics.py": "async def async_get_device_diagnostics(hass, entry, device): ..."
            },
            {},
            True,
            id="diagnostics_device",
        ),
        pytest.param(
            "diagnostics",
            {"diagnostics.py": "async def other(hass, entry): ..."},
            {},
            False,
            id="diagnostics_no_function",
        ),
        pytest.param(
            "diagnostics",
            {"sensor.py": ""},
            {},
            False,
            id="diagnostics_missing_file",
        ),
        pytest.param(
            "reauthentication-flow",
            {
                "config_flow.py": """
class TestConfigFlow(ConfigFlow, domain="test"):
    async def async_step_reauth(self, entry_data): ...
"""
            },
            {},
            True,
            id="reauthentication_flow",
        ),
        pytest.param(
            "reauthentication-flow",
            {
                "config_flow.py": """
class TestConfigFlow(ConfigFlow, domain="test"):
    async def async_step_user(self, user_input=None): ...
"""
            },
            {},
            False,
            id="reauthentication_flow_no_step",
        ),
        pytest.param(
            "reauthentication-flow",
            {"sensor.py": ""},
            {},
            False,
            id="reauthentication_flow_missing_config_flow",
        ),
    ],
)
def test_validator(
    config: Config,
    tmp_path: Path,
    rule: str,
    files: dict[str, str],
    manifest: dict[str, Any],
    implemented: bool,
) -> None:
    """Test that the validators detect whether a rule is implemented."""
    integration = _get_validator_integration(tmp_path, config, files, manifest)
    errors = quality_scale.VALIDATORS[rule].validate(
        config, integration, rules_done=set()
    )
    assert (not errors) is implemented
