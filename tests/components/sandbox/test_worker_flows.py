"""Flows that cross the process boundary, with real workers."""

import asyncio
from collections.abc import Callable

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import (
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant, ServiceResponse
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        from homeassistant.exceptions import ConfigEntryAuthFailed
        from homeassistant.helpers import discovery_flow

        async def async_setup_entry(hass, entry):
            if entry.data["token"] == "expired":
                raise ConfigEntryAuthFailed("Token expired")
            hass.states.async_set("worker_test.token", entry.data["token"])

            async def expire(call):
                entry.async_start_reauth(hass)

            async def discover(call):
                discovery_flow.async_create_flow(
                    hass,
                    call.data["domain"],
                    context={"source": "integration_discovery"},
                    data={"serial": 7},
                )

            hass.services.async_register("worker_test", "expire", expire)
            hass.services.async_register("worker_test", "discover", discover)

        async def async_unload_entry(hass, entry):
            hass.services.async_remove("worker_test", "expire")
            hass.services.async_remove("worker_test", "discover")
    """,
    "config_flow.py": """
        import probatio

        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            async def async_step_reauth(self, entry_data):
                return await self.async_step_reauth_confirm()

            async def async_step_reauth_confirm(self, user_input=None):
                if user_input is not None:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(), data_updates=user_input
                    )
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=probatio.Schema({probatio.Required("token"): str}),
                )

            async def async_step_integration_discovery(self, discovery_info):
                await self.async_set_unique_id(str(discovery_info["serial"]))
                return await self.async_step_confirm()

            async def async_step_confirm(self, user_input=None):
                return self.async_show_form(step_id="confirm")
    """,
}


async def _wait_for(condition: Callable[[], object]) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.02)


async def _wait_for_flow(hass: HomeAssistant) -> ConfigFlowResult:
    await _wait_for(
        lambda: hass.config_entries.flow.async_progress_by_handler(WORKER_DOMAIN)
    )
    flows = hass.config_entries.flow.async_progress_by_handler(WORKER_DOMAIN)
    assert len(flows) == 1
    return flows[0]


async def test_failed_auth_at_setup_starts_reauth(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, start_worker: StartWorker
) -> None:
    """Expired credentials ask the user to sign in, which repairs the entry."""
    await start_worker(FILES)
    entry = MockConfigEntry(
        domain=WORKER_DOMAIN, data={CONF_TOKEN: "expired", "host": "example"}
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == "Token expired"

    flow = await _wait_for_flow(hass)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["context"]["entry_id"] == entry.entry_id
    issue_id = f"config_entry_reauth_{WORKER_DOMAIN}_{entry.entry_id}"
    assert issue_registry.async_get_issue("homeassistant", issue_id) is not None

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_TOKEN: "fresh"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await _wait_for(lambda: entry.state is ConfigEntryState.LOADED)
    assert entry.data == {CONF_TOKEN: "fresh", "host": "example"}


async def test_reauth_survives_setup_attempt(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A setup attempt that fails while the flow is open does not break the flow."""
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, data={CONF_TOKEN: "expired"})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    flow = await _wait_for_flow(hass)

    async with entry.setup_lock:
        await entry.async_setup(hass)
    assert entry.state is ConfigEntryState.SETUP_ERROR

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_TOKEN: "fresh"}
    )
    assert result["reason"] == "reauth_successful"
    await _wait_for(lambda: entry.state is ConfigEntryState.LOADED)


async def test_running_integration_starts_flows(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """Reauth and discovery that start after setup reach the host once."""
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, data={CONF_TOKEN: "valid"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for(lambda: hass.services.has_service(WORKER_DOMAIN, "discover"))

    for _ in range(2):
        await hass.services.async_call(WORKER_DOMAIN, "expire", blocking=True)
        flow = await _wait_for_flow(hass)
        assert flow["context"]["source"] == SOURCE_REAUTH
    hass.config_entries.flow.async_abort(flow["flow_id"])

    # A worker may not start flows for integrations it does not run.
    await hass.services.async_call(
        WORKER_DOMAIN, "discover", {"domain": "hue"}, blocking=True
    )
    await hass.services.async_call(
        WORKER_DOMAIN, "discover", {"domain": WORKER_DOMAIN}, blocking=True
    )
    flow = await _wait_for_flow(hass)
    assert flow["context"]["source"] == SOURCE_INTEGRATION_DISCOVERY
    assert flow["context"]["unique_id"] == "7"
    assert not hass.config_entries.flow.async_progress_by_handler("hue")


OPTIONS_FILES = {
    "__init__.py": """
        from homeassistant.core import SupportsResponse

        async def async_setup(hass, config):
            async def report(call):
                return {
                    "options": [
                        dict(entry.options)
                        for entry in hass.config_entries.async_loaded_entries(
                            "worker_test"
                        )
                    ],
                    "setups": hass.data["setups"],
                }

            hass.data["setups"] = 0
            hass.services.async_register(
                "worker_test",
                "report",
                report,
                supports_response=SupportsResponse.ONLY,
            )
            return True

        async def async_setup_entry(hass, entry):
            async def updated(hass, entry):
                await hass.config_entries.async_reload(entry.entry_id)

            hass.data["setups"] += 1
            if entry.data["listener"]:
                entry.async_on_unload(entry.add_update_listener(updated))
            return True

        async def async_unload_entry(hass, entry):
            return True
    """,
    "config_flow.py": """
        import probatio

        from homeassistant.config_entries import (
            ConfigFlow,
            OptionsFlow,
            OptionsFlowWithReload,
        )
        from homeassistant.core import callback

        class Steps:
            async def async_step_init(self, user_input=None):
                if user_input is None:
                    schema = probatio.Schema({probatio.Required("interval"): int})
                    return self.async_show_form(
                        data_schema=self.add_suggested_values_to_schema(
                            schema, self.config_entry.options
                        ),
                        preview="worker_test",
                    )
                if user_input["interval"] == 0:
                    return self.async_create_entry(data=None)
                return self.async_create_entry(data=user_input)

        class Options(Steps, OptionsFlow):
            pass

        class ReloadingOptions(Steps, OptionsFlowWithReload):
            pass

        class Flow(ConfigFlow, domain="worker_test"):
            @staticmethod
            @callback
            def async_get_options_flow(config_entry):
                if config_entry.data["reload"]:
                    return ReloadingOptions()
                return Options()
    """,
}


async def _finish_options_flow(
    hass: HomeAssistant, entry: MockConfigEntry, interval: int
) -> ConfigFlowResult:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    # The worker cannot serve the WebSocket command behind a preview.
    assert result["preview"] is None
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"interval": interval}
    )


@pytest.mark.parametrize(
    ("data", "setups"),
    [
        pytest.param({"listener": False, "reload": False}, 1, id="plain"),
        pytest.param({"listener": True, "reload": False}, 2, id="update-listener"),
        pytest.param({"listener": False, "reload": True}, 2, id="reloading-flow"),
    ],
)
async def test_options_flow(
    hass: HomeAssistant,
    start_worker: StartWorker,
    data: dict[str, bool],
    setups: int,
) -> None:
    """The host saves the options, and the running integration gets them once."""
    await start_worker(OPTIONS_FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, data=data, options={"interval": 5})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.supports_options

    result = await _finish_options_flow(hass, entry, 30)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"interval": 30}

    async def report() -> ServiceResponse:
        return await hass.services.async_call(
            WORKER_DOMAIN, "report", blocking=True, return_response=True
        )

    expected = {"options": [{"interval": 30}], "setups": setups}
    await _wait_for(lambda: hass.services.has_service(WORKER_DOMAIN, "report"))
    async with asyncio.timeout(10):
        while await report() != expected:
            await asyncio.sleep(0.02)

    # Submitting the same options, or none, neither changes nor reloads the entry.
    await _finish_options_flow(hass, entry, 30)
    await _finish_options_flow(hass, entry, 0)
    await hass.async_block_till_done()
    assert entry.options == {"interval": 30}
    assert await report() == expected


async def test_options_flow_rejects_reload_with_listener(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A flow that would reload twice fails like it does on the host."""
    await start_worker(OPTIONS_FILES)
    entry = MockConfigEntry(
        domain=WORKER_DOMAIN,
        data={"listener": True, "reload": True},
        options={"interval": 5},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await _finish_options_flow(hass, entry, 30)
    assert result["type"] is FlowResultType.ABORT
    assert entry.options == {"interval": 5}
