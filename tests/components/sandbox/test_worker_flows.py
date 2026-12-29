"""Flows that cross the process boundary, with real workers."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant.config_entries import (
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_TOKEN
from homeassistant.core import Event, HomeAssistant, ServiceResponse
from homeassistant.data_entry_flow import (
    EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
    EVENT_DATA_ENTRY_FLOW_PROGRESSED,
    FlowResultType,
)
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


@pytest.mark.parametrize(
    ("entry_options", "reason"),
    [
        pytest.param(
            {"disabled_by": ConfigEntryDisabler.USER}, "entry_disabled", id="disabled"
        ),
        # Only the worker knows the version of the integration's flow.
        pytest.param({"minor_version": 0}, "entry_not_migrated", id="not-migrated"),
    ],
)
async def test_flows_do_not_update_unready_entry(
    hass: HomeAssistant,
    start_worker: StartWorker,
    entry_options: dict[str, Any],
    reason: str,
) -> None:
    """Flows that would update an entry abort like they do on the host."""
    await start_worker(OPTIONS_FILES)
    entry = MockConfigEntry(
        domain=WORKER_DOMAIN,
        data={"listener": False, "reload": False},
        sandbox="built-in",
        **entry_options,
    )
    entry.add_to_hass(hass)

    options_result = await hass.config_entries.options.async_init(entry.entry_id)
    reconfigure_result = await entry.start_reconfigure_flow(hass)
    for result in (options_result, reconfigure_result):
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == reason
        assert result["translation_domain"] == "homeassistant"


PROGRESS_FILES = {
    "__init__.py": "",
    "config_flow.py": """
        import asyncio
        import os

        import probatio

        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            task = None
            stage = "pairing"

            async def async_step_user(self, user_input=None):
                if user_input is None:
                    return self.async_show_form(
                        step_id="user",
                        data_schema=probatio.Schema({probatio.Required("mode"): str}),
                    )
                self.mode = user_input["mode"]
                return await self.async_step_work()

            async def async_step_work(self, user_input=None):
                if self.task is None:
                    self.task = self.hass.async_create_task(getattr(self, self.mode)())
                if self.task.done() and self.stage == "pairing":
                    self.stage = "updating"
                    self.task = self.hass.async_create_task(getattr(self, self.mode)())
                elif self.task.done():
                    return self.async_show_progress_done(next_step_id="finish")
                return self.async_show_progress(
                    step_id="work",
                    progress_action=self.stage,
                    description_placeholders={"stage": self.stage},
                    progress_task=self.task,
                    translation_domain="homeassistant",
                )

            async def async_step_finish(self, user_input=None):
                if user_input is None:
                    return self.async_show_form(step_id="finish")
                return self.async_create_entry(title="Paired", data={"mode": self.mode})

            async def instant(self):
                await asyncio.sleep(0)

            async def slow(self):
                await asyncio.sleep(0.1)
                self.async_update_progress(0.5)
                await asyncio.sleep(0.1)

            async def crash(self):
                await asyncio.sleep(0.1)
                os._exit(1)

            async def async_step_integration_discovery(self, discovery_info):
                self.context["title_placeholders"] = {"name": "Lamp"}
                self.hass.loop.call_later(
                    0.2, self.async_update_title_placeholders, {"name": "Desk lamp"}
                )
                return self.async_show_form(step_id="finish")
    """,
}


# No text of Core uses the placeholder that the flow passes with Core's domain.
PROGRESS_TRANSLATIONS = "component.homeassistant.config.progress."


async def _start_progress(hass: HomeAssistant, mode: str) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_init(
        WORKER_DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"mode": mode}
    )


async def _follow_progress(
    hass: HomeAssistant, result: ConfigFlowResult, changes: list[Event]
) -> list[ConfigFlowResult]:
    """Fetch the flow after each change, like the frontend does."""
    results = [result]
    while results[-1]["type"] is FlowResultType.SHOW_PROGRESS:
        await _wait_for(lambda: changes)
        changes.clear()
        results.append(
            await hass.config_entries.flow.async_configure(result["flow_id"])
        )
    return results


@pytest.mark.parametrize("ignore_missing_translations", [PROGRESS_TRANSLATIONS])
@pytest.mark.parametrize("mode", ["instant", "slow"])
async def test_progress_flow(
    hass: HomeAssistant, start_worker: StartWorker, mode: str
) -> None:
    """Progress steps move on when the task in the worker finishes."""
    await start_worker(PROGRESS_FILES)
    changes = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESSED)

    result = await _start_progress(hass, mode)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "work"
    assert result["progress_action"] == "pairing"
    assert result["description_placeholders"] == {"stage": "pairing"}
    assert result["translation_domain"] == "homeassistant"

    results = await _follow_progress(hass, result, changes)
    assert results[-1]["type"] is FlowResultType.FORM
    assert results[-1]["step_id"] == "finish"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Paired"
    assert result["data"] == {"mode": mode}


@pytest.mark.parametrize("ignore_missing_translations", [PROGRESS_TRANSLATIONS])
async def test_progress_updates(hass: HomeAssistant, start_worker: StartWorker) -> None:
    """The host shows each stage and how far it is, also when asked early."""
    await start_worker(PROGRESS_FILES)
    changes = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESSED)
    updates = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE)
    result = await _start_progress(hass, "slow")
    early = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert early["type"] is FlowResultType.SHOW_PROGRESS
    assert early["progress_action"] == "pairing"

    results = await _follow_progress(hass, result, changes)
    assert [item.get("progress_action") for item in results] == [
        "pairing",
        "updating",
        None,
    ]
    assert [event.data for event in updates] == [
        {"handler": WORKER_DOMAIN, "flow_id": result["flow_id"], "progress": 0.5}
    ] * 2


@pytest.mark.parametrize("ignore_missing_translations", [PROGRESS_TRANSLATIONS])
async def test_worker_crash_ends_progress(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A progress step does not wait forever for a worker that is gone."""
    await start_worker(PROGRESS_FILES)
    changes = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESSED)
    result = await _start_progress(hass, "crash")
    results = await _follow_progress(hass, result, changes)
    assert results[-1]["type"] is FlowResultType.ABORT
    assert results[-1]["reason"] == "sandbox_unavailable"
    assert not hass.config_entries.flow.async_progress()


async def test_discovery_card_names_the_device(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """The host shows the device name that the integration found, and its changes."""
    await start_worker(PROGRESS_FILES)
    changes = async_capture_events(hass, EVENT_DATA_ENTRY_FLOW_PROGRESSED)
    await hass.config_entries.flow.async_init(
        WORKER_DOMAIN, context={"source": SOURCE_INTEGRATION_DISCOVERY}, data={}
    )
    flow = await _wait_for_flow(hass)
    assert flow["context"]["title_placeholders"] == {"name": "Lamp"}
    await _wait_for(lambda: changes)
    flow = await _wait_for_flow(hass)
    assert flow["context"]["title_placeholders"] == {"name": "Desk lamp"}
