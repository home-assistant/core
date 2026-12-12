"""Tests for the sensors provided by the Tailscale integration."""

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.tailscale.const import DOMAIN
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_tailscale_binary_sensors(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test the Tailscale binary sensors."""
    state = hass.states.get("binary_sensor.frencks_iphone_client")
    entry = entity_registry.async_get("binary_sensor.frencks_iphone_client")
    assert entry
    assert state
    assert entry.unique_id == "123456_update_available"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_ON
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Client"
    )
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.UPDATE
    )

    state = hass.states.get("binary_sensor.frencks_iphone_connected_to_control")
    entry = entity_registry.async_get(
        "binary_sensor.frencks_iphone_connected_to_control"
    )
    assert entry
    assert state
    assert entry.unique_id == "123456_connected_to_control"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_ON
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Connected to control"
    )
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.CONNECTIVITY
    )

    state = hass.states.get("binary_sensor.host_no_connectivity_connected_to_control")
    entry = entity_registry.async_get(
        "binary_sensor.host_no_connectivity_connected_to_control"
    )
    assert entry
    assert state
    assert entry.unique_id == "123458_connected_to_control"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "host-no-connectivity Connected to control"
    )
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.CONNECTIVITY
    )

    state = hass.states.get("binary_sensor.frencks_iphone_key_expiry_disabled")
    entry = entity_registry.async_get(
        "binary_sensor.frencks_iphone_key_expiry_disabled"
    )
    assert entry
    assert state
    assert entry.unique_id == "123456_key_expiry_disabled"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Key expiry disabled"
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    state = hass.states.get("binary_sensor.frencks_iphone_supports_ipv6")
    entry = entity_registry.async_get("binary_sensor.frencks_iphone_supports_ipv6")
    assert entry
    assert state
    assert entry.unique_id == "123456_client_supports_ipv6"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Supports IPv6"
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    state = hass.states.get("binary_sensor.frencks_iphone_supports_pcp")
    entry = entity_registry.async_get("binary_sensor.frencks_iphone_supports_pcp")
    assert entry
    assert state
    assert entry.unique_id == "123456_client_supports_pcp"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Supports PCP"
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    state = hass.states.get("binary_sensor.frencks_iphone_supports_nat_pmp")
    entry = entity_registry.async_get("binary_sensor.frencks_iphone_supports_nat_pmp")
    assert entry
    assert state
    assert entry.unique_id == "123456_client_supports_pmp"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Supports NAT-PMP"
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    state = hass.states.get("binary_sensor.frencks_iphone_supports_udp")
    entry = entity_registry.async_get("binary_sensor.frencks_iphone_supports_udp")
    assert entry
    assert state
    assert entry.unique_id == "123456_client_supports_udp"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_ON
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Supports UDP"
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    state = hass.states.get("binary_sensor.frencks_iphone_supports_upnp")
    entry = entity_registry.async_get("binary_sensor.frencks_iphone_supports_upnp")
    assert entry
    assert state
    assert entry.unique_id == "123456_client_supports_upnp"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "frencks-iphone Supports UPnP"
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.identifiers == {(DOMAIN, "123456")}
    assert device_entry.manufacturer == "Tailscale Inc."
    assert device_entry.model == "iOS"
    assert device_entry.name == "frencks-iphone"
    assert device_entry.entry_type == dr.DeviceEntryType.SERVICE
    assert device_entry.sw_version == "1.12.3-td91ea7286-ge1bbbd90c"
    assert (
        device_entry.configuration_url
        == "https://login.tailscale.com/admin/machines/100.11.11.111"
    )
