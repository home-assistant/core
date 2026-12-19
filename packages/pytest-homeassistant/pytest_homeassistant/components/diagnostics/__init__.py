"""Diagnostic helpers."""

from http import HTTPStatus
from typing import cast

from homeassistant.components.diagnostics import DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.setup import async_setup_component
from homeassistant.util.json import JsonObjectType
from pytest_homeassistant.typing import ClientSessionGenerator


def _get_diagnostics_result(
    response: JsonObjectType, include_issues: bool
) -> JsonObjectType:
    """Return the data, and the issues if requested, of a diagnostics download."""
    if include_issues:
        return {"data": response["data"], "issues": response["issues"]}
    # The data and translation placeholders of persistent issues are exported,
    # so tests must show them to catch leaks of sensitive data
    persistent_issue_ids = [
        issue["issue_id"]
        for issue in cast(list[JsonObjectType], response["issues"])
        if issue["is_persistent"]
    ]
    assert not persistent_issue_ids, (
        f"The diagnostics download contains persistent repair issues "
        f"{persistent_issue_ids}, pass include_issues=True and assert the issues"
    )
    return cast(JsonObjectType, response["data"])


async def _get_diagnostics_for_config_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: ConfigEntry,
) -> JsonObjectType:
    """Return the diagnostics response for a configuration entry."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_client()
    response = await client.get(
        f"/api/diagnostics/config_entry/{config_entry.entry_id}"
    )
    assert response.status == HTTPStatus.OK
    return cast(JsonObjectType, await response.json())


async def get_diagnostics_for_config_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: ConfigEntry,
    *,
    include_issues: bool = False,
) -> JsonObjectType:
    """Return diagnostics data for a configuration entry.

    With include_issues, return a dict with the data and the exported issues.
    """
    response = await _get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    return _get_diagnostics_result(response, include_issues)


async def _get_diagnostics_for_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: ConfigEntry,
    device: DeviceEntry,
) -> JsonObjectType:
    """Return the diagnostics for the specified device."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    client = await hass_client()
    response = await client.get(
        f"/api/diagnostics/config_entry/{config_entry.entry_id}/device/{device.id}"
    )
    assert response.status == HTTPStatus.OK
    return cast(JsonObjectType, await response.json())


async def get_diagnostics_for_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: ConfigEntry,
    device: DeviceEntry,
    *,
    include_issues: bool = False,
) -> JsonObjectType:
    """Return the diagnostics for the specified device.

    With include_issues, return a dict with the data and the exported issues.
    """
    response = await _get_diagnostics_for_device(
        hass, hass_client, config_entry, device
    )
    return _get_diagnostics_result(response, include_issues)
