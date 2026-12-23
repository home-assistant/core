"""Diagnostics and repair issues from real workers."""

import asyncio
from collections.abc import Callable
import os
import signal

from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.const import EVENT_SERVICE_REGISTERED
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        from datetime import timedelta

        from homeassistant.helpers import issue_registry as ir

        async def async_setup_entry(hass, entry):
            entry.runtime_data = {"interval": timedelta(seconds=30)}

            async def create(call):
                ir.async_create_issue(
                    hass,
                    call.data.get("domain", "worker_test"),
                    call.data["issue_id"],
                    config_entry_id=entry.entry_id,
                    is_fixable=True,
                    is_persistent=call.data["persistent"],
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="old_firmware",
                    translation_placeholders={"version": "1.0"},
                )

            async def delete(call):
                ir.async_delete_issue(hass, "worker_test", call.data["issue_id"])

            hass.services.async_register("worker_test", "create", create)
            hass.services.async_register("worker_test", "delete", delete)
            return True

        async def async_unload_entry(hass, entry):
            hass.services.async_remove("worker_test", "create")
            hass.services.async_remove("worker_test", "delete")
            return True

        async def async_remove_entry(hass, entry):
            ir.async_delete_issue(hass, "worker_test", "unlinked")
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "diagnostics.py": """
        ISSUE_KEYS_TO_REDACT = {"version"}

        async def async_get_config_entry_diagnostics(hass, entry):
            return {"runtime": entry.runtime_data, "models": {"lamp"}}

        async def async_get_device_diagnostics(hass, entry, device):
            return {"identifiers": sorted(device.identifiers)}
    """,
}


async def _wait_for(condition: Callable[[], object]) -> None:
    async with asyncio.timeout(15):
        while not condition():
            await asyncio.sleep(0.02)


async def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for(lambda: hass.services.has_service(WORKER_DOMAIN, "delete"))
    return entry


async def test_diagnostics_come_from_worker(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    start_worker: StartWorker,
) -> None:
    """Diagnostics use the live integration, whose code the host does not have."""
    assert await async_setup_component(hass, "diagnostics", {})
    await start_worker(FILES)
    entry = await _setup_entry(hass)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "diagnostics/get", "domain": WORKER_DOMAIN})
    response = await client.receive_json()
    assert response["result"]["handlers"] == {"config_entry": True, "device": True}

    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == {
        "runtime": {
            "interval": {
                "__type": "<class 'datetime.timedelta'>",
                "total_seconds": 30.0,
            }
        },
        "models": ["lamp"],
    }
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(WORKER_DOMAIN, "lamp")}
    )
    assert await get_diagnostics_for_device(hass, hass_client, entry, device) == {
        "identifiers": [[WORKER_DOMAIN, "lamp"]]
    }


async def test_diagnostics_redact_issues(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    start_worker: StartWorker,
) -> None:
    """The host redacts the keys that the integration in the worker lists."""
    await start_worker(FILES)
    entry = await _setup_entry(hass)
    await hass.services.async_call(
        WORKER_DOMAIN, "create", {"issue_id": "old", "persistent": True}, blocking=True
    )
    await _wait_for(lambda: issue_registry.async_get_issue(WORKER_DOMAIN, "old"))

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, entry, include_issues=True
    )
    assert [issue["translation_placeholders"] for issue in diagnostics["issues"]] == [
        {"version": "**REDACTED**"}
    ]


async def test_issues_follow_worker(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, start_worker: StartWorker
) -> None:
    """The host shows the worker's issues, and keeps what the user and worker expect."""

    async def call(service: str, **data: str | bool) -> None:
        await hass.services.async_call(WORKER_DOMAIN, service, data, blocking=True)

    def get(issue_id: str) -> ir.IssueEntry | None:
        return issue_registry.async_get_issue(WORKER_DOMAIN, issue_id)

    data = await start_worker(FILES)
    entry = await _setup_entry(hass)
    await call("create", domain="hue", issue_id="foreign", persistent=False)
    await call("create", issue_id="deleted", persistent=False)
    await call("create", issue_id="temporary", persistent=False)
    await call("create", issue_id="kept", persistent=True)
    await _wait_for(lambda: get("kept"))
    assert issue_registry.async_get_issue("hue", "foreign") is None

    issue = get("temporary")
    assert issue.active
    assert issue.config_entry_id == entry.entry_id
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "old_firmware"
    assert issue.translation_placeholders == {"version": "1.0"}
    # The fix flow is in the worker, so the host must not offer it.
    assert not issue.is_fixable

    await call("delete", issue_id="deleted")
    await _wait_for(lambda: get("deleted") is None)

    issue_registry.async_ignore(WORKER_DOMAIN, "temporary", True)
    registered = async_capture_events(hass, EVENT_SERVICE_REGISTERED)
    os.kill(data.manager.get("built-in").pid, signal.SIGKILL)
    await _wait_for(lambda: not get("temporary").active)
    assert get("kept").active
    await _wait_for(
        lambda: any(event.data["service"] == "delete" for event in registered)
    )

    await call("create", issue_id="temporary", persistent=False)
    await _wait_for(lambda: get("temporary").active)
    assert get("temporary").dismissed_version is not None
    # The new worker did not create this issue, but its integration can delete it.
    await call("delete", issue_id="kept")
    await _wait_for(lambda: get("kept") is None)


async def test_entry_cleanup_deletes_persistent_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, start_worker: StartWorker
) -> None:
    """The cleanup of the last entry can still delete an issue of an earlier run."""
    ir.async_create_issue(
        hass,
        WORKER_DOMAIN,
        "unlinked",
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="old_firmware",
    )
    await start_worker(FILES)
    entry = await _setup_entry(hass)
    assert issue_registry.async_get_issue(WORKER_DOMAIN, "unlinked") is not None

    await hass.config_entries.async_remove(entry.entry_id)
    await _wait_for(
        lambda: issue_registry.async_get_issue(WORKER_DOMAIN, "unlinked") is None
    )
