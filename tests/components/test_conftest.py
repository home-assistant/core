"""Tests for component test fixtures."""

from collections.abc import Callable, Coroutine
from types import ModuleType
from typing import Any
from unittest.mock import Mock

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    QualityScaleStatus,
    async_get_device_automations,
    mock_integration,
    mock_platform,
)

from homeassistant.components.device_automation import (
    DEVICE_TRIGGER_BASE_SCHEMA,
    DeviceAutomationType,
    helpers as device_automation_helpers,
)
from homeassistant.components.repairs import (
    DOMAIN as REPAIRS_DOMAIN,
    RepairsFlow,
    RepairsFlowResult,
    repairs_flow_manager,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState, ConfigFlow
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import Unauthorized, UnknownUser
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component

from . import conftest as components_conftest


@pytest.mark.parametrize(
    "exception_type",
    [
        pytest.param(Unauthorized, id="unauthorized"),
        pytest.param(UnknownUser, id="unknown-user"),
    ],
)
async def test_authorization_errors_do_not_require_integration_translations(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    exception_type: Callable[[], Unauthorized],
) -> None:
    """Test core authorization errors do not require integration translations."""
    monkeypatch.setattr(
        components_conftest,
        "_get_request_quality_scale",
        lambda *_: QualityScaleStatus.DONE,
    )
    translation_errors: dict[str, str] = {}

    await components_conftest._check_exception_translation(
        hass,
        exception_type(),
        translation_errors,
        request,
        set(),
    )

    assert not translation_errors


@pytest.mark.parametrize(
    ("key", "expected_errors"),
    [
        pytest.param("version", {}, id="translated"),
        pytest.param(
            "missing",
            {
                "component.homeassistant.system_health.info.missing": (
                    "Translation not found for homeassistant: "
                    "`system_health.info.missing`. Please add to "
                    "homeassistant/components/homeassistant/strings.json"
                )
            },
            id="missing",
        ),
        pytest.param(
            "version.",
            {
                "component.homeassistant.system_health.info.version.": (
                    "Invalid system health info key for homeassistant: `version.`"
                )
            },
            id="trailing-dot",
        ),
    ],
)
async def test_check_system_health_info_translations(
    hass: HomeAssistant, key: str, expected_errors: dict[str, str]
) -> None:
    """Test system health info keys are checked for translations."""
    translation_errors: dict[str, str] = {}

    await components_conftest._check_system_health_info_translations(
        hass, "homeassistant", (key,), translation_errors, set()
    )

    assert translation_errors == expected_errors


@pytest.fixture
def mock_config_translations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mock the config translations of the test integration."""

    async def _async_get_translations(*_: Any) -> dict[str, str]:
        return {
            "component.test.config.abort.not_found": "Not found",
            "component.test.config.error.cannot_connect": "Cannot connect to {host}",
            "component.test.config.step.user.description": "Set up the device",
        }

    monkeypatch.setattr(
        components_conftest, "async_get_translations", _async_get_translations
    )


_UNUSED_URL_ERROR = (
    "Placeholder(s) `url` passed to component.test.config.step.user, "
    "but no config translation of test uses them"
)


@pytest.mark.usefixtures("mock_config_translations")
@pytest.mark.parametrize(
    ("placeholders", "exempt", "ignored", "expected_errors"),
    [
        pytest.param(
            {"host": "1.1.1.1", "url": "http://1.1.1.1"},
            frozenset(),
            [],
            {"component.test.config.step.user": _UNUSED_URL_ERROR},
            id="unused",
        ),
        pytest.param({"host": "1.1.1.1"}, frozenset(), [], {}, id="used-by-other-text"),
        pytest.param(
            {"url": "http://1.1.1.1"}, frozenset({"url"}), [], {}, id="exempt"
        ),
        pytest.param(
            {"url": "http://1.1.1.1"},
            frozenset({"name"}),
            [],
            {"component.test.config.step.user": _UNUSED_URL_ERROR},
            id="other-exempt",
        ),
        pytest.param(
            {"url": "http://1.1.1.1"},
            frozenset(),
            ["component.test.config.step.user"],
            {"component.test.config.step.user": "used"},
            id="ignored-exact",
        ),
        pytest.param(
            {"url": "http://1.1.1.1"},
            frozenset(),
            ["component.test.config."],
            {"component.test.config.": "used"},
            id="ignored-prefix",
        ),
        pytest.param(
            {"url": "http://1.1.1.1"},
            frozenset(),
            ["component.test.config.", "component.test.config.step.user"],
            {
                "component.test.config.": "unused",
                "component.test.config.step.user": "used",
            },
            id="ignored-prefix-before-exact",
        ),
        pytest.param(
            {"url": "http://1.1.1.1"},
            frozenset(),
            ["component.test.config.step.user", "component.test.config."],
            {
                "component.test.config.": "unused",
                "component.test.config.step.user": "used",
            },
            id="ignored-exact-before-prefix",
        ),
        pytest.param(
            {"host": "1.1.1.1"},
            frozenset(),
            ["component.test.config.step.user"],
            {"component.test.config.step.user": "unused"},
            id="ignored-without-error",
        ),
    ],
)
async def test_validate_unused_translation_placeholders(
    hass: HomeAssistant,
    placeholders: dict[str, str],
    exempt: frozenset[str],
    ignored: list[str],
    expected_errors: dict[str, str],
) -> None:
    """Test placeholders which no translation of the category uses are rejected."""
    translation_errors = dict.fromkeys(ignored, "unused")

    await components_conftest._validate_unused_translation_placeholders(
        hass,
        translation_errors,
        set(),
        "config",
        "test",
        "step.user",
        placeholders,
        exempt=exempt,
    )

    assert translation_errors == expected_errors


@pytest.mark.usefixtures("mock_config_translations")
@pytest.mark.parametrize(
    ("result", "key"),
    [
        pytest.param(
            {"type": FlowResultType.FORM, "step_id": "user", "data_schema": None},
            "step.user",
            id="form",
        ),
        pytest.param(
            {"type": FlowResultType.MENU, "step_id": "user"}, "step.user", id="menu"
        ),
        pytest.param(
            {"type": FlowResultType.EXTERNAL_STEP, "step_id": "user"},
            "step.user",
            id="external-step",
        ),
        pytest.param(
            {"type": FlowResultType.SHOW_PROGRESS, "progress_action": "install"},
            "progress.install",
            id="progress",
        ),
        pytest.param(
            {"type": FlowResultType.ABORT, "reason": "not_found"},
            "abort.not_found",
            id="abort",
        ),
        pytest.param(
            {"type": FlowResultType.CREATE_ENTRY, "description": None},
            "create_entry.default",
            id="create-entry",
        ),
        pytest.param(
            {"type": FlowResultType.CREATE_ENTRY, "description": "hint"},
            "create_entry.hint",
            id="create-entry-description",
        ),
    ],
)
async def test_check_flow_result_unused_placeholders(
    hass: HomeAssistant, result: dict[str, Any], key: str
) -> None:
    """Test all flow results with a description are checked."""
    flow = ConfigFlow()
    flow.hass = hass
    flow.handler = "test"
    flow.context = {"source": SOURCE_USER}
    translation_errors: dict[str, str] = {}

    await components_conftest._check_config_flow_result_translations(
        hass.config_entries.flow,
        flow,
        {**result, "description_placeholders": {"url": "http://1.1.1.1"}},
        translation_errors,
        set(),
    )

    assert translation_errors == {
        f"component.test.config.{key}": (
            f"Placeholder(s) `url` passed to component.test.config.{key}, "
            "but no config translation of test uses them"
        )
    }


@pytest.mark.parametrize(
    "ignore_missing_translations",
    # Reported as unused at teardown if the completed flow is not checked
    ["component.test.issues.restart.fix_flow.create_entry.default"],
)
async def test_completed_repair_flow_unused_placeholders(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a completed repair flow is checked although its issue is deleted."""

    class TestRepairFlow(RepairsFlow):
        """Repair flow which completes in its first step."""

        async def async_step_init(
            self, user_input: dict[str, str] | None = None
        ) -> RepairsFlowResult:
            """Complete the flow."""
            return self.async_create_entry(
                data={}, description_placeholders={"url": "http://1.1.1.1"}
            )

    async def _async_create_fix_flow(*_: Any) -> RepairsFlow:
        return TestRepairFlow()

    async def _async_get_translations(*_: Any) -> dict[str, str]:
        return {"component.test.issues.restart.title": "Restart required"}

    monkeypatch.setattr(
        components_conftest, "async_get_translations", _async_get_translations
    )
    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.repairs", Mock(async_create_fix_flow=_async_create_fix_flow)
    )
    assert await async_setup_component(hass, "test", {})
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    ir.async_create_issue(
        hass,
        "test",
        "restart",
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="restart",
    )

    result = await repairs_flow_manager(hass).async_init(
        "test", context={"issue_id": "restart"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue("test", "restart") is None


_DEVICE_AUTOMATIONS: dict[DeviceAutomationType, dict[str, str]] = {
    DeviceAutomationType.TRIGGER: {"platform": "device", "domain": "test"},
    DeviceAutomationType.CONDITION: {"condition": "device", "domain": "test"},
    DeviceAutomationType.ACTION: {"domain": "test"},
}
_DEVICE_AUTOMATION_SCHEMAS: dict[DeviceAutomationType, probatio.Schema] = {
    DeviceAutomationType.TRIGGER: DEVICE_TRIGGER_BASE_SCHEMA.extend(
        {probatio.Required("type"): str}
    ),
    DeviceAutomationType.CONDITION: cv.DEVICE_CONDITION_BASE_SCHEMA.extend(
        {probatio.Required("type"): str}
    ),
    DeviceAutomationType.ACTION: cv.DEVICE_ACTION_BASE_SCHEMA.extend(
        {probatio.Required("type"): str}
    ),
}
# Converts enabled, and rejects the converted value
_ENABLED_SCHEMA = probatio.Schema(
    {probatio.Optional("enabled"): probatio.Any(cv.boolean, cv.template)},
    extra=probatio.ALLOW_EXTRA,
)
_OPTION_REQUIRED_SCHEMA = _ENABLED_SCHEMA.extend({probatio.Required("option"): str})


def _validate_once(
    schema: probatio.Schema,
) -> Callable[[HomeAssistant, ConfigType], Coroutine[Any, Any, ConfigType]]:
    """Return a dynamic validator which validates the config once."""

    async def _async_validate(hass: HomeAssistant, config: ConfigType) -> ConfigType:
        return schema(config)

    return _async_validate


def _validate_twice(
    schema: probatio.Schema,
) -> Callable[[HomeAssistant, ConfigType], Coroutine[Any, Any, ConfigType]]:
    """Return a dynamic validator which validates the validated config again."""

    async def _async_validate(hass: HomeAssistant, config: ConfigType) -> ConfigType:
        return schema(schema(config))

    return _async_validate


async def _async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a trigger."""
    return lambda: None


async def _async_validate_and_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a trigger, validating the validated config again."""
    _DEVICE_AUTOMATION_SCHEMAS[DeviceAutomationType.TRIGGER](config)
    return lambda: None


@pytest.fixture
def device_id(hass: HomeAssistant, device_registry: dr.DeviceRegistry) -> str:
    """Return the ID of a device of the loaded test integration."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    hass.config.components.add("test")
    return device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device")},
    ).id


_ANY_SCHEMA = probatio.Schema({}, extra=probatio.ALLOW_EXTRA)
_NARROW_SCHEMA = probatio.Schema(
    {probatio.Required("type"): "static"}, extra=probatio.ALLOW_EXTRA
)


@pytest.fixture
def device_automation_config(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> ConfigType:
    """Return a device automation config for a device of the test integration."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device")},
    )
    hass.config.components.add("test")
    return {"device_id": device_entry.id, "domain": "test", "type": "dynamic"}


def _mock_device_automation_platform(
    hass: HomeAssistant,
    automation_type: DeviceAutomationType,
    schema: probatio.Schema,
    async_validate: Callable[
        [HomeAssistant, ConfigType], Coroutine[Any, Any, ConfigType]
    ],
    async_attach_trigger: Callable[..., Coroutine[Any, Any, CALLBACK_TYPE]],
) -> None:
    """Mock a device automation platform which lists one automation."""

    async def _async_get_automations(
        hass: HomeAssistant, device_id: str
    ) -> list[dict[str, str]]:
        return [
            {
                **_DEVICE_AUTOMATIONS[automation_type],
                "device_id": device_id,
                "type": "test",
            }
        ]

    details = automation_type.value
    platform = ModuleType(f"homeassistant.components.test.{details.section}")
    setattr(platform, details.get_automations_func, _async_get_automations)
    setattr(
        platform, device_automation_helpers.STATIC_VALIDATOR[automation_type], schema
    )
    setattr(
        platform,
        device_automation_helpers.DYNAMIC_VALIDATOR[automation_type],
        async_validate,
    )
    # Only used by device triggers
    platform.async_attach_trigger = async_attach_trigger  # type: ignore[attr-defined]
    mock_platform(hass, f"test.{details.section}", platform)


def _mock_static_schema_platform(
    hass: HomeAssistant,
    automation_type: DeviceAutomationType,
    static_schema: probatio.Schema,
    dynamic_schema: probatio.Schema,
) -> None:
    """Mock a device automation platform with a static and a dynamic validator."""

    async def _async_validate(hass: HomeAssistant, config: ConfigType) -> ConfigType:
        return dynamic_schema(config)

    platform_name = automation_type.value.section
    platform = ModuleType(f"homeassistant.components.test.{platform_name}")
    setattr(
        platform,
        device_automation_helpers.STATIC_VALIDATOR[automation_type],
        static_schema,
    )
    setattr(
        platform,
        device_automation_helpers.DYNAMIC_VALIDATOR[automation_type],
        _async_validate,
    )
    mock_platform(hass, f"test.{platform_name}", platform)


@pytest.mark.parametrize(
    "automation_type",
    [
        pytest.param(DeviceAutomationType.TRIGGER, id="trigger"),
        pytest.param(DeviceAutomationType.CONDITION, id="condition"),
        pytest.param(DeviceAutomationType.ACTION, id="action"),
    ],
)
async def test_check_device_automation_base_keys_kept(
    hass: HomeAssistant,
    check_device_automation_base_keys: list[str],
    device_id: str,
    automation_type: DeviceAutomationType,
) -> None:
    """Test a platform which validates a config once."""
    schema = _DEVICE_AUTOMATION_SCHEMAS[automation_type]
    _mock_device_automation_platform(
        hass, automation_type, schema, _validate_once(schema), _async_attach_trigger
    )

    automations = await async_get_device_automations(hass, automation_type, device_id)

    # The listed automations are returned as listed, without the base keys
    assert automations == [
        {
            **_DEVICE_AUTOMATIONS[automation_type],
            "device_id": device_id,
            "type": "test",
            "metadata": {},
        }
    ]
    assert check_device_automation_base_keys == []


@pytest.mark.parametrize(
    ("automation_type", "schema", "validator", "async_attach_trigger", "error"),
    [
        pytest.param(
            DeviceAutomationType.TRIGGER,
            _DEVICE_AUTOMATION_SCHEMAS[DeviceAutomationType.TRIGGER],
            _validate_twice,
            _async_attach_trigger,
            "MultipleInvalid: invalid boolean value "
            "Template<template=({{ true }}) renders=0> at '[0].enabled'",
            id="trigger_validated_twice",
        ),
        pytest.param(
            DeviceAutomationType.TRIGGER,
            _DEVICE_AUTOMATION_SCHEMAS[DeviceAutomationType.TRIGGER],
            _validate_once,
            _async_validate_and_attach_trigger,
            "Error setting up trigger: invalid boolean value "
            "Template<template=({{ true }}) renders=1> at 'enabled'",
            id="trigger_validated_at_attach",
        ),
        pytest.param(
            DeviceAutomationType.CONDITION,
            _ENABLED_SCHEMA,
            _validate_twice,
            _async_attach_trigger,
            "MultipleInvalid: invalid boolean value "
            "Template<template=({{ true }}) renders=0> at '[0].enabled'",
            id="condition_validated_twice",
        ),
        pytest.param(
            DeviceAutomationType.ACTION,
            _ENABLED_SCHEMA,
            _validate_twice,
            _async_attach_trigger,
            "MultipleInvalid: invalid boolean value "
            "Template<template=({{ true }}) renders=0> at '[0].enabled'",
            id="action_validated_twice",
        ),
    ],
)
async def test_check_device_automation_base_keys_violated(
    hass: HomeAssistant,
    check_device_automation_base_keys: list[str],
    device_id: str,
    automation_type: DeviceAutomationType,
    schema: probatio.Schema,
    validator: Callable[
        [probatio.Schema],
        Callable[[HomeAssistant, ConfigType], Coroutine[Any, Any, ConfigType]],
    ],
    async_attach_trigger: Callable[..., Coroutine[Any, Any, CALLBACK_TYPE]],
    error: str,
) -> None:
    """Test a platform which validates a validated config again."""
    _mock_device_automation_platform(
        hass, automation_type, schema, validator(schema), async_attach_trigger
    )

    automations = await async_get_device_automations(hass, automation_type, device_id)

    base_keys = components_conftest._DEVICE_AUTOMATION_BASE_KEYS[automation_type]
    assert check_device_automation_base_keys == [
        f"test.{automation_type.value.section} lists {automations[0]}, which works "
        f"as listed, but not with the base keys {base_keys} added: {error}. "
        "Validate a config only once: validation converts the base keys, and "
        "rejects the converted values"
    ]
    # Prevent the fixture from failing this test
    check_device_automation_base_keys.clear()


@pytest.mark.parametrize(
    "automation_type",
    [
        pytest.param(DeviceAutomationType.TRIGGER, id="trigger"),
        pytest.param(DeviceAutomationType.CONDITION, id="condition"),
        pytest.param(DeviceAutomationType.ACTION, id="action"),
    ],
)
async def test_check_device_automation_static_schema_kept(
    hass: HomeAssistant,
    check_device_automation_static_schema: list[str],
    device_automation_config: ConfigType,
    automation_type: DeviceAutomationType,
) -> None:
    """Test a static schema which accepts what the dynamic validator accepts."""
    _mock_static_schema_platform(hass, automation_type, _ANY_SCHEMA, _ANY_SCHEMA)

    await device_automation_helpers.async_validate_device_automation_config(
        hass, device_automation_config, _ANY_SCHEMA, automation_type
    )

    assert check_device_automation_static_schema == []


@pytest.mark.parametrize(
    ("automation_type", "expected_violation"),
    [
        pytest.param(
            DeviceAutomationType.TRIGGER,
            "TRIGGER_SCHEMA of homeassistant.components.test.device_trigger rejects "
            "a config which async_validate_trigger_config accepts: ",
            id="trigger",
        ),
        pytest.param(
            DeviceAutomationType.CONDITION,
            "CONDITION_SCHEMA of homeassistant.components.test.device_condition "
            "rejects a config which async_validate_condition_config accepts: ",
            id="condition",
        ),
        pytest.param(
            DeviceAutomationType.ACTION,
            "ACTION_SCHEMA of homeassistant.components.test.device_action rejects "
            "a config which async_validate_action_config accepts: ",
            id="action",
        ),
    ],
)
async def test_check_device_automation_static_schema_violated(
    hass: HomeAssistant,
    check_device_automation_static_schema: list[str],
    device_automation_config: ConfigType,
    automation_type: DeviceAutomationType,
    expected_violation: str,
) -> None:
    """Test a static schema which rejects what the dynamic validator accepts."""
    _mock_static_schema_platform(hass, automation_type, _NARROW_SCHEMA, _ANY_SCHEMA)

    await device_automation_helpers.async_validate_device_automation_config(
        hass, device_automation_config, _ANY_SCHEMA, automation_type
    )

    assert check_device_automation_static_schema == [
        f"{expected_violation}{device_automation_config}: not a valid value at "
        "'type'. The static schema must accept every config the dynamic validator "
        "accepts"
    ]
    # Prevent the fixture from failing this test
    check_device_automation_static_schema.clear()


@pytest.mark.parametrize(
    "automation_type",
    [
        pytest.param(DeviceAutomationType.TRIGGER, id="trigger"),
        pytest.param(DeviceAutomationType.CONDITION, id="condition"),
        pytest.param(DeviceAutomationType.ACTION, id="action"),
    ],
)
async def test_check_device_automation_base_keys_not_valid_as_listed(
    hass: HomeAssistant,
    check_device_automation_base_keys: list[str],
    device_id: str,
    automation_type: DeviceAutomationType,
) -> None:
    """Test a listed automation which is not valid without extra fields."""
    _mock_device_automation_platform(
        hass,
        automation_type,
        _OPTION_REQUIRED_SCHEMA,
        _validate_twice(_OPTION_REQUIRED_SCHEMA),
        _async_attach_trigger,
    )

    await async_get_device_automations(hass, automation_type, device_id)

    assert check_device_automation_base_keys == []


@pytest.mark.parametrize(
    "automation_type",
    [
        pytest.param(DeviceAutomationType.TRIGGER, id="trigger"),
        pytest.param(DeviceAutomationType.CONDITION, id="condition"),
        pytest.param(DeviceAutomationType.ACTION, id="action"),
    ],
)
async def test_check_device_automation_static_schema_rejected_config(
    hass: HomeAssistant,
    check_device_automation_static_schema: list[str],
    device_automation_config: ConfigType,
    automation_type: DeviceAutomationType,
) -> None:
    """Test a config which both the static schema and the dynamic validator reject."""
    _mock_static_schema_platform(hass, automation_type, _NARROW_SCHEMA, _NARROW_SCHEMA)

    with pytest.raises(probatio.Invalid):
        await device_automation_helpers.async_validate_device_automation_config(
            hass, device_automation_config, _ANY_SCHEMA, automation_type
        )

    assert check_device_automation_static_schema == []
