"""Test VoIP devices."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from voip_utils import CallInfo, RegistrationInfo
from voip_utils.sip import SipEndpoint

from homeassistant.components.voip import DOMAIN
from homeassistant.components.voip.devices import VoIPDevice, VoIPDevices
from homeassistant.components.voip.store import VoipStore
from homeassistant.components.voip.voip import HassVoipDatagramProtocol
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_device_registry_info(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test info in device registry when a call arrives through a proxy."""
    call_info.peer_address = ("192.168.1.99", 5060)
    voip_device = voip_devices.async_get_or_create(call_info)
    assert not voip_device.async_allow_call(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, call_info.caller_endpoint.uri), config_entry.entry_id
    )
    assert device is not None
    assert device.name == call_info.caller_endpoint.host
    assert device.configuration_url == f"http://{call_info.caller_endpoint.host}"
    assert device.manufacturer == "Grandstream"
    assert device.model == "HT801"
    assert device.sw_version == "1.0.17.5"

    # Test we update the device if the fw updates
    call_info.headers["user-agent"] = "Grandstream HT801 2.0.0.0"
    voip_device = voip_devices.async_get_or_create(call_info)

    assert not voip_device.async_allow_call(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, call_info.caller_endpoint.uri), config_entry.entry_id
    )
    assert device.sw_version == "2.0.0.0"


async def test_device_registry_info_from_unknown_phone(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test info in device registry from unknown phone."""
    call_info.headers["user-agent"] = "Unknown"
    voip_device = voip_devices.async_get_or_create(call_info)
    assert not voip_device.async_allow_call(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, call_info.caller_endpoint.uri), config_entry.entry_id
    )
    assert device.manufacturer is None
    assert device.model == "Unknown"
    assert device.sw_version is None


async def test_device_registry_info_update_contact(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test info in device registry."""
    voip_device = voip_devices.async_get_or_create(call_info)
    assert not voip_device.async_allow_call(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, call_info.caller_endpoint.uri), config_entry.entry_id
    )
    assert device is not None
    assert device.name == call_info.caller_endpoint.host
    assert device.manufacturer == "Grandstream"
    assert device.model == "HT801"
    assert device.sw_version == "1.0.17.5"

    # Test we update the device if the fw updates
    call_info.headers["user-agent"] = "Grandstream HT801 2.0.0.0"
    call_info.contact_endpoint = SipEndpoint("Test <sip:example.com:5061>")
    voip_device = voip_devices.async_get_or_create(call_info)

    assert voip_device.contact == SipEndpoint("Test <sip:example.com:5061>")
    assert not voip_device.async_allow_call(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, call_info.caller_endpoint.uri), config_entry.entry_id
    )
    assert device.sw_version == "2.0.0.0"


async def test_device_load_contact(
    hass: HomeAssistant,
    call_info: CallInfo,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    setup_voip: None,
) -> None:
    """Test loading contact endpoint from Store."""
    voip_id = call_info.caller_endpoint.uri
    mock_store = VoipStore(hass, config_entry)
    mock_store.async_load = AsyncMock(
        return_value={voip_id: {"contact": "Test <sip:example.com:5061>"}}
    )

    config_entry.runtime_data.store = mock_store

    # Initialize voip device
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, voip_id)},
        name=call_info.caller_endpoint.host,
        manufacturer="Grandstream",
        model="HT801",
        sw_version="1.0.0.0",
        configuration_url=f"http://{call_info.caller_ip}",
    )

    voip = VoIPDevices(hass, config_entry, mock_store)

    await voip.async_setup()
    voip_device = voip.devices.get(voip_id)
    assert voip_device.contact == SipEndpoint("Test <sip:example.com:5061>")


async def test_remove_device_registry_entry(
    hass: HomeAssistant,
    voip_device: VoIPDevice,
    voip_devices: VoIPDevices,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing a device registry entry."""
    assert voip_device.voip_id in voip_devices.devices
    assert hass.states.get("switch.192_168_1_210_allow_calls") is not None

    device_registry.async_remove_device(voip_device.device_id)
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert hass.states.get("switch.192_168_1_210_allow_calls") is None
    assert voip_device.voip_id not in voip_devices.devices


@pytest.fixture
async def legacy_dev_reg_entry(
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    call_info: CallInfo,
) -> None:
    """Fixture to run before we set up the VoIP integration via fixture."""
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, call_info.caller_ip)},
    )
    entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"{call_info.caller_ip}-allow_calls",
        device_id=device.id,
        config_entry=config_entry,
    )
    return device


async def test_device_registry_migration(
    hass: HomeAssistant,
    legacy_dev_reg_entry: dr.DeviceEntry,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test info in device registry migrates old devices."""
    host = call_info.caller_endpoint.host
    call_info.peer_address = (host, 5062)
    registration = RegistrationInfo(
        caller_endpoint=call_info.caller_endpoint,
        contact_endpoint=SipEndpoint(f"<sip:phone@{host}:5062>"),
        headers={},
        peer_address=(host, 5062),
        expires=3600,
    )
    legacy = voip_devices.devices[host]
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    assert not protocol.is_valid_registration(registration)
    assert list(voip_devices) == [legacy]
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{host}-allow_call")
    assert switch is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    assert protocol.is_valid_registration(registration)
    assert legacy.voip_id == host
    assert legacy.contact is None
    assert device_registry.async_get(legacy.device_id) is legacy_dev_reg_entry
    other = replace(
        registration,
        caller_endpoint=SipEndpoint(f"<sip:second@{host}>"),
        peer_address=("192.168.1.211", 5060),
    )
    assert not protocol.is_valid_registration(other)
    await hass.async_block_till_done()
    other_device = voip_devices.devices[other.caller_endpoint.uri]
    assert other_device.device_id != legacy.device_id
    assert not other_device.async_allow_call(hass)
    assert protocol.is_valid_call(call_info)
    voip_device = voip_devices.async_get_or_create(call_info)
    new_id = call_info.caller_endpoint.uri
    assert voip_device.voip_id == new_id
    assert voip_devices.devices == {
        other.caller_endpoint.uri: other_device,
        new_id: legacy,
    }
    assert (
        entity_registry.async_get_entity_id("switch", DOMAIN, f"{new_id}-allow_call")
        == switch
    )

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, new_id), config_entry.entry_id
    )
    assert device is not None
    assert device.id == legacy_dev_reg_entry.id
    assert device.identifiers == {(DOMAIN, new_id)}
    assert device.name == host
    assert device.manufacturer == "Grandstream"
    assert device.model == "HT801"
    assert device.sw_version == "1.0.17.5"

    assert (
        entity_registry.async_get_entity_id("switch", DOMAIN, f"{new_id}-allow_calls")
        is not None
    )


@pytest.mark.parametrize(
    "account", ["sip:192.168.1.210:5060", "sip:phone@home-assistant"]
)
async def test_registered_phone_approval_is_per_peer(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    account: str,
) -> None:
    """A second peer needs its own approval even if its first request is a call."""
    call_info.caller_endpoint = SipEndpoint(account)
    direct = ("192.168.1.210", 5060)
    registration = RegistrationInfo(call_info.caller_endpoint, None, {}, direct, 3600)
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    assert not protocol.is_valid_registration(registration)
    await hass.async_block_till_done()
    uri = call_info.caller_endpoint.uri
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{uri}-allow_call")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    assert protocol.is_valid_call(replace(call_info, peer_address=direct))

    assert not protocol.is_valid_call(replace(call_info, peer_address=None))
    other = ("192.168.1.99", 5060)
    other_call = replace(
        call_info,
        peer_address=other,
        contact_endpoint=SipEndpoint("<sip:192.168.1.99>"),
    )
    assert not protocol.is_valid_call(other_call)
    await hass.config_entries.async_reload(config_entry.entry_id)
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    assert protocol.is_valid_registration(registration)
    assert protocol.is_valid_call(replace(call_info, peer_address=direct))
    other_device = devices.async_get_or_create(other_call)
    assert other_device.incoming_only
    assert other_device.contact is None
    assert other_device.device_id != devices.devices[uri].device_id
    other_registration = replace(registration, peer_address=other)
    assert devices.async_get_or_create(other_registration) is other_device
    assert not protocol.is_valid_registration(other_registration)
    other_switch = entity_registry.async_get_entity_id(
        "switch", DOMAIN, f"{other_device.voip_id}-allow_call"
    )
    assert other_switch != switch
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": other_switch}, blocking=True
    )
    assert protocol.is_valid_call(other_call)


async def test_named_call_device_registration_peer(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """A call-discovered account keeps its route and approval on its own peer."""
    caller = SipEndpoint("<sip:alice@example.com>")
    peer = ("192.168.1.210", 5060)
    contact = SipEndpoint("<sip:alice@192.168.1.210:5064>")
    call = replace(
        call_info, caller_endpoint=caller, peer_address=peer, contact_endpoint=contact
    )
    device = voip_devices.async_get_or_create(call)
    await hass.async_block_till_done()
    switch = entity_registry.async_get_entity_id(
        "switch", DOMAIN, f"{device.voip_id}-allow_call"
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    registration = RegistrationInfo(caller, None, {}, (peer[0], 5062), 3600)
    assert protocol.is_valid_registration(registration)
    other = ("192.168.1.99", 5060)
    other_call = replace(
        call,
        peer_address=other,
        contact_endpoint=SipEndpoint("<sip:phone@192.168.1.99>"),
    )
    assert not protocol.is_valid_call(other_call)
    assert devices.devices[caller.uri].contact == contact
    other_registration = replace(registration, peer_address=other)
    assert not protocol.is_valid_registration(other_registration)
    await hass.async_block_till_done()
    other_device = devices.async_get_or_create(other_registration)
    assert other_device.device_id != device.device_id
    assert other_device.incoming_only
    assert not protocol.is_valid_call(replace(call, peer_address=other))
    assert protocol.is_valid_call(call)
    assert devices.devices[caller.uri].contact == contact


async def test_restored_phone_requires_separate_proxy_approval(
    hass: HomeAssistant,
    voip_devices: VoIPDevices,
    voip_device: VoIPDevice,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Approving a proxy for incoming calls preserves the original phone and route."""
    uri = voip_device.voip_id
    contact = SipEndpoint("<sip:phone@192.168.1.210>")
    await voip_devices.device_store.async_save({uri: {"contact": contact.sip_header}})
    await hass.config_entries.async_reload(config_entry.entry_id)
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    proxy = ("192.168.1.99", 5060)
    call = replace(
        call_info,
        peer_address=proxy,
        contact_endpoint=SipEndpoint("<sip:phone@192.168.1.99>"),
    )
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{uri}-allow_call")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    registration = RegistrationInfo(call.caller_endpoint, None, {}, proxy, 3600)
    assert not protocol.is_valid_registration(registration)
    await hass.async_block_till_done()
    assert not protocol.is_valid_call(call)
    scoped = devices.async_get_or_create(registration)
    assert scoped.device_id != voip_device.device_id
    scoped_switch = entity_registry.async_get_entity_id(
        "switch", DOMAIN, f"{scoped.voip_id}-allow_call"
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": scoped_switch}, blocking=True
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    assert protocol.is_valid_registration(registration)
    assert protocol.is_valid_call(call)
    assert devices.async_get_or_create(call).device_id == scoped.device_id
    assert devices.devices[uri].contact == contact
    assert devices.devices[uri].call_peer_host is None
    assert devices.devices[scoped.voip_id].incoming_only
    direct = (call_info.caller_endpoint.host, 5060)
    assert protocol.is_valid_call(
        replace(call_info, peer_address=direct, contact_endpoint=contact)
    )
    assert devices.devices[uri].call_peer_host == direct[0]


async def test_host_only_registration_through_proxy(
    hass: HomeAssistant,
    legacy_dev_reg_entry: dr.DeviceEntry,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
) -> None:
    """A proxied registration and the direct legacy phone have separate switches."""
    host = call_info.caller_endpoint.host
    uri = call_info.caller_endpoint.uri
    direct = (host, 5060)
    proxy = ("192.168.1.99", 5060)
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    registration = RegistrationInfo(call_info.caller_endpoint, None, {}, proxy, 3600)
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{host}-allow_call")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )

    assert not protocol.is_valid_registration(registration)
    await hass.async_block_till_done()
    proxied = voip_devices.async_get_or_create(registration)
    assert proxied.caller_id == uri
    assert proxied.device_id != legacy_dev_reg_entry.id
    assert protocol.is_valid_registration(replace(registration, peer_address=direct))
    assert protocol.is_valid_call(replace(call_info, peer_address=direct))
    assert not protocol.is_valid_call(replace(call_info, peer_address=proxy))
    proxy_switch = entity_registry.async_get_entity_id(
        "switch", DOMAIN, f"{proxied.voip_id}-allow_call"
    )
    assert proxy_switch and proxy_switch != switch
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": proxy_switch}, blocking=True
    )
    assert protocol.is_valid_registration(registration)
    assert protocol.is_valid_call(replace(call_info, peer_address=proxy))


async def test_proxy_registration_after_direct_call(
    hass: HomeAssistant,
    legacy_dev_reg_entry: dr.DeviceEntry,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Migrating the direct phone before reload does not approve the proxy."""
    host = call_info.caller_endpoint.host
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{host}-allow_call")
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    direct = (host, 5060)
    assert protocol.is_valid_call(replace(call_info, peer_address=direct))
    await hass.config_entries.async_reload(config_entry.entry_id)
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    proxy = ("192.168.1.99", 5060)
    registration = RegistrationInfo(call_info.caller_endpoint, None, {}, proxy, 3600)
    assert not protocol.is_valid_registration(registration)
    assert (
        devices.async_get_or_create(registration).device_id != legacy_dev_reg_entry.id
    )
    assert protocol.is_valid_registration(replace(registration, peer_address=direct))
    # An answer to a call placed by the direct phone's satellite can come from the proxy.
    answer = replace(call_info, peer_address=proxy, local_rtp_port=4000)
    assert devices.async_get_or_create(answer).device_id == legacy_dev_reg_entry.id
    assert protocol.is_valid_call(answer)


async def test_legacy_call_through_proxy(
    hass: HomeAssistant,
    legacy_dev_reg_entry: dr.DeviceEntry,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """A first call through a proxy needs approval separate from a host-keyed phone."""
    host = call_info.caller_endpoint.host
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{host}-allow_call")
    assert switch is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    call_info.peer_address = ("192.168.1.99", 5060)
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    assert not protocol.is_valid_call(call_info)
    scoped = voip_devices.async_get_or_create(call_info)
    await hass.async_block_till_done()
    assert scoped.device_id != legacy_dev_reg_entry.id
    scoped_switch = entity_registry.async_get_entity_id(
        "switch", DOMAIN, f"{scoped.voip_id}-allow_call"
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": scoped_switch}, blocking=True
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    devices = config_entry.runtime_data.domain_data.devices
    protocol = HassVoipDatagramProtocol(hass, devices)
    assert protocol.is_valid_call(call_info)
    assert devices.async_get_or_create(call_info).device_id == scoped.device_id
    assert devices.devices[host].device_id == legacy_dev_reg_entry.id
    assert devices.devices[host].call_peer_host is None
    assert devices.devices[host].contact is None


@pytest.mark.parametrize("uri_host", ["home-assistant", "192.168.1.210"])
@pytest.mark.parametrize(
    "local_rtp_port",
    [pytest.param(None, id="incoming"), pytest.param(4000, id="outgoing-answer")],
)
async def test_named_account_at_legacy_address(
    hass: HomeAssistant,
    legacy_dev_reg_entry: dr.DeviceEntry,
    voip_devices: VoIPDevices,
    call_info: CallInfo,
    entity_registry: er.EntityRegistry,
    uri_host: str,
    local_rtp_port: int | None,
) -> None:
    """A named account at the same peer has its own approval and leaves legacy calls intact."""
    host = call_info.caller_endpoint.host
    peer = (host, 5062)
    switch = entity_registry.async_get_entity_id("switch", DOMAIN, f"{host}-allow_call")
    assert switch is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": switch}, blocking=True
    )
    protocol = HassVoipDatagramProtocol(hass, voip_devices)
    registration = RegistrationInfo(
        caller_endpoint=SipEndpoint(f"<sip:phone@{uri_host}>"),
        contact_endpoint=SipEndpoint(f"<sip:phone@{host}:5062>"),
        headers={},
        peer_address=peer,
        expires=3600,
    )
    assert not protocol.is_valid_registration(registration)
    await hass.async_block_till_done()
    account = registration.caller_endpoint.uri
    phone = voip_devices.devices[account]
    assert phone.device_id != legacy_dev_reg_entry.id
    assert not protocol.is_valid_call(
        replace(
            call_info, caller_endpoint=registration.caller_endpoint, peer_address=peer
        )
    )
    phone_switch = entity_registry.async_get_entity_id(
        "switch", DOMAIN, f"{account}-allow_call"
    )
    assert phone_switch is not None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": phone_switch}, blocking=True
    )
    assert protocol.is_valid_registration(registration)

    assert protocol.is_valid_call(
        replace(call_info, peer_address=peer, local_rtp_port=local_rtp_port)
    )
    legacy_uri = call_info.caller_endpoint.uri
    assert voip_devices.devices[legacy_uri].device_id == legacy_dev_reg_entry.id
    assert (
        entity_registry.async_get_entity_id(
            "switch", DOMAIN, f"{legacy_uri}-allow_call"
        )
        == switch
    )
    assert protocol.is_valid_registration(
        replace(registration, contact_endpoint=None, expires=0)
    )
    assert not protocol.is_valid_registration(
        replace(registration, caller_endpoint=SipEndpoint(f"<sip:another@{uri_host}>"))
    )
    await hass.async_block_till_done()
