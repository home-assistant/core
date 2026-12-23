"""Explicit domain selection and isolation from local integration setup."""

import asyncio
from collections.abc import Generator
import sys
from time import monotonic
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant import bootstrap
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
    async_get_device_automation_platform,
)
from homeassistant.components.sandbox._proto import sandbox_pb2 as pb
from homeassistant.components.sandbox.const import DATA_SANDBOX
from homeassistant.components.sandbox.manager import SandboxManager
from homeassistant.components.sandbox.proxy_flow import SandboxFlowProxy
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntries,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowContext,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import DATA_SANDBOX_TRANSLATION_PROVIDERS
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component


@pytest.fixture
def sandbox_manager() -> Generator[MagicMock]:
    """Use a worker channel without importing or executing the integration locally."""
    manager = MagicMock(spec=SandboxManager)
    manager.shutdown_grace = 5.0
    manager.get.return_value = None
    channel = AsyncMock()
    channel.call.return_value = pb.EntrySetupResult(ok=True)
    manager.ensure_started.return_value = SimpleNamespace(channel=channel)
    with patch("homeassistant.components.sandbox.SandboxManager", return_value=manager):
        yield manager


@pytest.mark.parametrize(
    "config", [{}, {"sandbox": {}}, {"sandbox": {"integrations": []}}]
)
async def test_empty_selection_is_inactive(
    hass: HomeAssistant, sandbox_manager: MagicMock, config: ConfigType
) -> None:
    """Loading sandbox without selected domains leaves routing and providers inactive."""
    with patch("homeassistant.bootstrap.DEFAULT_INTEGRATIONS", set()):
        await bootstrap._async_set_up_integrations(hass, config, monotonic())
    assert hass.config_entries.router is None
    assert DATA_SANDBOX not in hass.data
    assert DATA_SANDBOX_TRANSLATION_PROVIDERS not in hass.data
    sandbox_manager.ensure_started.assert_not_called()


@pytest.mark.parametrize("yaml", [{}, {"selected": {"yaml_only": {}}}])
@pytest.mark.parametrize("setup_name", ["async_setup", "setup"])
async def test_selected_domain_never_sets_up_locally(
    hass: HomeAssistant,
    sandbox_manager: MagicMock,
    yaml: ConfigType,
    setup_name: str,
) -> None:
    """Both setup paths are blocked, including YAML, while config entries run remotely."""
    local_setup = Mock(return_value=True)
    local_entry_setup = AsyncMock(return_value=None)
    mock_integration(
        hass,
        MockModule(
            "selected", **{setup_name: local_setup}, async_setup_entry=local_entry_setup
        ),
    )
    entry = MockConfigEntry(domain="selected")
    entry.add_to_hass(hass)
    config = {"sandbox": {"integrations": ["selected"]}, **yaml}
    assert await async_setup_component(hass, "sandbox", config)
    assert await async_setup_component(hass, "selected", config)
    assert entry.state is ConfigEntryState.LOADED
    sandbox_manager.ensure_started.assert_awaited_once_with("built-in")
    local_setup.assert_not_called()
    local_entry_setup.assert_not_called()


async def test_selected_yaml_without_entries_does_not_start_worker(
    hass: HomeAssistant, sandbox_manager: MagicMock
) -> None:
    """YAML alone cannot start a selected integration anywhere."""
    local_setup = AsyncMock(return_value=True)
    mock_integration(hass, MockModule("selected", async_setup=local_setup))
    config = {"sandbox": {"integrations": ["selected"]}, "selected": {"yaml_only": {}}}
    assert await async_setup_component(hass, "sandbox", config)
    assert await async_setup_component(hass, "selected", config)
    local_setup.assert_not_called()
    sandbox_manager.ensure_started.assert_not_called()


async def test_unselected_domain_runs_locally(
    hass: HomeAssistant, sandbox_manager: MagicMock
) -> None:
    """Enabling sandbox does not intercept another domain's YAML or config entries."""
    local_setup = AsyncMock(return_value=True)
    local_entry_setup = AsyncMock(return_value=None)
    mock_integration(
        hass,
        MockModule(
            "unselected",
            async_setup=local_setup,
            async_setup_entry=local_entry_setup,
            async_unload_entry=AsyncMock(return_value=None),
        ),
    )
    entry = MockConfigEntry(domain="unselected")
    entry.add_to_hass(hass)
    config = {"sandbox": {"integrations": ["selected"]}, "unselected": {}}
    assert await async_setup_component(hass, "sandbox", config)
    mock_platform(hass, "unselected.config_flow", None)
    with mock_config_flow("unselected", ConfigFlow):
        assert await async_setup_component(hass, "unselected", config)
    local_setup.assert_awaited_once()
    local_entry_setup.assert_awaited_once_with(hass, entry)
    sandbox_manager.ensure_started.assert_not_called()


async def test_unsupported_selection_stays_on_main(
    hass: HomeAssistant,
    sandbox_manager: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A selected domain that cannot run in a worker runs locally with a warning."""
    mock_integration(hass, MockModule("supported"))
    mock_integration(
        hass, MockModule("oauth", dependencies=["application_credentials"])
    )
    config = {"sandbox": {"integrations": ["supported", "oauth"]}}
    assert await async_setup_component(hass, "sandbox", config)
    router = hass.config_entries.router
    assert router is not None
    context = ConfigFlowContext(source=SOURCE_USER)
    assert isinstance(
        await router.async_create_flow("supported", context=context, data=None),
        SandboxFlowProxy,
    )
    assert await router.async_create_flow("oauth", context=context, data=None) is None
    assert "it depends on application_credentials" in caplog.text
    assert "Integration supported" not in caplog.text


@pytest.mark.parametrize(
    "selected",
    [
        pytest.param([], id="no-router"),
        pytest.param(["other"], id="other-domain-selected"),
    ],
)
async def test_entry_of_deselected_domain_refuses_setup(
    hass: HomeAssistant, sandbox_manager: MagicMock, selected: list[str]
) -> None:
    """An entry with data in the sandbox does not silently start without it."""
    local_entry_setup = AsyncMock(return_value=None)
    mock_integration(hass, MockModule("other"))
    mock_integration(
        hass, MockModule("deselected", async_setup_entry=local_entry_setup)
    )
    entry = MockConfigEntry(domain="deselected", sandbox="built-in")
    entry.add_to_hass(hass)
    config = {"sandbox": {"integrations": selected}}
    assert await async_setup_component(hass, "sandbox", config)
    # The startup path sets up the component, the UI path sets up the entry.
    assert await async_setup_component(hass, "deselected", config)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "belongs to the sandbox" in entry.reason
    local_entry_setup.assert_not_called()
    sandbox_manager.ensure_started.assert_not_called()
    assert await hass.config_entries.async_remove(entry.entry_id) == {
        "require_restart": False
    }


@pytest.mark.parametrize(
    ("start_error", "setup_result"),
    [
        pytest.param(
            RuntimeError("Worker failed"), pb.EntrySetupResult(ok=True), id="start"
        ),
        pytest.param(
            None, pb.EntrySetupResult(ok=False, reason="Setup failed"), id="setup"
        ),
    ],
)
async def test_remote_failure_does_not_fall_back_to_local(
    hass: HomeAssistant,
    sandbox_manager: MagicMock,
    start_error: Exception | None,
    setup_result: pb.EntrySetupResult,
) -> None:
    """A selected entry stays in error when its worker cannot set it up."""
    local_setup = AsyncMock(return_value=True)
    local_entry_setup = AsyncMock(return_value=None)
    mock_integration(
        hass,
        MockModule(
            "selected", async_setup=local_setup, async_setup_entry=local_entry_setup
        ),
    )
    entry = MockConfigEntry(domain="selected")
    entry.add_to_hass(hass)
    config = {"sandbox": {"integrations": ["selected"]}, "selected": {}}
    assert await async_setup_component(hass, "sandbox", config)
    sandbox_manager.ensure_started.side_effect = start_error
    sandbox_manager.ensure_started.return_value.channel.call.return_value = setup_result
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    local_setup.assert_not_called()
    local_entry_setup.assert_not_called()


async def test_bootstrap_installs_routing_before_selected_domain(
    hass: HomeAssistant, sandbox_manager: MagicMock
) -> None:
    """Normal startup blocks local setup even before any entry has a placement tag."""
    local_setup = AsyncMock(return_value=True)
    local_entry_setup = AsyncMock(return_value=None)
    mock_integration(
        hass,
        MockModule(
            "selected", async_setup=local_setup, async_setup_entry=local_entry_setup
        ),
    )
    entry = MockConfigEntry(domain="selected")
    entry.add_to_hass(hass)
    with patch("homeassistant.bootstrap.DEFAULT_INTEGRATIONS", set()):
        await bootstrap._async_set_up_integrations(
            hass,
            {"sandbox": {"integrations": ["selected"]}, "selected": {}},
            monotonic(),
        )
    assert entry.state is ConfigEntryState.LOADED
    local_setup.assert_not_called()
    local_entry_setup.assert_not_called()
    sandbox_manager.ensure_started.assert_awaited_once_with("built-in")


async def test_new_selected_entry_can_register_own_domain_proxy(
    hass: HomeAssistant, sandbox_manager: MagicMock
) -> None:
    """A proxy can request its domain during entry setup without recursively setting it up."""
    local_setup = AsyncMock(return_value=True)
    mock_integration(hass, MockModule("selected", async_setup=local_setup))
    entry = MockConfigEntry(domain="selected", sandbox="built-in")
    entry.add_to_hass(hass)
    config = {"sandbox": {"integrations": ["selected"]}}
    assert await async_setup_component(hass, "sandbox", config)

    async def setup_with_proxy_registration(
        message: str, payload: pb.EntrySetup
    ) -> pb.EntrySetupResult:
        assert await async_setup_component(hass, "selected", {})
        return pb.EntrySetupResult(ok=True)

    sandbox_manager.ensure_started.return_value.channel.call.side_effect = (
        setup_with_proxy_registration
    )
    assert await asyncio.wait_for(hass.config_entries.async_setup(entry.entry_id), 1)
    assert entry.state is ConfigEntryState.LOADED
    local_setup.assert_not_called()


@pytest.mark.parametrize("load_registries", [False])
async def test_opt_in_precedes_early_bootstrap_integrations(
    hass: HomeAssistant, sandbox_manager: MagicMock
) -> None:
    """Even an integration scheduled in the earliest bootstrap phase stays remote."""
    local_setup = AsyncMock(return_value=True)
    mock_integration(hass, MockModule("selected", async_setup=local_setup))
    with (
        patch("homeassistant.bootstrap.DEFAULT_INTEGRATIONS", set()),
        patch(
            "homeassistant.bootstrap.CORE_INTEGRATIONS",
            {"homeassistant", "persistent_notification", "selected"},
        ),
    ):
        assert (
            await bootstrap.async_from_config_dict(
                {"sandbox": {"integrations": ["selected"]}, "selected": {}}, hass
            )
            is hass
        )
    local_setup.assert_not_called()
    sandbox_manager.ensure_started.assert_not_called()


async def test_domain_can_be_selected_twice(
    hass: HomeAssistant, sandbox_manager: MagicMock
) -> None:
    """A repeated domain does not block setup while its integration is looked up."""
    async with asyncio.timeout(5):
        assert await async_setup_component(
            hass, "sandbox", {"sandbox": {"integrations": ["random", "random"]}}
        )
    assert hass.config_entries.router is not None


async def test_placement_is_saved_before_worker_setup(
    hass: HomeAssistant, hass_storage: dict[str, Any], sandbox_manager: MagicMock
) -> None:
    """A worker cannot write data before its entry is known to be in the sandbox."""
    mock_integration(hass, MockModule("selected"))
    entry = MockConfigEntry(domain="selected")
    entry.add_to_hass(hass)
    assert await async_setup_component(
        hass, "sandbox", {"sandbox": {"integrations": ["selected"]}}
    )
    placements = []

    async def setup_after_restart(
        message: str, payload: pb.EntrySetup
    ) -> pb.EntrySetupResult:
        restarted = ConfigEntries(hass, {})
        await restarted.async_initialize()
        placements.extend(item.sandbox for item in restarted.async_entries())
        return pb.EntrySetupResult(ok=True)

    sandbox_manager.ensure_started.return_value.channel.call.side_effect = (
        setup_after_restart
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert placements == ["built-in"]


@pytest.mark.parametrize("diagnostics_first", [True, False])
@pytest.mark.parametrize("setup_ok", [True, False])
async def test_host_never_imports_selected_integration(
    hass: HomeAssistant,
    sandbox_manager: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    diagnostics_first: bool,
    setup_ok: bool,
) -> None:
    """Features that look for platforms do not import the integration on the host."""
    package = "homeassistant.components.airgradient"
    for name in [name for name in sys.modules if name.startswith(package)]:
        monkeypatch.delitem(sys.modules, name)
    config = {"sandbox": {"integrations": ["airgradient"]}}
    order = ["diagnostics", "airgradient"]
    order.sort(reverse=diagnostics_first)
    sandbox_manager.ensure_started.return_value.channel.call.return_value = (
        pb.EntrySetupResult(ok=setup_ok)
    )
    MockConfigEntry(domain="airgradient").add_to_hass(hass)
    assert await async_setup_component(hass, "sandbox", config)
    for domain in order:
        assert await async_setup_component(hass, domain, config)
    await hass.async_block_till_done()
    with pytest.raises(InvalidDeviceAutomationConfig):
        await async_get_device_automation_platform(
            hass, "airgradient", DeviceAutomationType.TRIGGER
        )
    assert not [name for name in sys.modules if name.startswith(package)]
