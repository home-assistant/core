"""Tests for repairs model.py."""

from collections.abc import Generator
from contextlib import contextmanager
from types import FrameType
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    AsyncMock,
    Mock,
    MockConfigEntry,
    MockModule,
    async_setup_component,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant.components.repairs import (
    DOMAIN,
    ConfirmRepairFlow,
    FlowType,
    RepairsFlow,
    RepairsFlowResult,
    repairs_flow_manager,
)
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowError, FlowResultType
from homeassistant.helpers.frame import IntegrationFrame
import homeassistant.helpers.issue_registry as ir

from .common import MockFixFlowNextFlowRepairsFlow


@pytest.fixture(autouse=True)
async def mock_repairs_integration(hass: HomeAssistant) -> None:
    """Mock a repairs integration."""
    hass.config.components.add("fake_integration")

    def async_create_fix_flow(
        hass: HomeAssistant,
        issue_id: str,
        data: dict[str, str | int | float | None] | None,
    ) -> RepairsFlow:
        if issue_id == "context_issue":
            return MockFixFlowContext()
        if issue_id in ("repairs_flow_issue", "repairs_flow_issue_fail"):
            return MockFixFlowNextFlowRepairsFlow()
        if issue_id == "issue_1":
            return ConfirmRepairFlow()
        return MockFixFlowNextFlow()

    mock_platform(
        hass,
        "fake_integration.repairs",
        Mock(async_create_fix_flow=AsyncMock(wraps=async_create_fix_flow)),
    )


class MockFixFlowContext(RepairsFlow):
    """Mock for context deprecation tests."""

    def __init__(self) -> None:
        """Initialize a MockFlowFixContext."""
        # Test issue_id setter and deprecation warning
        with patch(
            "homeassistant.helpers.frame.get_integration_frame"
        ) as mock_integration_frame:
            mock_code = MagicMock()
            mock_code.co_filename = (
                "homeassistant/components/fake_integration/repairs.py"
            )
            mock_frame = MagicMock(spec=FrameType)
            mock_frame.f_code = mock_code
            mock_frame.f_lineno = 99
            mock_integration_frame.return_value = IntegrationFrame(
                custom_integration=False,
                integration="fake_integration",
                module="repairs",
                relative_filename="repairs.py",
                frame=mock_frame,
            )
            self.issue_id = "fake_issue"
        assert self.issue_id == "fake_issue"

    async def async_step_init(self, user_input: dict | None) -> RepairsFlowResult:
        """First step in mock flow."""
        return self.async_show_form(step_id="init")


@contextmanager
def mock_core_config_flow() -> Generator[None]:
    """Mock a config flow."""

    class CompConfigSubentryFlowHandler(ConfigSubentryFlow):
        """Config subentry flow."""

        async def async_step_reconfigure(self, user_input=None) -> SubentryFlowResult:
            return self.async_show_form(step_id="reconfigure")

    class CompOptionsFlowHandler(OptionsFlow):
        """Options flow."""

        async def async_step_init(self, user_input=None):
            return self.async_show_form(step_id="init")

    class CompConfigFlow(ConfigFlow):
        """Config flow with options and subentries flow."""

        async def async_step_user(self, user_input=None):
            return self.async_show_form(step_id="user")

        async def async_step_reconfigure(self, user_input=None):
            return self.async_show_form(step_id="reconfigure")

        @classmethod
        @callback
        def async_get_supported_subentry_types(
            cls, config_entry
        ) -> dict[str, type[ConfigSubentryFlow]]:
            return {"fake_subentry": CompConfigSubentryFlowHandler}

        @staticmethod
        @callback
        def async_get_options_flow(config_entry) -> CompOptionsFlowHandler:
            return CompOptionsFlowHandler()

    with mock_config_flow("comp", CompConfigFlow):
        yield


class MockFixFlowNextFlow(RepairsFlow):
    """Mock flow fix supporting `next_flow`."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""

        mock_integration(self.hass, MockModule("comp"))
        mock_platform(self.hass, "comp.config_flow", None)

        entries = self.hass.config_entries.async_entries("comp")
        assert len(entries) == 1
        mock_entry: MockConfigEntry = entries[0]

        with mock_core_config_flow():
            if self.issue_id == FlowType.OPTIONS_FLOW:
                next_flow = await self.hass.config_entries.options.async_init(
                    mock_entry.entry_id
                )
                return self.async_create_entry(
                    next_flow=(FlowType.OPTIONS_FLOW, next_flow["flow_id"]), data={}
                )
            assert len(mock_entry.subentries) == 1
            next_flow = await self.hass.config_entries.subentries.async_init(
                (mock_entry.entry_id, "fake_subentry"),
                context={
                    "entry_id": mock_entry.entry_id,
                    "subentry_id": list(mock_entry.subentries.keys())[0],
                    "source": SOURCE_RECONFIGURE,
                },
            )
            return self.async_create_entry(
                next_flow=(FlowType.CONFIG_SUBENTRIES_FLOW, next_flow["flow_id"]),
                data={},
            )


@pytest.mark.parametrize(
    ("flow_type", "ignore_translations_for_mock_domains"),
    [
        (FlowType.OPTIONS_FLOW, ["fake_integration"]),
        (FlowType.CONFIG_SUBENTRIES_FLOW, ["fake_integration"]),
    ],
)
async def test_fix_issue_next_flow(hass: HomeAssistant, flow_type: FlowType) -> None:
    """Test that that a repair flow can refer to an options/subentries flow."""
    assert await async_setup_component(hass, DOMAIN, {})

    mock_entry = MockConfigEntry(
        domain="comp",
        data={},
        subentries_data=[
            {
                "unique_id": "test_1",
                "title": "test 1",
                "subentry_type": "fake_subentry",
                "data": {},
            }
        ],
    )
    mock_entry.add_to_hass(hass)

    ir.async_create_issue(
        hass,
        issue_id=flow_type,
        domain="fake_integration",
        is_fixable=True,
        severity="error",
        translation_key="fake_key",
    )

    repairs = repairs_flow_manager(hass)

    flow = await repairs.async_init(
        "fake_integration", context={"issue_id": str(flow_type)}
    )

    next_flow_type, _ = flow["next_flow"]

    assert next_flow_type is flow_type
    assert mock_entry == flow["result"]


@pytest.mark.parametrize(
    ("ignore_translations_for_mock_domains"),
    [
        ["fake_integration"],
    ],
)
async def test_fix_issue_next_flow_missing_issue(hass: HomeAssistant) -> None:
    """Test repairs flow error handling of issue removal after flow start."""
    assert await async_setup_component(hass, DOMAIN, {})

    repairs_issue = {
        "domain": "fake_integration",
        "issue_id": "repairs_flow_issue",
        "severity": ir.IssueSeverity.ERROR,
        "translation_key": "fake_key",
        "is_fixable": True,
    }
    issue_1 = {
        "domain": "fake_integration",
        "issue_id": "issue_1",
        "severity": ir.IssueSeverity.ERROR,
        "translation_key": "fake_key",
        "is_fixable": True,
    }

    ir.async_create_issue(
        hass, **repairs_issue | {"issue_id": "repairs_flow_issue_fail"}
    )
    ir.async_create_issue(hass, **issue_1)

    flow_mgr = repairs_flow_manager(hass)
    result = await flow_mgr.async_init(
        "fake_integration", context={"issue_id": "repairs_flow_issue_fail"}
    )

    assert result["type"] == FlowResultType.FORM
    with pytest.raises(FlowError) as exc:
        await flow_mgr.async_configure(result["flow_id"], {"remove_issue": True})
    assert str(exc.value) == "issue issue_1 does not exist"
    flow_mgr.async_abort(result["flow_id"])

    ir.async_create_issue(hass, **repairs_issue)
    ir.async_create_issue(hass, **issue_1)
    issue = ir.async_get(hass).async_get_issue("fake_integration", "issue_1")
    assert issue
    result = await flow_mgr.async_init(
        "fake_integration", context={"issue_id": "repairs_flow_issue"}
    )
    result = await flow_mgr.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["next_flow"]
    assert result["result"].issue_id == "issue_1"


@pytest.mark.parametrize(
    ("ignore_translations_for_mock_domains"),
    [
        ["fake_integration"],
    ],
)
async def test_issue_id_setter_getter_deprecation(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test RepairFlow issue_id getter/setter with switch to context."""

    assert await async_setup_component(hass, DOMAIN, {})

    ir.async_create_issue(
        hass,
        issue_id="context_issue",
        domain="fake_integration",
        is_fixable=True,
        severity="error",
        translation_key="fake_key",
    )

    repairs = repairs_flow_manager(hass)

    result = await repairs.async_init(
        "fake_integration", context={"issue_id": "context_issue"}
    )
    assert any(
        "Detected that integration 'fake_integration' sets `issue_id` directly in a "
        "`RepairsFlow` which is unnecessary" in msg
        for msg in caplog.messages
    )

    assert result["type"] == "form"
    result = repairs.async_get(result["flow_id"])
    assert result["context"] == {"issue_id": "context_issue"}
