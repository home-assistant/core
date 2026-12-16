"""Exercise WLAN registry ownership across gaps in controller events."""

from typing import Any
from unittest.mock import patch

from aiounifi import Controller, RequestError
from aiounifi.models.api import ApiRequest, TypedApiResponse
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.unifi.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import DEFAULT_HOST, DEFAULT_PORT, DEFAULT_SITE, ConfigEntryFactoryType
from .test_switch import WLAN

NEW_ID = "abcdef012345678901234567"


@pytest.fixture
async def unloaded_wlan(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    aioclient_mock: AiohttpClientMocker,
    wlan_payload: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> tuple[str, str, str]:
    """Register a WLAN, then disconnect before the controller changes."""
    wlan_payload.append(dict(WLAN))
    entry = await config_entry_factory()
    assert entry.state is ConfigEntryState.LOADED
    old_id = WLAN["_id"]
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, old_id), entry.entry_id
    )
    assert device is not None
    sensor = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"wlan_clients-{old_id}"
    )
    switch = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, f"wlan-{old_id}"
    )
    assert sensor and switch
    assert hass.states.get(sensor) and hass.states.get(switch)
    assert await hass.config_entries.async_unload(entry.entry_id)
    aioclient_mock.clear_requests()
    return device.id, sensor, switch


@pytest.mark.parametrize(
    "name", ["Different network", WLAN["name"]], ids=["deleted", "recreated"]
)
async def test_unlisted_wlan_removed(
    hass: HomeAssistant,
    unloaded_wlan: tuple[str, str, str],
    config_entry_factory: ConfigEntryFactoryType,
    wlan_payload: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    name: str,
) -> None:
    """A replacement may reuse an entity ID, but not the old unique ID."""
    wlan_payload[0].update(_id=NEW_ID, name=name)
    entry = await config_entry_factory()
    assert entry.state is ConfigEntryState.LOADED
    for domain, prefix in (
        (Platform.SENSOR, "wlan_clients"),
        (Platform.SWITCH, "wlan"),
    ):
        replacement = entity_registry.async_get_entity_id(
            domain, DOMAIN, f"{prefix}-{NEW_ID}"
        )
        assert replacement and hass.states.get(replacement)
        assert (
            entity_registry.async_get_entity_id(
                domain, DOMAIN, f"{prefix}-{WLAN['_id']}"
            )
            is None
        )
    assert device_registry.async_get(unloaded_wlan[0]) is None


@pytest.mark.parametrize("change", ["renamed", "disabled", "site_id"])
async def test_listed_wlan_preserved(
    hass: HomeAssistant,
    unloaded_wlan: tuple[str, str, str],
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    wlan_payload: list[dict[str, Any]],
    site_payload: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    change: str,
) -> None:
    """Keep the same WLAN and its user preferences across setup."""
    device_id, sensor, switch = unloaded_wlan
    if change == "renamed":
        wlan_payload[0]["name"] = "Renamed"
    elif change == "disabled":
        entity_registry.async_update_entity(
            switch, disabled_by=er.RegistryEntryDisabler.USER
        )
    else:
        site_payload[0]["_id"] = "new-site-id"
        hass.config_entries.async_update_entry(config_entry, unique_id="new-site-id")
    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(device_id) is not None
    assert hass.states.get(sensor)
    control = entity_registry.async_get(switch)
    assert control is not None
    if change == "disabled":
        assert control.disabled_by is er.RegistryEntryDisabler.USER
        assert hass.states.get(switch) is None
    else:
        assert hass.states.get(switch)


@pytest.mark.parametrize("response", ["empty", "failed"])
async def test_incomplete_wlan_inventory(
    unloaded_wlan: tuple[str, str, str],
    config_entry_factory: ConfigEntryFactoryType,
    aioclient_mock: AiohttpClientMocker,
    wlan_payload: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    response: str,
) -> None:
    """Keep registered WLANs without a usable response."""
    device_id, sensor, switch = unloaded_wlan
    if response == "empty":
        wlan_payload.clear()
    else:
        aioclient_mock.get(
            f"https://{DEFAULT_HOST}:{DEFAULT_PORT}/api/s/{DEFAULT_SITE}/rest/wlanconf",
            status=503,
        )
    entry = await config_entry_factory()
    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.api.wlans.values()
    assert device_registry.async_get(device_id) is not None
    assert entity_registry.async_get(sensor) is not None
    assert entity_registry.async_get(switch) is not None


@pytest.mark.parametrize(
    "malformed",
    [
        pytest.param({"_id": NEW_ID}, id="id_only"),
        pytest.param({"name": "Bad", "enabled": True}, id="missing_id"),
        pytest.param({**WLAN, "_id": " "}, id="blank_id"),
        pytest.param({**WLAN, "_id": 123}, id="numeric_id"),
        pytest.param({"_id": NEW_ID, "enabled": True}, id="missing_name"),
        pytest.param({**WLAN, "_id": NEW_ID, "name": 123}, id="numeric_name"),
        pytest.param({"_id": NEW_ID, "name": "Bad"}, id="missing_enabled"),
        pytest.param({**WLAN, "_id": NEW_ID, "enabled": "false"}, id="string_enabled"),
    ],
)
async def test_malformed_wlan_inventory(
    unloaded_wlan: tuple[str, str, str],
    config_entry_factory: ConfigEntryFactoryType,
    wlan_payload: list[dict[str, Any]],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    malformed: dict[str, Any],
) -> None:
    """Load valid rows without deleting services based on a partial inventory."""
    device_id, sensor, switch = unloaded_wlan
    valid_id = "1234567890abcdef12345678"
    wlan_payload[:] = [malformed, {**WLAN, "_id": valid_id, "enabled": False}]
    entry = await config_entry_factory()
    assert entry.state is ConfigEntryState.LOADED
    assert set(entry.runtime_data.api.wlans) == {valid_id}
    assert device_registry.async_get(device_id) is not None
    assert entity_registry.async_get(sensor) is not None
    assert entity_registry.async_get(switch) is not None


async def test_failed_wlan_refresh_with_cached_data(
    unloaded_wlan: tuple[str, str, str],
    config_entry_factory: ConfigEntryFactoryType,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A nonempty cache is not a complete list after a failed refresh."""
    request = Controller.request

    async def failed_request(
        controller: Controller, api_request: ApiRequest
    ) -> TypedApiResponse:
        if api_request == controller.wlans.api_request:
            controller.wlans.process_raw([{**WLAN, "_id": NEW_ID}])
            raise RequestError("WLAN refresh failed")
        return await request(controller, api_request)

    with patch.object(Controller, "request", failed_request):
        entry = await config_entry_factory()
    assert entry.state is ConfigEntryState.LOADED
    assert NEW_ID in entry.runtime_data.api.wlans
    assert device_registry.async_get(unloaded_wlan[0]) is not None
    assert entity_registry.async_get(unloaded_wlan[2]) is not None


@pytest.mark.parametrize(
    ("model", "identifiers"),
    [
        ("UniFi Network", {("switch", "1")}),
        ("Other service", {(DOMAIN, NEW_ID)}),
        ("UniFi WLAN", {(DOMAIN, NEW_ID), (DOMAIN, "second")}),
    ],
    ids=["application", "other_service", "multiple_identifiers"],
)
async def test_unrelated_service_preserved(
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    device_registry: dr.DeviceRegistry,
    wlan_payload: list[dict[str, Any]],
    model: str,
    identifiers: set[tuple[str, str]],
) -> None:
    """Only remove unambiguous WLAN services within this entry."""
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers=identifiers,
        model=model,
        entry_type=dr.DeviceEntryType.SERVICE,
    )
    wlan_payload.append(dict(WLAN))
    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(device.id) is not None


async def test_other_site_keeps_wlan(
    hass: HomeAssistant,
    config_entry_factory: ConfigEntryFactoryType,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    wlan_payload: list[dict[str, Any]],
) -> None:
    """A controller's WLAN list is not authoritative for another site."""
    other = MockConfigEntry(domain=DOMAIN, unique_id="other-site")
    other.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=other.entry_id,
        identifiers={(DOMAIN, NEW_ID)},
        model="UniFi WLAN",
        entry_type=dr.DeviceEntryType.SERVICE,
    )
    control = entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"wlan-{NEW_ID}",
        config_entry=other,
        device_id=device.id,
    )
    wlan_payload.append(dict(WLAN))
    entry = await config_entry_factory()
    assert entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(device.id) is not None
    assert entity_registry.async_get(control.entity_id) is not None
