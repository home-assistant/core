"""The tests for the Cast Media player platform."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from datetime import timedelta
import json
import threading
from threading import Thread
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, patch
from uuid import UUID

import attr
from freezegun.api import FrozenDateTimeFactory
import probatio
import pychromecast
from pychromecast.const import CAST_TYPE_AUDIO, CAST_TYPE_CHROMECAST, CAST_TYPE_GROUP
from pychromecast.controllers import BaseController
from pychromecast.error import PyChromecastError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    async_load_fixture,
    mock_config_flow,
    mock_integration,
    mock_platform,
    setup_test_component_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator
from typing_extensions import Sentinel as sentinel
from webrtc_models import RTCIceCandidateInit
import yarl

from homeassistant.components import camera, media_player, tts
from homeassistant.components.camera import WebRTCAnswer, WebRTCSendMessage
from homeassistant.components.cast import (
    CastRuntimeData,
    _process_cast_platform,
    media_player as cast_media_player,
)
from homeassistant.components.cast.const import (
    DOMAIN,
    SIGNAL_HASS_CAST_SHOW_VIEW,
    HomeAssistantControllerData,
)
from homeassistant.components.cast.helpers import CastStatusListener
from homeassistant.components.cast.media_player import ChromecastInfo
from homeassistant.components.cast.webrtc import WEBRTC_NAMESPACE, CastWebRTCController
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    BrowseMedia,
    MediaClass,
    MediaPlayerEntityFeature,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.media_source import PlayMedia
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import (
    CAST_APP_ID_HOMEASSISTANT_LOVELACE,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, network
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.integration_platform import LazyIntegrationPlatforms
from homeassistant.setup import async_setup_component

from tests.components.media_player import common

FakeUUID = UUID("57355bce-9364-4aa6-ac1e-eb849dccf9e2")
FakeUUID2 = UUID("57355bce-9364-4aa6-ac1e-eb849dccf9e4")
FakeGroupUUID = UUID("57355bce-9364-4aa6-ac1e-eb849dccf9e3")

FAKE_HOST_SERVICE = pychromecast.discovery.HostServiceInfo("127.0.0.1", 8009)
FAKE_MDNS_SERVICE = pychromecast.discovery.MDNSServiceInfo("the-service")

UNDEFINED = sentinel("UNDEFINED")


def get_fake_chromecast(info: ChromecastInfo):
    """Generate a Fake Chromecast object with the specified arguments."""
    mock = MagicMock(uuid=info.uuid)
    mock.app_id = None
    mock.media_controller.status = None
    mock.ignore_cec = False
    return mock


def get_fake_chromecast_info(
    *,
    host="192.168.178.42",
    port=8009,
    service=None,
    uuid: UUID | None = FakeUUID,
    cast_type=UNDEFINED,
    manufacturer=UNDEFINED,
    model_name=UNDEFINED,
):
    """Generate a Fake ChromecastInfo with the specified arguments."""

    if service is None:
        service = pychromecast.discovery.HostServiceInfo(host, port)
    if cast_type is UNDEFINED:
        cast_type = CAST_TYPE_GROUP if port != 8009 else CAST_TYPE_CHROMECAST
    if manufacturer is UNDEFINED:
        manufacturer = "Nabu Casa"
    if model_name is UNDEFINED:
        model_name = "Chromecast"
    return ChromecastInfo(
        cast_info=pychromecast.models.CastInfo(
            services={service},
            uuid=uuid,
            model_name=model_name,
            friendly_name="Speaker",
            host=host,
            port=port,
            cast_type=cast_type,
            manufacturer=manufacturer,
        )
    )


def get_fake_zconf(host="192.168.178.42", port=8009):
    """Generate a Fake Zeroconf object with the specified arguments."""
    parsed_addresses = MagicMock()
    parsed_addresses.return_value = [host]
    service_info = MagicMock(parsed_addresses=parsed_addresses, port=port)
    zconf = MagicMock()
    zconf.get_service_info.return_value = service_info
    return zconf


async def async_setup_cast(
    hass: HomeAssistant, config: dict[str, Any] | None = None
) -> MagicMock:
    """Set up the cast platform."""
    if config is None:
        config = {}
    data = {"ignore_cec": [], "known_hosts": [], "uuid": [], **config}
    with patch(
        "homeassistant.helpers.entity_platform.EntityPlatform._async_schedule_add_entities_for_entry"
    ) as add_entities:
        entry = MockConfigEntry(data=data, domain=DOMAIN)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return add_entities


async def async_setup_cast_internal_discovery(
    hass: HomeAssistant, config: dict[str, Any] | None = None
) -> tuple[
    Callable[
        [
            pychromecast.discovery.HostServiceInfo
            | pychromecast.discovery.MDNSServiceInfo,
            ChromecastInfo,
        ],
        None,
    ],
    Callable[[str, ChromecastInfo], None],
    MagicMock,
]:
    """Set up the cast platform and the discovery."""
    browser = MagicMock(devices={}, zc={})

    with patch(
        "homeassistant.components.cast.discovery.pychromecast.discovery.CastBrowser",
        return_value=browser,
    ) as cast_browser:
        add_entities = await async_setup_cast(hass, config)
        await hass.async_block_till_done(wait_background_tasks=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert browser.start_discovery.call_count == 1

        discovery_callback = cast_browser.call_args[0][0].add_cast
        remove_callback = cast_browser.call_args[0][0].remove_cast

    def discover_chromecast(
        service: (
            pychromecast.discovery.HostServiceInfo
            | pychromecast.discovery.MDNSServiceInfo
        ),
        info: ChromecastInfo,
    ) -> None:
        """Discover a chromecast device."""
        browser.devices[info.uuid] = pychromecast.discovery.CastInfo(
            {service},
            info.uuid,
            info.cast_info.model_name,
            info.friendly_name,
            info.cast_info.host,
            info.cast_info.port,
            info.cast_info.cast_type,
            info.cast_info.manufacturer,
        )
        discovery_callback(info.uuid, "")

    def remove_chromecast(service_name: str, info: ChromecastInfo) -> None:
        """Remove a chromecast device."""
        remove_callback(
            info.uuid,
            service_name,
            pychromecast.models.CastInfo(
                set(),
                info.uuid,
                info.cast_info.model_name,
                info.cast_info.friendly_name,
                info.cast_info.host,
                info.cast_info.port,
                info.cast_info.cast_type,
                info.cast_info.manufacturer,
            ),
        )

    return discover_chromecast, remove_chromecast, add_entities


async def async_setup_media_player_cast(hass: HomeAssistant, info: ChromecastInfo):
    """Set up a cast config entry."""
    browser = MagicMock(devices={}, zc={})
    chromecast = get_fake_chromecast(info)
    zconf = get_fake_zconf(host=info.cast_info.host, port=info.cast_info.port)

    with (
        patch(
            "homeassistant.components.cast.discovery.pychromecast.get_chromecast_from_cast_info",
            return_value=chromecast,
        ) as get_chromecast,
        patch(
            "homeassistant.components.cast.discovery.pychromecast.discovery.CastBrowser",
            return_value=browser,
        ) as cast_browser,
        patch(
            "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
            return_value=zconf,
        ),
    ):
        data = {"ignore_cec": [], "known_hosts": [], "uuid": [str(info.uuid)]}
        entry = MockConfigEntry(data=data, domain=DOMAIN)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await hass.async_block_till_done(wait_background_tasks=True)

        discovery_callback = cast_browser.call_args[0][0].add_cast

        browser.devices[info.uuid] = pychromecast.discovery.CastInfo(
            {FAKE_MDNS_SERVICE},
            info.uuid,
            info.cast_info.model_name,
            info.friendly_name,
            info.cast_info.host,
            info.cast_info.port,
            info.cast_info.cast_type,
            info.cast_info.manufacturer,
        )
        discovery_callback(info.uuid, FAKE_MDNS_SERVICE.name)

        await hass.async_block_till_done()
        await hass.async_block_till_done()
        assert get_chromecast.call_count == 1

        def discover_chromecast(service_name: str, info: ChromecastInfo) -> None:
            """Discover a chromecast device."""
            browser.devices[info.uuid] = pychromecast.discovery.CastInfo(
                {FAKE_MDNS_SERVICE},
                info.uuid,
                info.cast_info.model_name,
                info.friendly_name,
                info.cast_info.host,
                info.cast_info.port,
                info.cast_info.cast_type,
                info.cast_info.manufacturer,
            )
            discovery_callback(info.uuid, FAKE_MDNS_SERVICE[1])

        return chromecast, discover_chromecast


def get_status_callbacks(chromecast_mock, mz_mock=None):
    """Get registered status callbacks from the chromecast mock."""
    status_listener = chromecast_mock.register_status_listener.call_args[0][0]
    cast_status_cb = status_listener.new_cast_status

    connection_listener = chromecast_mock.register_connection_listener.call_args[0][0]
    conn_status_cb = connection_listener.new_connection_status

    mc = chromecast_mock.socket_client.media_controller
    media_status_cb = mc.register_status_listener.call_args[0][0].new_media_status

    if not mz_mock:
        return cast_status_cb, conn_status_cb, media_status_cb

    mz_listener = mz_mock.register_listener.call_args[0][1]
    group_media_status_cb = mz_listener.multizone_new_media_status
    return cast_status_cb, conn_status_cb, media_status_cb, group_media_status_cb


async def async_send_connection_status(hass: HomeAssistant, callback, status) -> None:
    """Send a connection status and wait for its state update."""
    callback(status)
    await hass.async_block_till_done()
    await hass.async_block_till_done()


async def test_start_discovery_called_once(
    hass: HomeAssistant, castbrowser_mock
) -> None:
    """Test pychromecast.start_discovery called exactly once."""
    await async_setup_cast(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert castbrowser_mock.return_value.start_discovery.call_count == 1

    await async_setup_cast(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert castbrowser_mock.return_value.start_discovery.call_count == 1


async def test_internal_discovery_callback_fill_out_group_fail(
    hass: HomeAssistant, get_multizone_status_mock
) -> None:
    """Test internal discovery automatically filling out information."""
    discover_cast, _, _ = await async_setup_cast_internal_discovery(hass)
    info = get_fake_chromecast_info(host="host1", port=12345, service=FAKE_MDNS_SERVICE)
    zconf = get_fake_zconf(host="host1", port=12345)
    full_info = attr.evolve(
        info,
        cast_info=pychromecast.discovery.CastInfo(
            services=info.cast_info.services,
            uuid=FakeUUID,
            model_name="Chromecast",
            friendly_name="Speaker",
            host=info.cast_info.host,
            port=info.cast_info.port,
            cast_type=info.cast_info.cast_type,
            manufacturer=info.cast_info.manufacturer,
        ),
        is_dynamic_group=False,
    )

    get_multizone_status_mock.assert_not_called()
    get_multizone_status_mock.return_value = None

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf,
    ):
        signal = MagicMock()

        async_dispatcher_connect(hass, "cast_discovered", signal)
        discover_cast(FAKE_MDNS_SERVICE, info)
        await hass.async_block_till_done()

        # when called with incomplete info, it should use HTTP to get missing
        discover = signal.mock_calls[-1][1][0]
        assert discover == full_info
        get_multizone_status_mock.assert_called_once()


async def test_internal_discovery_callback_fill_out_group(
    hass: HomeAssistant, get_multizone_status_mock
) -> None:
    """Test internal discovery automatically filling out information."""
    discover_cast, _, _ = await async_setup_cast_internal_discovery(hass)
    info = get_fake_chromecast_info(host="host1", port=12345, service=FAKE_MDNS_SERVICE)
    zconf = get_fake_zconf(host="host1", port=12345)
    full_info = attr.evolve(
        info,
        cast_info=pychromecast.discovery.CastInfo(
            services=info.cast_info.services,
            uuid=FakeUUID,
            model_name="Chromecast",
            friendly_name="Speaker",
            host=info.cast_info.host,
            port=info.cast_info.port,
            cast_type=info.cast_info.cast_type,
            manufacturer=info.cast_info.manufacturer,
        ),
        is_dynamic_group=False,
    )

    get_multizone_status_mock.assert_not_called()
    get_multizone_status_mock.return_value = None

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf,
    ):
        signal = MagicMock()

        async_dispatcher_connect(hass, "cast_discovered", signal)
        discover_cast(FAKE_MDNS_SERVICE, info)
        await hass.async_block_till_done()

        # when called with incomplete info, it should use HTTP to get missing
        discover = signal.mock_calls[-1][1][0]
        assert discover == full_info
        get_multizone_status_mock.assert_called_once()


async def test_internal_discovery_callback_fill_out_cast_type_manufacturer(
    hass: HomeAssistant, get_cast_type_mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test internal discovery automatically filling out information."""
    discover_cast, _, _ = await async_setup_cast_internal_discovery(hass)
    info = get_fake_chromecast_info(
        host="host1",
        port=8009,
        service=FAKE_MDNS_SERVICE,
        cast_type=None,
        manufacturer=None,
    )
    info2 = get_fake_chromecast_info(
        host="host1",
        port=8009,
        service=FAKE_MDNS_SERVICE,
        cast_type=None,
        manufacturer=None,
        model_name="Model 101",
    )
    zconf = get_fake_zconf(host="host1", port=8009)
    full_info = attr.evolve(
        info,
        cast_info=pychromecast.discovery.CastInfo(
            services=info.cast_info.services,
            uuid=FakeUUID,
            model_name="Chromecast",
            friendly_name="Speaker",
            host=info.cast_info.host,
            port=info.cast_info.port,
            cast_type="audio",
            manufacturer="TrollTech",
        ),
        is_dynamic_group=None,
    )
    full_info2 = attr.evolve(
        info2,
        cast_info=pychromecast.discovery.CastInfo(
            services=info.cast_info.services,
            uuid=FakeUUID,
            model_name="Model 101",
            friendly_name="Speaker",
            host=info.cast_info.host,
            port=info.cast_info.port,
            cast_type="cast",
            manufacturer="Cyberdyne Systems",
        ),
        is_dynamic_group=None,
    )

    get_cast_type_mock.assert_not_called()
    get_cast_type_mock.return_value = full_info.cast_info

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf,
    ):
        signal = MagicMock()

        async_dispatcher_connect(hass, "cast_discovered", signal)
        discover_cast(FAKE_MDNS_SERVICE, info)
        await hass.async_block_till_done()

        # when called with incomplete info, it should use HTTP to get missing
        get_cast_type_mock.assert_called_once()
        assert get_cast_type_mock.call_count == 1
        discover = signal.mock_calls[2][1][0]
        assert discover == full_info
        assert "Fetched cast details for unknown model 'Chromecast'" in caplog.text

        signal.reset_mock()
        # Call again, the model name should be fetched from cache
        discover_cast(FAKE_MDNS_SERVICE, info)
        await hass.async_block_till_done()
        assert get_cast_type_mock.call_count == 1  # No additional calls
        discover = signal.mock_calls[0][1][0]
        assert discover == full_info

        signal.reset_mock()
        # Call for another model, need to call HTTP again
        get_cast_type_mock.return_value = full_info2.cast_info
        discover_cast(FAKE_MDNS_SERVICE, info2)
        await hass.async_block_till_done()
        assert get_cast_type_mock.call_count == 2
        discover = signal.mock_calls[0][1][0]
        assert discover == full_info2


async def test_stop_discovery_called_on_stop(
    hass: HomeAssistant, castbrowser_mock
) -> None:
    """Test pychromecast.stop_discovery called on shutdown."""
    # start_discovery should be called with empty config
    await async_setup_cast(hass, {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert castbrowser_mock.return_value.start_discovery.call_count == 1

    # stop discovery should be called on shutdown
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert castbrowser_mock.return_value.stop_discovery.call_count == 1


async def test_create_cast_device_without_uuid(hass: HomeAssistant) -> None:
    """Test create a cast device with no UUId does not create an entity."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    entry.runtime_data = CastRuntimeData(
        cast_platforms=LazyIntegrationPlatforms(hass, DOMAIN, _process_cast_platform),
        refresh_token="mock-token",
    )
    info = get_fake_chromecast_info(uuid=None)
    cast_device = cast_media_player._async_create_cast_device(hass, entry, info)
    assert cast_device is None


async def test_create_cast_device_with_uuid(hass: HomeAssistant) -> None:
    """Test create cast devices with UUID creates entities."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    entry.runtime_data = CastRuntimeData(
        cast_platforms=LazyIntegrationPlatforms(hass, DOMAIN, _process_cast_platform),
        refresh_token="mock-token",
    )
    added_casts = entry.runtime_data.added_cast_devices
    info = get_fake_chromecast_info()

    cast_device = cast_media_player._async_create_cast_device(hass, entry, info)
    assert cast_device is not None
    assert info.uuid in added_casts

    # Sending second time should not create new entity
    cast_device = cast_media_player._async_create_cast_device(hass, entry, info)
    assert cast_device is None


async def test_manual_cast_chromecasts_uuid(hass: HomeAssistant) -> None:
    """Test only wanted casts are added for manual configuration."""
    cast_1 = get_fake_chromecast_info(host="host_1", uuid=FakeUUID)
    cast_2 = get_fake_chromecast_info(host="host_2", uuid=FakeUUID2)
    zconf_1 = get_fake_zconf(host="host_1")
    zconf_2 = get_fake_zconf(host="host_2")

    # Manual configuration of media player with host "configured_host"
    discover_cast, _, add_dev1 = await async_setup_cast_internal_discovery(
        hass, config={"uuid": str(FakeUUID)}
    )
    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_2,
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service2"),
            cast_2,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()  # having tasks that add jobs
    assert add_dev1.call_count == 0

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_1,
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service1"),
            cast_1,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()  # having tasks that add jobs
    assert add_dev1.call_count == 1


async def test_auto_cast_chromecasts(hass: HomeAssistant) -> None:
    """Test all discovered casts are added for default configuration."""
    cast_1 = get_fake_chromecast_info(host="some_host")
    cast_2 = get_fake_chromecast_info(host="other_host", uuid=FakeUUID2)
    zconf_1 = get_fake_zconf(host="some_host")
    zconf_2 = get_fake_zconf(host="other_host")

    # Manual configuration of media player with host "configured_host"
    discover_cast, _, add_dev1 = await async_setup_cast_internal_discovery(hass)
    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_1,
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service2"),
            cast_2,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()  # having tasks that add jobs
    assert add_dev1.call_count == 1

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_2,
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service1"),
            cast_1,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()  # having tasks that add jobs
    assert add_dev1.call_count == 2


async def test_discover_dynamic_group(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    get_multizone_status_mock,
    get_chromecast_mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test dynamic group does not create device or entity."""
    cast_1 = get_fake_chromecast_info(host="host_1", port=23456, uuid=FakeUUID)
    cast_2 = get_fake_chromecast_info(host="host_2", port=34567, uuid=FakeUUID2)
    zconf_1 = get_fake_zconf(host="host_1", port=23456)
    zconf_2 = get_fake_zconf(host="host_2", port=34567)

    # Fake dynamic group info
    tmp1 = MagicMock()
    tmp1.uuid = FakeUUID
    tmp2 = MagicMock()
    tmp2.uuid = FakeUUID2
    get_multizone_status_mock.return_value.dynamic_groups = [tmp1, tmp2]

    get_chromecast_mock.assert_not_called()
    discover_cast, remove_cast, add_dev1 = await async_setup_cast_internal_discovery(
        hass
    )

    tasks = []
    real_create_task = asyncio.create_task

    def create_task(coroutine, name):
        tasks.append(real_create_task(coroutine))

    # Discover cast service
    with (
        patch(
            "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
            return_value=zconf_1,
        ),
        patch.object(
            hass,
            "async_create_background_task",
            wraps=create_task,
        ),
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service"),
            cast_1,
        )
        await hass.async_block_till_done()
        await hass.async_block_till_done()  # having tasks that add jobs

    assert len(tasks) == 1
    await asyncio.gather(*tasks)
    tasks.clear()
    get_chromecast_mock.assert_called()
    get_chromecast_mock.reset_mock()
    assert add_dev1.call_count == 0
    assert (
        entity_registry.async_get_entity_id("media_player", "cast", cast_1.uuid) is None
    )

    # Discover other dynamic group cast service
    with (
        patch(
            "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
            return_value=zconf_2,
        ),
        patch.object(
            hass,
            "async_create_background_task",
            wraps=create_task,
        ),
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service"),
            cast_2,
        )
        await hass.async_block_till_done()
        await hass.async_block_till_done()  # having tasks that add jobs

    assert len(tasks) == 1
    await asyncio.gather(*tasks)
    tasks.clear()
    get_chromecast_mock.assert_called()
    get_chromecast_mock.reset_mock()
    assert add_dev1.call_count == 0
    assert (
        entity_registry.async_get_entity_id("media_player", "cast", cast_2.uuid) is None
    )

    # Get update for cast service
    with (
        patch(
            "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
            return_value=zconf_1,
        ),
        patch.object(
            hass,
            "async_create_background_task",
            wraps=create_task,
        ),
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service"),
            cast_1,
        )
        await hass.async_block_till_done()
        await hass.async_block_till_done()  # having tasks that add jobs

    assert len(tasks) == 0
    get_chromecast_mock.assert_not_called()
    assert add_dev1.call_count == 0
    assert (
        entity_registry.async_get_entity_id("media_player", "cast", cast_1.uuid) is None
    )

    # Remove cast service
    assert "Disconnecting from chromecast" not in caplog.text

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_1,
    ):
        remove_cast(
            pychromecast.discovery.MDNSServiceInfo("service"),
            cast_1,
        )
        await hass.async_block_till_done()
        await hass.async_block_till_done()  # having tasks that add jobs

    assert "Disconnecting from chromecast" in caplog.text


async def test_update_cast_chromecasts(hass: HomeAssistant) -> None:
    """Test discovery of same UUID twice only adds one cast."""
    cast_1 = get_fake_chromecast_info(host="old_host")
    cast_2 = get_fake_chromecast_info(host="new_host")
    zconf_1 = get_fake_zconf(host="old_host")
    zconf_2 = get_fake_zconf(host="new_host")

    # Manual configuration of media player with host "configured_host"
    discover_cast, _, add_dev1 = await async_setup_cast_internal_discovery(hass)

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_1,
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service1"),
            cast_1,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()  # having tasks that add jobs
    assert add_dev1.call_count == 1

    with patch(
        "homeassistant.components.cast.discovery.ChromeCastZeroconf.get_zeroconf",
        return_value=zconf_2,
    ):
        discover_cast(
            pychromecast.discovery.MDNSServiceInfo("service2"),
            cast_2,
        )
    await hass.async_block_till_done()
    await hass.async_block_till_done()  # having tasks that add jobs
    assert add_dev1.call_count == 1


async def test_connection_status_after_invalidation(hass: HomeAssistant) -> None:
    """Test a late connection callback after the Cast device was invalidated."""
    entry = MockConfigEntry(domain=DOMAIN)
    info = get_fake_chromecast_info()
    entity = cast_media_player.CastMediaPlayerEntity(hass, entry, info)

    entity.entity_id = "media_player.speaker"

    entity._chromecast = MagicMock()
    entity.mz_mgr = MagicMock()

    entity._invalidate()

    assert entity._chromecast is None
    assert entity.mz_mgr is None

    connection_status = MagicMock(status="CONNECTED")

    entity.new_connection_status(connection_status)

    assert not entity.available


async def test_connection_status_not_scheduled_after_listener_invalidation(
    hass: HomeAssistant,
) -> None:
    """Test an invalidated listener does not schedule connection callbacks."""
    entity = MagicMock()
    entity.hass = hass
    entity._cast_info.is_audio_group = False

    chromecast = MagicMock()
    mz_mgr = MagicMock()
    listener = CastStatusListener(entity, chromecast, mz_mgr)
    listener.invalidate()

    with patch.object(hass.loop, "call_soon_threadsafe") as schedule:
        thread = Thread(
            target=listener.new_connection_status,
            args=(MagicMock(status="CONNECTED"),),
        )
        thread.start()
        thread.join()

    schedule.assert_not_called()
    entity.new_connection_status.assert_not_called()


async def test_connection_status_ignored_if_invalidated_before_execution(
    hass: HomeAssistant,
) -> None:
    """Test a queued connection callback is ignored after invalidation."""
    entity = MagicMock()
    entity.hass = hass
    entity._cast_info.is_audio_group = False

    chromecast = MagicMock()
    mz_mgr = MagicMock()
    listener = CastStatusListener(entity, chromecast, mz_mgr)

    thread = Thread(
        target=listener.new_connection_status,
        args=(MagicMock(status="CONNECTED"),),
    )
    thread.start()
    thread.join()

    # The event loop cannot run the scheduled callback until we yield control.
    listener.invalidate()

    await hass.async_block_till_done()

    entity.new_connection_status.assert_not_called()


async def test_media_content_type_without_chromecast(hass: HomeAssistant) -> None:
    """Test media content type when the Chromecast is unavailable."""
    entry = MockConfigEntry(domain=DOMAIN)
    info = get_fake_chromecast_info()
    entity = cast_media_player.CastMediaPlayerEntity(hass, entry, info)

    entity.media_status = MagicMock(
        media_is_tvshow=False,
        media_is_movie=False,
        media_is_musictrack=False,
    )

    assert entity.media_content_type is None


async def test_entity_availability(hass: HomeAssistant) -> None:
    """Test handling of connection status."""
    entity_id = "media_player.speaker"
    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    state = hass.states.get(entity_id)
    assert state.state == "unavailable"

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)
    state = hass.states.get(entity_id)
    assert state.state == "off"

    connection_status = MagicMock()
    connection_status.status = "LOST"
    await async_send_connection_status(hass, conn_status_cb, connection_status)
    state = hass.states.get(entity_id)
    assert state.state == "unavailable"

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)
    state = hass.states.get(entity_id)
    assert state.state == "off"

    connection_status = MagicMock()
    connection_status.status = "DISCONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)
    state = hass.states.get(entity_id)
    assert state.state == "unavailable"

    # Can't reconnect after receiving DISCONNECTED
    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)
    state = hass.states.get(entity_id)
    assert state.state == "unavailable"


@pytest.mark.parametrize(
    ("port", "entry_type", "connections"),
    [
        (8009, None, {(dr.CONNECTION_UPNP, f"uuid:{FakeUUID}")}),
        (12345, None, set()),
    ],
)
async def test_device_registry(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    port,
    entry_type,
    connections,
) -> None:
    """Test device registry integration."""
    assert await async_setup_component(hass, "config", {})

    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info(port=port)

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = pychromecast.const.CAST_TYPE_CHROMECAST
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )
    entity_entry = entity_registry.async_get(entity_id)
    device_entry = device_registry.async_get(entity_entry.device_id)
    assert entity_entry.device_id == device_entry.id
    assert device_entry.entry_type == entry_type
    assert device_entry.connections == connections

    # Check that the chromecast object is torn down when the device is removed
    chromecast.disconnect.assert_not_called()

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)
    assert response["success"]

    await hass.async_block_till_done()
    await hass.async_block_till_done()
    chromecast.disconnect.assert_called_once()

    assert entity_registry.async_get(entity_id) is None
    assert device_registry.async_get(entity_entry.device_id) is None


async def test_entity_cast_status(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test handling of cast status."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = pychromecast.const.CAST_TYPE_CHROMECAST
    cast_status_cb, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    # No media status, pause, play, stop not supported
    assert state.attributes.get("supported_features") == (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
    )

    cast_status = MagicMock()
    cast_status.volume_level = 0.5
    cast_status.volume_muted = False
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    # Volume hidden if no app is active
    assert state.attributes.get("volume_level") is None
    assert not state.attributes.get("is_volume_muted")

    chromecast.app_id = "1234"
    cast_status = MagicMock()
    cast_status.volume_level = 0.5
    cast_status.volume_muted = False
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("volume_level") == 0.5
    assert not state.attributes.get("is_volume_muted")

    cast_status = MagicMock()
    cast_status.volume_level = 0.2
    cast_status.volume_muted = True
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("volume_level") == 0.2
    assert state.attributes.get("is_volume_muted")

    # Disable support for volume control
    cast_status = MagicMock()
    cast_status.volume_control_type = "fixed"
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("supported_features") == (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
    )


@pytest.mark.parametrize(
    ("cast_type", "supported_features", "supported_features_no_media"),
    [
        (
            pychromecast.const.CAST_TYPE_AUDIO,
            MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.STOP
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET,
            MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET,
        ),
        (
            pychromecast.const.CAST_TYPE_CHROMECAST,
            MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.STOP
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET,
            MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET,
        ),
        (
            pychromecast.const.CAST_TYPE_GROUP,
            MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.STOP
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET,
            MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_SET,
        ),
    ],
)
async def test_supported_features(
    hass: HomeAssistant, cast_type, supported_features, supported_features_no_media
) -> None:
    """Test supported features."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = cast_type
    _, conn_status_cb, media_status_cb = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert state.attributes.get("supported_features") == supported_features_no_media

    media_status = MagicMock(images=None)
    media_status.supports_queue_next = False
    media_status.supports_seek = False
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("supported_features") == supported_features


async def test_entity_browse_media(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can browse media."""
    await async_setup_component(hass, "media_source", {"media_source": {}})

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.speaker",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    expected_child_1 = {
        "title": "Epic Sax Guy 10 Hours.mp4",
        "media_class": "video",
        "media_content_type": "video/mp4",
        "media_content_id": (
            "media-source://media_source/local/Epic Sax Guy 10 Hours.mp4"
        ),
        "can_play": True,
        "can_expand": False,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": None,
        "children_media_class": None,
    }
    assert expected_child_1 in response["result"]["children"]

    expected_child_2 = {
        "title": "test.mp3",
        "media_class": "music",
        "media_content_type": "audio/mpeg",
        "media_content_id": "media-source://media_source/local/test.mp3",
        "can_play": True,
        "can_expand": False,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": None,
        "children_media_class": None,
    }
    assert expected_child_2 in response["result"]["children"]


@pytest.mark.parametrize(
    "cast_type",
    [pychromecast.const.CAST_TYPE_AUDIO, pychromecast.const.CAST_TYPE_GROUP],
)
async def test_entity_browse_media_audio_only(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, cast_type
) -> None:
    """Test we can browse media."""
    await async_setup_component(hass, "media_source", {"media_source": {}})

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = cast_type
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.speaker",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    expected_child_1 = {
        "title": "Epic Sax Guy 10 Hours.mp4",
        "media_class": "video",
        "media_content_type": "video/mp4",
        "media_content_id": (
            "media-source://media_source/local/Epic Sax Guy 10 Hours.mp4"
        ),
        "can_play": True,
        "can_expand": False,
        "thumbnail": None,
        "children_media_class": None,
    }
    assert expected_child_1 not in response["result"]["children"]

    expected_child_2 = {
        "title": "test.mp3",
        "media_class": "music",
        "media_content_type": "audio/mpeg",
        "media_content_id": "media-source://media_source/local/test.mp3",
        "can_play": True,
        "can_expand": False,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": None,
        "children_media_class": None,
    }
    assert expected_child_2 in response["result"]["children"]


async def test_entity_play_media(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, quick_play_mock
) -> None:
    """Test playing media."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    # Play_media
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "audio",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "http://example.com/best.mp3",
            MediaPlayerServiceArgument.EXTRA: {"metadata": {"metadatatype": 3}},
        },
        blocking=True,
    )

    chromecast.media_controller.play_media.assert_not_called()
    quick_play_mock.assert_called_once_with(
        chromecast,
        "default_media_receiver",
        {
            "media_id": "http://example.com/best.mp3",
            "media_type": "audio",
            "metadata": {"metadatatype": 3},
        },
    )


async def test_entity_play_media_cast(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, quick_play_mock
) -> None:
    """Test playing media with cast special features."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    # Play_media - cast with app ID
    await common.async_play_media(hass, "cast", '{"app_id": "abc123"}', entity_id)
    chromecast.start_app.assert_called_once_with("abc123")

    # Play_media - cast with app name (quick play)
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "cast",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: '{"app_name":"youtube"}',
            MediaPlayerServiceArgument.EXTRA: {"metadata": {"metadatatype": 3}},
        },
        blocking=True,
    )
    quick_play_mock.assert_called_once_with(
        ANY, "youtube", {"metadata": {"metadatatype": 3}}
    )


async def test_entity_play_media_cast_invalid(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    quick_play_mock,
) -> None:
    """Test playing media."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    # play_media - media_type cast with invalid JSON
    with pytest.raises(json.decoder.JSONDecodeError):
        await common.async_play_media(hass, "cast", '{"app_id": "abc123"', entity_id)
    assert "Invalid JSON in media_content_id" in caplog.text
    chromecast.start_app.assert_not_called()
    quick_play_mock.assert_not_called()

    # Play_media - media_type cast with extra keys
    await common.async_play_media(
        hass, "cast", '{"app_id": "abc123", "extra": "data"}', entity_id
    )
    assert "Extra keys dict_keys(['extra']) were ignored" in caplog.text
    chromecast.start_app.assert_called_once_with("abc123")
    quick_play_mock.assert_not_called()

    # Play_media - media_type cast with unsupported app
    quick_play_mock.side_effect = NotImplementedError()
    with pytest.raises(HomeAssistantError) as exc_info:
        await common.async_play_media(
            hass, "cast", '{"app_name": "unknown"}', entity_id
        )
    assert exc_info.value.translation_domain == "cast"
    assert exc_info.value.translation_key == "app_not_supported"
    assert exc_info.value.translation_placeholders == {"app_name": "unknown"}
    quick_play_mock.assert_called_once_with(ANY, "unknown", {})


async def test_entity_play_media_sign_URL(hass: HomeAssistant, quick_play_mock) -> None:
    """Test playing media."""
    entity_id = "media_player.speaker"

    await async_process_ha_core_config(
        hass,
        {"internal_url": "http://example.com:8123"},
    )

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # Play_media
    await common.async_play_media(hass, "audio", "/best.mp3", entity_id)
    quick_play_mock.assert_called_once_with(
        chromecast, "default_media_receiver", {"media_id": ANY, "media_type": "audio"}
    )
    assert quick_play_mock.call_args[0][2]["media_id"].startswith(
        "http://example.com:8123/best.mp3?authSig="
    )


@pytest.mark.parametrize(
    ("url", "fixture", "playlist_item"),
    [
        # Test title is extracted from m3u playlist
        (
            "https://sverigesradio.se/topsy/direkt/209-hi-mp3.m3u",
            "209-hi-mp3.m3u",
            {
                "media_id": "https://http-live.sr.se/p4norrbotten-mp3-192",
                "media_type": "audio",
                "metadata": {"title": "Sveriges Radio"},
            },
        ),
        # Test title is extracted from pls playlist
        (
            "http://sverigesradio.se/topsy/direkt/164-hi-aac.pls",
            "164-hi-aac.pls",
            {
                "media_id": "https://http-live.sr.se/p3-aac-192",
                "media_type": "audio",
                "metadata": {"title": "Sveriges Radio"},
            },
        ),
        # Test HLS playlist is forwarded to the device
        (
            (
                "http://a.files.bbci.co.uk/media/live/manifesto"
                "/audio/simulcast/hls/nonuk/sbr_low/ak/bbc_radio_fourfm.m3u8"
            ),
            "bbc_radio_fourfm.m3u8",
            {
                "media_id": (
                    "http://a.files.bbci.co.uk/media/live/manifesto"
                    "/audio/simulcast/hls/nonuk/sbr_low/ak"
                    "/bbc_radio_fourfm.m3u8"
                ),
                "media_type": "audio",
            },
        ),
        # Test bad playlist is forwarded to the device
        (
            "https://sverigesradio.se/209-hi-mp3.m3u",
            "209-hi-mp3_bad_url.m3u",
            {
                "media_id": "https://sverigesradio.se/209-hi-mp3.m3u",
                "media_type": "audio",
            },
        ),
    ],
)
async def test_entity_play_media_playlist(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    quick_play_mock,
    url,
    fixture,
    playlist_item,
) -> None:
    """Test playing media."""
    entity_id = "media_player.speaker"
    aioclient_mock.get(url, text=await async_load_fixture(hass, fixture, DOMAIN))

    await async_process_ha_core_config(
        hass,
        {"internal_url": "http://example.com:8123"},
    )

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # Play_media
    await common.async_play_media(hass, "audio", url, entity_id)
    quick_play_mock.assert_called_once_with(
        chromecast,
        "default_media_receiver",
        playlist_item,
    )


@pytest.mark.parametrize(
    ("cast_type", "default_content_type"),
    [
        (pychromecast.const.CAST_TYPE_AUDIO, "music"),
        (pychromecast.const.CAST_TYPE_GROUP, "music"),
        (pychromecast.const.CAST_TYPE_CHROMECAST, "video"),
    ],
)
async def test_entity_media_content_type(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    cast_type,
    default_content_type,
) -> None:
    """Test various content types."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = cast_type
    _, conn_status_cb, media_status_cb = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    media_status = MagicMock(images=None)
    media_status.media_is_movie = False
    media_status.media_is_musictrack = False
    media_status.media_is_tvshow = False
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("media_content_type") == default_content_type

    media_status.media_is_tvshow = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("media_content_type") == "tvshow"

    media_status.media_is_tvshow = False
    media_status.media_is_musictrack = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("media_content_type") == "music"

    media_status.media_is_musictrack = True
    media_status.media_is_movie = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes.get("media_content_type") == "movie"


async def test_entity_control(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, quick_play_mock
) -> None:
    """Test various device and media controls."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = pychromecast.const.CAST_TYPE_CHROMECAST
    _, conn_status_cb, media_status_cb = get_status_callbacks(chromecast)

    # Fake connection status
    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # Fake media status
    media_status = MagicMock(images=None)
    media_status.player_state = "PLAYING"
    media_status.supports_queue_next = False
    media_status.supports_seek = False
    media_status_cb(media_status)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "playing"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    assert state.attributes.get("supported_features") == (
        MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
    )

    # Turn on
    await common.async_turn_on(hass, entity_id)
    quick_play_mock.assert_called_once_with(
        chromecast,
        "default_media_receiver",
        {
            "media_id": "https://www.home-assistant.io/images/cast/splash.png",
            "media_type": "image/png",
        },
    )
    chromecast.quit_app.reset_mock()

    # Turn off
    await common.async_turn_off(hass, entity_id)
    chromecast.quit_app.assert_called_once_with()

    # Mute
    await common.async_mute_volume(hass, True, entity_id)
    chromecast.set_volume_muted.assert_called_once_with(True)

    # Volume
    await common.async_set_volume_level(hass, 0.33, entity_id)
    chromecast.set_volume.assert_called_once_with(0.33)

    # Media play
    await common.async_media_play(hass, entity_id)
    chromecast.media_controller.play.assert_called_once_with()

    # Media pause
    await common.async_media_pause(hass, entity_id)
    chromecast.media_controller.pause.assert_called_once_with()

    # Media previous
    with pytest.raises(HomeAssistantError):
        await common.async_media_previous_track(hass, entity_id)
    chromecast.media_controller.queue_prev.assert_not_called()

    # Media next
    with pytest.raises(HomeAssistantError):
        await common.async_media_next_track(hass, entity_id)
    chromecast.media_controller.queue_next.assert_not_called()

    # Media seek
    with pytest.raises(HomeAssistantError):
        await common.async_media_seek(hass, 123, entity_id)
    chromecast.media_controller.seek.assert_not_called()

    # Enable support for queue and seek
    media_status = MagicMock(images=None)
    media_status.supports_queue_next = True
    media_status.supports_seek = True
    media_status_cb(media_status)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.attributes.get("supported_features") == (
        MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
    )

    # Media previous
    await common.async_media_previous_track(hass, entity_id)
    chromecast.media_controller.queue_prev.assert_called_once_with()

    # Media next
    await common.async_media_next_track(hass, entity_id)
    chromecast.media_controller.queue_next.assert_called_once_with()

    # Media seek
    await common.async_media_seek(hass, 123, entity_id)
    chromecast.media_controller.seek.assert_called_once_with(123)


# Some smart TV's with Google TV report "Netflix", not the Netflix app's ID
@pytest.mark.parametrize(
    ("app_id", "state_no_media"),
    [(pychromecast.APP_YOUTUBE, "idle"), ("Netflix", "playing")],
)
async def test_entity_media_states(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, app_id, state_no_media
) -> None:
    """Test various entity media states."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    cast_status_cb, conn_status_cb, media_status_cb = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    # App id updated, but no media status
    chromecast.app_id = app_id
    cast_status = MagicMock()
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == state_no_media

    # Got media status
    media_status = MagicMock(images=None)
    media_status.player_state = "BUFFERING"
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "buffering"

    media_status.player_state = "PLAYING"
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"

    media_status.player_state = None
    media_status.player_is_paused = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "paused"

    media_status.player_is_paused = False
    media_status.player_is_idle = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "idle"

    # No media status, app is still running
    media_status_cb(None)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == state_no_media

    # App no longer running
    chromecast.app_id = pychromecast.IDLE_APP_ID
    cast_status = MagicMock()
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "off"

    # No cast status
    chromecast.app_id = None
    cast_status_cb(None)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "unknown"


async def test_entity_media_states_lovelace_app(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test various entity media states when the lovelace app is active."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    cast_status_cb, conn_status_cb, media_status_cb = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    chromecast.app_id = CAST_APP_ID_HOMEASSISTANT_LOVELACE
    cast_status = MagicMock()
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"
    assert state.attributes.get("supported_features") == (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_SET
    )

    media_status = MagicMock(images=None)
    media_status.player_is_playing = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"

    media_status.player_is_playing = False
    media_status.player_is_paused = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"

    media_status.player_is_paused = False
    media_status.player_is_idle = True
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"

    chromecast.app_id = pychromecast.IDLE_APP_ID
    media_status.player_is_idle = False
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "off"

    chromecast.app_id = None
    cast_status_cb(None)
    media_status_cb(media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "unknown"


async def test_entity_media_states_active_input(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test various entity media states when the lovelace app is active."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = pychromecast.const.CAST_TYPE_CHROMECAST
    cast_status_cb, conn_status_cb, _ = get_status_callbacks(chromecast)

    chromecast.app_id = "84912283"
    cast_status = MagicMock()

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # Unknown input status
    cast_status.is_active_input = None
    cast_status_cb(cast_status)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "idle"

    # Active input status
    cast_status.is_active_input = True
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "idle"

    # Inactive input status
    cast_status.is_active_input = False
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "off"

    # Inactive input status, but ignored
    chromecast.ignore_cec = True
    cast_status_cb(cast_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "idle"


async def test_group_media_states(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mz_mock
) -> None:
    """Test media states are read from group if entity has no state."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, media_status_cb, group_media_status_cb = get_status_callbacks(
        chromecast, mz_mock
    )

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    group_media_status = MagicMock(images=None)
    player_media_status = MagicMock(images=None)

    # Player has no state, group is buffering -> Should report 'buffering'
    group_media_status.player_state = "BUFFERING"
    group_media_status_cb(str(FakeGroupUUID), group_media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "buffering"

    # Player has no state, group is playing -> Should report 'playing'
    group_media_status.player_state = "PLAYING"
    group_media_status_cb(str(FakeGroupUUID), group_media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"

    # Player is paused, group is playing -> Should report 'paused'
    player_media_status.player_state = None
    player_media_status.player_is_paused = True
    media_status_cb(player_media_status)
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "paused"

    # Player is in unknown state, group is playing -> Should report 'playing'
    player_media_status.player_state = "UNKNOWN"
    media_status_cb(player_media_status)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "playing"


async def test_group_media_states_early(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mz_mock
) -> None:
    """Test media states are read from group if entity has no state.

    This tests case asserts group state is polled when the player is created.
    """
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    mz_mock.get_multizone_memberships = MagicMock(return_value=[str(FakeGroupUUID)])
    mz_mock.get_multizone_mediacontroller = MagicMock(
        return_value=MagicMock(status=MagicMock(images=None, player_state="BUFFERING"))
    )

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _, _ = get_status_callbacks(chromecast, mz_mock)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "unavailable"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    # Check group state is polled when player is first created
    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    assert hass.states.get(entity_id).state == "buffering"

    connection_status = MagicMock()
    connection_status.status = "LOST"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    assert hass.states.get(entity_id).state == "unavailable"

    # Check group state is polled when player reconnects
    mz_mock.get_multizone_mediacontroller = MagicMock(
        return_value=MagicMock(status=MagicMock(images=None, player_state="PLAYING"))
    )

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    assert hass.states.get(entity_id).state == "playing"


async def test_group_media_control(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mz_mock, quick_play_mock
) -> None:
    """Test media controls are handled by group if entity has no state."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)

    _, conn_status_cb, media_status_cb, group_media_status_cb = get_status_callbacks(
        chromecast, mz_mock
    )

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Speaker"
    assert state.state == "off"
    assert entity_id == entity_registry.async_get_entity_id(
        "media_player", "cast", str(info.uuid)
    )

    group_media_status = MagicMock(images=None)
    player_media_status = MagicMock(images=None)

    # Player has no state, group is playing -> Should forward calls to group
    group_media_status.player_is_playing = True
    group_media_status_cb(str(FakeGroupUUID), group_media_status)
    await common.async_media_play(hass, entity_id)
    grp_media = mz_mock.get_multizone_mediacontroller(str(FakeGroupUUID))
    assert grp_media.play.called
    assert not chromecast.media_controller.play.called

    # Player is paused, group is playing -> Should not forward
    player_media_status.player_is_playing = False
    player_media_status.player_is_paused = True
    media_status_cb(player_media_status)
    await common.async_media_pause(hass, entity_id)
    grp_media = mz_mock.get_multizone_mediacontroller(str(FakeGroupUUID))
    assert not grp_media.pause.called
    assert chromecast.media_controller.pause.called

    # Player is in unknown state, group is playing -> Should forward to group
    player_media_status.player_state = "UNKNOWN"
    media_status_cb(player_media_status)
    await common.async_media_stop(hass, entity_id)
    grp_media = mz_mock.get_multizone_mediacontroller(str(FakeGroupUUID))
    assert grp_media.stop.called
    assert not chromecast.media_controller.stop.called

    # Verify play_media is not forwarded
    await common.async_play_media(
        hass, "music", "http://example.com/best.mp3", entity_id
    )
    assert not grp_media.play_media.called
    assert not chromecast.media_controller.play_media.called
    quick_play_mock.assert_called_once_with(
        chromecast,
        "default_media_receiver",
        {"media_id": "http://example.com/best.mp3", "media_type": "music"},
    )


@pytest.mark.usefixtures("mock_tts_cache_dir")
async def test_failed_cast_on_idle(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test no warning when unless player went idle with reason "ERROR"."""
    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, _, media_status_cb = get_status_callbacks(chromecast)

    media_status = MagicMock(images=None)
    media_status.player_is_idle = False
    media_status.idle_reason = "ERROR"
    media_status.content_id = "http://example.com:8123/tts.mp3"
    media_status_cb(media_status)
    assert "Failed to cast media" not in caplog.text

    media_status = MagicMock(images=None)
    media_status.player_is_idle = True
    media_status.idle_reason = "Other"
    media_status.content_id = "http://example.com:8123/tts.mp3"
    media_status_cb(media_status)
    assert "Failed to cast media" not in caplog.text

    media_status = MagicMock(images=None)
    media_status.player_is_idle = True
    media_status.idle_reason = "ERROR"
    media_status.content_id = "http://example.com:8123/tts.mp3"
    media_status_cb(media_status)
    assert "Failed to cast media http://example.com:8123/tts.mp3." in caplog.text


@pytest.mark.usefixtures("mock_tts_cache_dir")
async def test_failed_cast_other_url(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test warning when casting from internal_url fails."""
    await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, tts.DOMAIN, {})

    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, _, media_status_cb = get_status_callbacks(chromecast)

    media_status = MagicMock(images=None)
    media_status.player_is_idle = True
    media_status.idle_reason = "ERROR"
    media_status.content_id = "http://example.com:8123/tts.mp3"
    media_status_cb(media_status)
    assert "Failed to cast media http://example.com:8123/tts.mp3." in caplog.text


@pytest.mark.usefixtures("mock_tts_cache_dir")
async def test_failed_cast_internal_url(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test warning when casting from internal_url fails."""
    await async_setup_component(hass, "homeassistant", {})
    await async_process_ha_core_config(
        hass,
        {"internal_url": "http://example.local:8123"},
    )
    assert await async_setup_component(hass, tts.DOMAIN, {})

    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, _, media_status_cb = get_status_callbacks(chromecast)

    media_status = MagicMock(images=None)
    media_status.player_is_idle = True
    media_status.idle_reason = "ERROR"
    media_status.content_id = "http://example.local:8123/tts.mp3"
    media_status_cb(media_status)
    assert (
        "Failed to cast media http://example.local:8123/tts.mp3 from internal_url"
        in caplog.text
    )


@pytest.mark.usefixtures("mock_tts_cache_dir")
async def test_failed_cast_external_url(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test warning when casting from external_url fails."""
    await async_setup_component(hass, "homeassistant", {})
    await async_process_ha_core_config(
        hass,
        {"external_url": "http://example.com:8123"},
    )
    assert await async_setup_component(hass, tts.DOMAIN, {})

    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, _, media_status_cb = get_status_callbacks(chromecast)

    media_status = MagicMock(images=None)
    media_status.player_is_idle = True
    media_status.idle_reason = "ERROR"
    media_status.content_id = "http://example.com:8123/tts.mp3"
    media_status_cb(media_status)
    assert (
        "Failed to cast media http://example.com:8123/tts.mp3 from external_url"
        in caplog.text
    )


async def test_disconnect_on_stop(hass: HomeAssistant) -> None:
    """Test cast device disconnects socket on stop."""
    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert chromecast.disconnect.call_count == 1
    assert hass.states.get("media_player.speaker").state == STATE_UNAVAILABLE


async def test_disable_entity_does_not_write_state(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabling the entity doesn't write its state while it is removed."""
    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)

    entity_registry.async_update_entity(
        "media_player.speaker", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert chromecast.disconnect.call_count == 1
    assert hass.states.get("media_player.speaker") is None
    assert "incorrectly being triggered" not in caplog.text


async def test_stop_listener_removed_with_entity(hass: HomeAssistant) -> None:
    """Test the stop listener is removed when the entity is removed."""
    info = get_fake_chromecast_info()
    await async_setup_media_player_cast(hass, info)
    stop_listeners = hass.bus.async_listeners()[EVENT_HOMEASSISTANT_STOP]

    entity = hass.data[MP_DOMAIN].get_entity("media_player.speaker")
    await entity.async_remove()
    await hass.async_block_till_done()

    assert (
        hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)
        == stop_listeners - 1
    )


@pytest.mark.no_fail_on_log_exception
async def test_invalid_cast_platform(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we can play media through a cast platform."""
    cast_platform_mock = Mock()
    del cast_platform_mock.async_get_media_browser_root_object
    del cast_platform_mock.async_browse_media
    del cast_platform_mock.async_play_media
    mock_platform(hass, "test.cast", cast_platform_mock)

    await async_setup_component(hass, "test", {"test": {}})
    await hass.async_block_till_done()

    info = get_fake_chromecast_info()
    await async_setup_media_player_cast(hass, info)

    # Cast platforms are loaded lazily on first use
    entry = hass.config_entries.async_entries("cast")[0]
    await entry.runtime_data.cast_platforms.async_get_platforms()

    assert "Invalid cast platform <Mock id" in caplog.text


async def test_cast_platform_play_media(
    hass: HomeAssistant, quick_play_mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we can play media through a cast platform."""
    entity_id = "media_player.speaker"

    _can_play = True

    def can_play(*args):
        return _can_play

    cast_platform_mock = Mock(
        async_get_media_browser_root_object=AsyncMock(return_value=[]),
        async_browse_media=AsyncMock(return_value=None),
        async_play_media=AsyncMock(side_effect=can_play),
    )
    mock_platform(hass, "test.cast", cast_platform_mock)

    await async_setup_component(hass, "test", {"test": {}})
    await hass.async_block_till_done()

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    assert "Invalid cast platform <Mock id" not in caplog.text
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # This will play using the cast platform
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "audio",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "best.mp3",
            MediaPlayerServiceArgument.EXTRA: {"metadata": {"metadatatype": 3}},
        },
        blocking=True,
    )

    # Assert the media player attempt to play media through the cast platform
    cast_platform_mock.async_play_media.assert_called_once_with(
        hass, entity_id, chromecast, "audio", "best.mp3"
    )

    # Assert pychromecast is not used to play media
    chromecast.media_controller.play_media.assert_not_called()
    quick_play_mock.assert_not_called()

    # This will not play using the cast platform
    _can_play = False
    cast_platform_mock.async_play_media.reset_mock()
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "audio",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "http://example.com/best.mp3",
            MediaPlayerServiceArgument.EXTRA: {"metadata": {"metadatatype": 3}},
        },
        blocking=True,
    )

    # Assert the media player attempt to play media through the cast platform
    cast_platform_mock.async_play_media.assert_called_once_with(
        hass, entity_id, chromecast, "audio", "http://example.com/best.mp3"
    )

    # Assert pychromecast is used to play media
    chromecast.media_controller.play_media.assert_not_called()
    quick_play_mock.assert_called()


async def test_cast_platform_browse_media(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can play media through a cast platform."""
    cast_platform_mock = Mock(
        async_get_media_browser_root_object=AsyncMock(
            return_value=[
                BrowseMedia(
                    title="Spotify",
                    media_class=MediaClass.APP,
                    media_content_id="",
                    media_content_type="spotify",
                    thumbnail="/api/brands/integration/spotify/logo.png",
                    can_play=False,
                    can_expand=True,
                )
            ]
        ),
        async_browse_media=AsyncMock(
            return_value=BrowseMedia(
                title="Spotify Favourites",
                media_class=MediaClass.PLAYLIST,
                media_content_id="",
                media_content_type="spotify",
                can_play=True,
                can_expand=False,
            )
        ),
        async_play_media=AsyncMock(return_value=False),
    )
    mock_platform(hass, "test.cast", cast_platform_mock)

    await async_setup_component(hass, "test", {"test": {}})
    await async_setup_component(hass, "media_source", {"media_source": {}})
    await hass.async_block_till_done()

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.speaker",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    expected_child = {
        "title": "Spotify",
        "media_class": "app",
        "media_content_type": "spotify",
        "media_content_id": "",
        "can_play": False,
        "can_expand": True,
        "can_search": False,
        "search_media_classes": None,
        "thumbnail": "/api/brands/integration/spotify/logo.png",
        "children_media_class": None,
    }
    assert expected_child in response["result"]["children"]

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 2,
            "type": "media_player/browse_media",
            "entity_id": "media_player.speaker",
            "media_content_id": "",
            "media_content_type": "spotify",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    expected_response = {
        "title": "Spotify Favourites",
        "media_class": "playlist",
        "media_content_type": "spotify",
        "media_content_id": "",
        "can_play": True,
        "can_expand": False,
        "can_search": False,
        "search_media_classes": None,
        "children_media_class": None,
        "thumbnail": None,
        "children": [],
        "not_shown": 0,
    }
    assert response["result"] == expected_response


async def test_cast_platform_play_media_local_media(
    hass: HomeAssistant, quick_play_mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we process data when playing local media."""
    entity_id = "media_player.speaker"
    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)

    # Bring Chromecast online
    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # This will play using the cast platform
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "application/vnd.apple.mpegurl",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "/api/hls/bla/master_playlist.m3u8",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Assert we added extra play information
    quick_play_mock.assert_called()
    app_data = quick_play_mock.call_args[0][2]

    assert not app_data["media_id"].startswith("/")
    assert "authSig" in yarl.URL(app_data["media_id"]).query
    assert app_data["media_type"] == "application/vnd.apple.mpegurl"
    assert app_data["stream_type"] == "LIVE"
    assert app_data["media_info"] == {
        "hlsVideoSegmentFormat": "fmp4",
    }

    quick_play_mock.reset_mock()

    # Test not appending if we have a signature
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: entity_id,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "application/vnd.apple.mpegurl",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                f"{network.get_url(hass)}/api/hls/bla/master_playlist.m3u8?token=bla"
            ),
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Assert we added extra play information
    quick_play_mock.assert_called()
    app_data = quick_play_mock.call_args[0][2]
    # No authSig appended
    assert (
        app_data["media_id"]
        == f"{network.get_url(hass)}/api/hls/bla/master_playlist.m3u8?token=bla"
    )


SPEAKER = "media_player.speaker"
FRONT_DOOR = "camera.front_door"
HLS_ONLY = "camera.hls_only"
SHOW_CAMERA_DATA = {"entity_id": SPEAKER, "camera_entity_id": FRONT_DOOR}
CAMERA_MEDIA_ID = f"media-source://camera/{FRONT_DOOR}"
HLS_TYPE = "application/vnd.apple.mpegurl"
SONG_URL = "http://example.com/song.mp3"


class WebRTCCamera(camera.Camera):
    """A camera with native WebRTC."""

    _attr_name = "Front door"
    _attr_supported_features = camera.CameraEntityFeature.STREAM

    def __init__(self) -> None:
        """Initialize the camera."""
        super().__init__()
        self.offer_error: HomeAssistantError | None = None

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Answer an offer, or fail it."""
        if self.offer_error:
            raise self.offer_error
        send_message(WebRTCAnswer("answer-sdp"))

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Ignore the candidates of the receiver."""


class HLSCamera(camera.Camera):
    """A camera that can only stream over HLS."""

    _attr_name = "HLS only"
    _attr_supported_features = camera.CameraEntityFeature.STREAM


@pytest.fixture
async def webrtc_camera(hass: HomeAssistant) -> WebRTCCamera:
    """Set up `camera.front_door`, which has WebRTC, and `camera.hls_only`."""
    domain = "test"
    front_door = WebRTCCamera()

    async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.CAMERA])

    entry = MockConfigEntry(domain=domain)
    entry.add_to_hass(hass)
    mock_integration(hass, MockModule(domain, async_setup_entry=async_setup_entry))
    setup_test_component_platform(
        hass, camera.DOMAIN, [front_door, HLSCamera()], from_config_entry=True
    )
    mock_platform(hass, f"{domain}.config_flow", Mock())
    with mock_config_flow(domain, ConfigFlow):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return front_door


async def _async_setup_camera_cast(
    hass: HomeAssistant, cast_type: str = CAST_TYPE_CHROMECAST
) -> MagicMock:
    """Set up an online Cast device."""
    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)
    _, conn_status_cb, _ = get_status_callbacks(chromecast)
    chromecast.cast_type = cast_type
    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)
    return chromecast


def _patch_resolve_hls() -> AbstractContextManager[MagicMock]:
    """Patch the media source to resolve a camera to an HLS stream."""
    return patch(
        "homeassistant.components.cast.media_player.media_source.async_resolve_media",
        return_value=PlayMedia("/api/hls/token/master_playlist.m3u8", HLS_TYPE),
    )


class _Receiver:
    """The Home Assistant receiver app of a Chromecast, as pychromecast shows it."""

    def __init__(self, hass: HomeAssistant, chromecast: MagicMock) -> None:
        """Initialize the receiver, which is not running."""
        self._hass = hass
        self.chromecast = chromecast
        self.controllers: list[CastWebRTCController] = []
        self.registered: set[CastWebRTCController] = set()
        self.sent: list[dict[str, Any]] = []
        self.launched = threading.Event()
        self._sent = threading.Condition()
        self._seen: Counter[str] = Counter()
        self.launch_callback: Callable[[bool, dict | None], None] | None = None
        self.socket_client = MagicMock()
        self.socket_client.app_namespaces = []
        self.socket_client.receiver_controller.launch_app.side_effect = self._launch_app
        self.socket_client.send_app_message.side_effect = self._send_app_message
        chromecast.register_handler.side_effect = self.register_handler
        chromecast.unregister_handler.side_effect = self.unregister_handler

    @property
    def controller(self) -> CastWebRTCController:
        """Return the newest controller."""
        return self.controllers[-1]

    @property
    def running(self) -> bool:
        """Return if the receiver app is up."""
        return WEBRTC_NAMESPACE in self.socket_client.app_namespaces

    def register_handler(self, handler: BaseController) -> None:
        """Register a controller, like pychromecast does."""
        if isinstance(handler, CastWebRTCController):
            # Overlapping calls are only safe while this runs on the event loop.
            asyncio.get_running_loop()
            self.controllers.append(handler)
            self.registered.add(handler)
        handler.registered(self.socket_client)

    def unregister_handler(self, handler: BaseController) -> None:
        """Unregister a controller, like pychromecast does."""
        self.registered.discard(handler)
        handler.unregistered()

    def _launch_app(
        self,
        app_id: str,
        *,
        force_launch: bool = False,
        callback_function: Callable[[bool, dict | None], None] | None = None,
    ) -> None:
        self.launch_callback = callback_function
        self.launched.set()

    def _send_app_message(self, namespace: str, data: dict[str, Any]) -> None:
        assert namespace == WEBRTC_NAMESPACE
        with self._sent:
            self.sent.append(data)
            self._sent.notify_all()

    def _wait_for_message(self, message_type: str) -> None:
        def count() -> int:
            return sum(msg["type"] == message_type for msg in self.sent)

        with self._sent:
            assert self._sent.wait_for(lambda: count() > self._seen[message_type], 5)
            self._seen[message_type] = count()

    async def _async_wait_launch(self) -> None:
        assert await self._hass.async_add_executor_job(self.launched.wait, 5)
        self.launched.clear()

    async def async_wait_message(self, message_type: str) -> None:
        """Wait for a message of this type the test hasn't seen yet."""
        await self._hass.async_add_executor_job(self._wait_for_message, message_type)

    def say(self, **message: Any) -> None:
        """Send a message of the receiver to the newest controller."""
        starts = [msg for msg in self.sent if msg["type"] == "start"]
        self.controller.receive_message(
            MagicMock(), {"session_id": starts[-1]["session_id"], **message}
        )

    async def async_app_started(self) -> None:
        """Let the launched app come up, so the stream starts."""
        await self._async_wait_launch()
        self.socket_client.app_namespaces = [WEBRTC_NAMESPACE]
        self.controller.channel_connected()
        await self.async_wait_message("start")

    async def async_playing(self) -> None:
        """Let the camera answer the receiver, which shows the first frame."""
        self.say(type="offer", sdp="offer-sdp")
        await self.async_wait_message("answer")
        self.say(type="playing")

    async def async_cast(self, cast: asyncio.Task[None]) -> None:
        """Run a cast, with the receiver showing the camera at the end."""
        if self.running:
            await self.async_wait_message("start")
        else:
            await self.async_app_started()
        await self.async_playing()
        await cast

    async def async_failed(self) -> None:
        """Let the receiver start and give up on the connection."""
        await self.async_app_started()
        self.say(type="failed", reason="ice_connection_failed")

    async def async_launch_refused(self) -> None:
        """Let the device refuse to launch the app."""
        await self._async_wait_launch()
        assert self.launch_callback
        self.launch_callback(False, None)

    def closed(self) -> None:
        """Let the receiver app close."""
        self.socket_client.app_namespaces = []
        self.controller.channel_disconnected()


@pytest.fixture
async def receiver(hass: HomeAssistant, webrtc_camera: WebRTCCamera) -> _Receiver:
    """Return the receiver of a Chromecast, with the test cameras set up."""
    return _Receiver(hass, await _async_setup_camera_cast(hass))


def _show_camera(hass: HomeAssistant) -> asyncio.Task[None]:
    """Start `cast.show_camera`, which returns once the camera plays."""
    return hass.async_create_background_task(
        hass.services.async_call(
            "cast", "show_camera", SHOW_CAMERA_DATA, blocking=True
        ),
        "show_camera",
    )


async def _async_play_media(
    hass: HomeAssistant,
    media_id: str = CAMERA_MEDIA_ID,
    media_type: str = HLS_TYPE,
    extra: dict[str, str] | None = None,
) -> None:
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: SPEAKER,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_type,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_id,
            MediaPlayerServiceArgument.EXTRA: extra or {},
        },
        blocking=True,
    )


def _play_camera(
    hass: HomeAssistant, extra: dict[str, str] | None = None
) -> asyncio.Task[None]:
    """Start playing the camera media source, which returns once it plays."""
    return hass.async_create_background_task(
        _async_play_media(hass, extra=extra), "play_camera"
    )


async def test_show_camera(hass: HomeAssistant, receiver: _Receiver) -> None:
    """Test streaming a camera over WebRTC with the Home Assistant receiver."""
    await receiver.async_cast(_show_camera(hass))
    first = receiver.controller
    assert first.is_streaming
    launch_app = receiver.socket_client.receiver_controller.launch_app
    launch_app.assert_called_once()

    # A new camera replaces the one that is streaming, in the running app.
    await receiver.async_cast(_show_camera(hass))
    assert receiver.controller is not first
    assert receiver.controller.is_streaming
    assert not first.is_streaming
    assert receiver.registered == {receiver.controller}
    launch_app.assert_called_once()
    assert [msg["type"] for msg in receiver.sent].count("start") == 2


@pytest.mark.usefixtures("webrtc_camera")
@pytest.mark.parametrize(
    ("cast_type", "camera_id"),
    [
        (CAST_TYPE_CHROMECAST, HLS_ONLY),
        (CAST_TYPE_AUDIO, FRONT_DOOR),
    ],
)
async def test_show_camera_not_supported(
    hass: HomeAssistant, cast_type: str, camera_id: str
) -> None:
    """Test a camera or a device that can't do WebRTC."""
    chromecast = await _async_setup_camera_cast(hass, cast_type)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "cast",
            "show_camera",
            {"entity_id": SPEAKER, "camera_entity_id": camera_id},
            blocking=True,
        )

    assert err.value.translation_key == "webrtc_not_supported"
    chromecast.register_handler.assert_not_called()


async def test_show_camera_requires_a_camera(hass: HomeAssistant) -> None:
    """Test only a camera entity can be shown."""
    await _async_setup_camera_cast(hass)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            "cast",
            "show_camera",
            {"entity_id": SPEAKER, "camera_entity_id": "light.kitchen"},
            blocking=True,
        )


async def test_play_media_camera_webrtc(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a camera media source is streamed over WebRTC."""
    with patch(
        "homeassistant.components.cast.media_player.media_source.async_resolve_media"
    ) as resolve_media:
        await receiver.async_cast(_play_camera(hass))

    resolve_media.assert_not_called()
    quick_play_mock.assert_not_called()
    assert receiver.controller.is_streaming


async def test_play_media_camera_failed_after_replaced(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a camera that fails after a newer one took over leaves it alone."""

    def fail_while_replaced(handler: BaseController) -> None:
        # The receiver's message was on its way when the newer camera took over.
        receiver.say(type="failed", reason="ice_connection_failed")
        receiver.unregister_handler(handler)

    with _patch_resolve_hls():
        first = _play_camera(hass)
        await receiver.async_app_started()
        first_controller = receiver.controller

        receiver.chromecast.unregister_handler.side_effect = fail_while_replaced
        second = _show_camera(hass)
        await first
        await receiver.async_cast(second)

    # The HLS player would have replaced the newer camera's receiver.
    quick_play_mock.assert_not_called()
    receiver.chromecast.unregister_handler.assert_called_once_with(first_controller)
    assert receiver.registered == {receiver.controller}


async def test_play_media_camera_replaced_while_starting(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a camera replaced while it starts doesn't fall back to HLS."""
    first = _play_camera(hass)
    await receiver.async_app_started()
    first_controller = receiver.controller

    second = _play_camera(hass)
    await first
    await receiver.async_cast(second)

    # The HLS player would have replaced the newer camera's receiver.
    quick_play_mock.assert_not_called()
    receiver.chromecast.unregister_handler.assert_called_once_with(first_controller)


async def test_show_camera_overlapping_calls(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test overlapping calls leave only the newest camera registered."""
    first = _show_camera(hass)
    second = _show_camera(hass)

    await first
    await receiver.async_cast(second)

    assert receiver.registered == {receiver.controller}


async def test_show_camera_cancelled(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a cancelled call drops its camera, and is not a failure."""
    cast = _show_camera(hass)
    await receiver.async_app_started()
    cancelled = receiver.controller

    cast.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cast
    receiver.chromecast.unregister_handler.assert_called_once_with(cancelled)

    await receiver.async_cast(_play_camera(hass))
    quick_play_mock.assert_not_called()


async def test_show_camera_cancelled_after_replaced(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test cancelling a replaced call keeps track of the newer camera."""
    first = _show_camera(hass)
    second = _show_camera(hass)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    await receiver.async_cast(second)
    await receiver.async_cast(_show_camera(hass))

    assert receiver.registered == {receiver.controller}


@pytest.mark.parametrize(
    "fail_device",
    [
        pytest.param(_Receiver.async_failed, id="receiver_failed"),
        pytest.param(_Receiver.async_launch_refused, id="launch_refused"),
    ],
)
async def test_play_media_camera_retry_after_failure(
    hass: HomeAssistant,
    receiver: _Receiver,
    quick_play_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    fail_device: Callable[[_Receiver], Awaitable[None]],
) -> None:
    """Test WebRTC is skipped for a while after it failed on a device."""
    with _patch_resolve_hls():
        first = _play_camera(hass)
        await fail_device(receiver)
        await first
        assert quick_play_mock.call_count == 1

        await _async_play_media(hass)
        assert len(receiver.controllers) == 1
        assert quick_play_mock.call_count == 2

        freezer.tick(timedelta(minutes=11))
        await receiver.async_cast(_play_camera(hass))

    assert len(receiver.controllers) == 2
    assert quick_play_mock.call_count == 2


async def test_show_camera_success_ends_hls_only_period(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a camera that streams over WebRTC lifts the HLS-only period."""
    with _patch_resolve_hls():
        first = _play_camera(hass)
        await receiver.async_failed()
        await first
        await receiver.async_cast(_show_camera(hass))
        await receiver.async_cast(_play_camera(hass))

    assert len(receiver.controllers) == 3
    assert quick_play_mock.call_count == 1


async def test_show_camera_streaming_state(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test the player follows the camera, pause and play, and stop ends it."""
    chromecast = receiver.chromecast
    cast_status_cb, _, _ = get_status_callbacks(chromecast)
    chromecast.app_id = "B45F4572"
    cast_status = MagicMock()
    cast_status.volume_level = 0.5
    cast_status.volume_muted = False
    cast_status_cb(cast_status)
    await hass.async_block_till_done()

    cast = _show_camera(hass)
    await receiver.async_app_started()
    state = hass.states.get(SPEAKER)
    assert state.state == "idle"
    assert not state.attributes["supported_features"] & MediaPlayerEntityFeature.STOP
    assert "media_title" not in state.attributes

    await receiver.async_playing()
    await cast
    state = hass.states.get(SPEAKER)
    assert state.state == "playing"
    controls = (
        MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.STOP
    )
    assert state.attributes["supported_features"] & controls == controls
    assert state.attributes["media_title"] == "Front door"
    assert state.attributes["media_content_id"] == CAMERA_MEDIA_ID
    assert state.attributes["media_content_type"] == "video"

    for service, message, expected_state in (
        (MediaPlayerService.MEDIA_PAUSE, "pause", "paused"),
        (MediaPlayerService.MEDIA_PLAY, "play", "playing"),
    ):
        await hass.services.async_call(
            media_player.DOMAIN, service, {TargetKey.ENTITY_ID: SPEAKER}, blocking=True
        )
        await hass.async_block_till_done()
        assert receiver.sent[-1]["type"] == message
        assert hass.states.get(SPEAKER).state == expected_state
    chromecast.media_controller.pause.assert_not_called()

    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.MEDIA_STOP,
        {TargetKey.ENTITY_ID: SPEAKER},
        blocking=True,
    )
    chromecast.quit_app.assert_called_once_with()

    receiver.closed()
    await hass.async_block_till_done()
    state = hass.states.get(SPEAKER)
    assert state.state == "idle"
    assert "media_title" not in state.attributes


async def test_play_media_camera_media_info(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test the player shows the title and picture the media browser sends."""
    receiver.chromecast.app_id = "B45F4572"

    await receiver.async_cast(
        _play_camera(
            hass,
            {"title": "Doorbell", "thumb": f"/api/camera_proxy/{FRONT_DOOR}"},
        )
    )

    state = hass.states.get(SPEAKER)
    assert state.attributes["media_title"] == "Doorbell"
    assert state.attributes["entity_picture"] == f"/api/camera_proxy/{FRONT_DOOR}"


async def test_show_camera_failed_while_streaming(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test a camera that fails to replace a streaming one updates the player."""
    receiver.chromecast.app_id = "B45F4572"
    await receiver.async_cast(_show_camera(hass))
    assert hass.states.get(SPEAKER).state == "playing"

    second = _show_camera(hass)
    await receiver.async_wait_message("start")
    receiver.say(type="failed", reason="ice_connection_failed")
    with pytest.raises(HomeAssistantError):
        await second

    assert hass.states.get(SPEAKER).state == "idle"


async def test_show_camera_launch_fails(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test a receiver that can't be launched is dropped."""
    launch_app = receiver.socket_client.receiver_controller.launch_app
    launch_app.side_effect = PyChromecastError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "cast", "show_camera", SHOW_CAMERA_DATA, blocking=True
        )

    receiver.chromecast.unregister_handler.assert_called_once_with(receiver.controller)
    assert not receiver.sent


async def test_play_media_camera_without_webrtc(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a camera that has no WebRTC plays over HLS."""
    with _patch_resolve_hls():
        await _async_play_media(hass, f"media-source://camera/{HLS_ONLY}")

    receiver.chromecast.register_handler.assert_not_called()
    app_data = quick_play_mock.call_args[0][2]
    assert "/api/hls/token/master_playlist.m3u8" in app_data["media_id"]
    assert app_data["stream_type"] == "LIVE"


async def test_play_media_camera_receiver_closed(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a receiver that closes before the first frame is dropped for HLS."""
    with _patch_resolve_hls():
        cast = _play_camera(hass)
        await receiver.async_app_started()
        receiver.closed()
        await cast

    receiver.chromecast.register_handler.assert_called_once()
    receiver.chromecast.unregister_handler.assert_called_once()
    app_data = quick_play_mock.call_args[0][2]
    assert "/api/hls/token/master_playlist.m3u8" in app_data["media_id"]
    assert app_data["stream_type"] == "LIVE"


async def test_play_media_camera_receiver_without_webrtc(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test a receiver that never signals is dropped for HLS."""
    with (
        _patch_resolve_hls(),
        patch("homeassistant.components.cast.webrtc.START_TIMEOUT", 0),
    ):
        await _async_play_media(hass)

    receiver.chromecast.unregister_handler.assert_called_once()
    assert not receiver.sent
    app_data = quick_play_mock.call_args[0][2]
    assert "/api/hls/token/master_playlist.m3u8" in app_data["media_id"]


async def test_play_media_not_a_camera(
    hass: HomeAssistant, receiver: _Receiver, quick_play_mock: MagicMock
) -> None:
    """Test other media sources don't use WebRTC."""
    with patch(
        "homeassistant.components.cast.media_player.media_source.async_resolve_media",
        return_value=PlayMedia(SONG_URL, "audio/mp3"),
    ):
        await _async_play_media(
            hass, "media-source://media_source/local/song.mp3", "audio/mp3"
        )

    receiver.chromecast.register_handler.assert_not_called()
    quick_play_mock.assert_called_once()


async def test_show_camera_device_gone_while_starting(
    hass: HomeAssistant, receiver: _Receiver
) -> None:
    """Test a device that goes away while its camera starts."""
    cast = _show_camera(hass)
    await receiver.async_app_started()
    hass.data[media_player.DATA_COMPONENT].get_entity(SPEAKER)._invalidate()

    receiver.closed()
    with pytest.raises(HomeAssistantError) as err:
        await cast

    assert err.value.translation_key == "webrtc_failed"
    receiver.chromecast.unregister_handler.assert_not_called()


async def test_play_media_camera_failure_of_the_camera(
    hass: HomeAssistant,
    receiver: _Receiver,
    quick_play_mock: MagicMock,
    webrtc_camera: WebRTCCamera,
) -> None:
    """Test a camera that fails doesn't keep the device from using WebRTC."""
    webrtc_camera.offer_error = HomeAssistantError("no stream source")
    sent_before_unregister: list[str] = []
    add_executor_job = hass.async_add_executor_job

    async def busy_executor_job(target: Callable[..., Any], *args: Any) -> Any:
        # As on a busy executor: the job starts after the loop has moved on.
        for _ in range(10):
            await asyncio.sleep(0)
        return await add_executor_job(target, *args)

    def unregister(handler: BaseController) -> None:
        sent_before_unregister.extend(message["type"] for message in receiver.sent)
        receiver.unregister_handler(handler)

    receiver.chromecast.unregister_handler.side_effect = unregister

    with _patch_resolve_hls():
        with patch.object(
            hass,
            "async_add_executor_job",
            lambda *job: hass.async_create_task(busy_executor_job(*job)),
        ):
            first = _play_camera(hass)
            await receiver.async_app_started()
            receiver.say(type="offer", sdp="offer-sdp")
            await first
        assert quick_play_mock.call_count == 1

        webrtc_camera.offer_error = None
        await receiver.async_cast(_play_camera(hass))

    assert len(receiver.controllers) == 2
    assert quick_play_mock.call_count == 1
    # The receiver only ends the failed stream if it hears of the camera's error.
    assert "error" in sent_before_unregister


async def _async_take_over_with_media(hass: HomeAssistant) -> None:
    await _async_play_media(hass, SONG_URL, "audio/mp3")


async def _async_turn_off(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        media_player.DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: SPEAKER},
        blocking=True,
    )


async def _async_show_view(hass: HomeAssistant) -> None:
    shown = threading.Event()
    with patch(
        "homeassistant.components.cast.media_player.HomeAssistantController"
    ) as controller:
        controller.return_value.show_lovelace_view.side_effect = lambda *_: shown.set()
        async_dispatcher_send(
            hass,
            SIGNAL_HASS_CAST_SHOW_VIEW,
            HomeAssistantControllerData(
                hass_url="url",
                hass_uuid="12341234",
                client_id="client_id_1234",
                refresh_token="refresh_token_1234",
            ),
            SPEAKER,
            "view_path",
            "url_path",
        )
        # The signal's handler runs in the executor.
        assert await hass.async_add_executor_job(shown.wait, 5)


@pytest.mark.parametrize(
    ("take_over", "played"),
    [
        pytest.param(_async_take_over_with_media, [SONG_URL], id="play_media"),
        pytest.param(_async_turn_off, [], id="turn_off"),
        pytest.param(_async_show_view, [], id="show_lovelace_view"),
    ],
)
async def test_play_media_camera_failed_after_device_taken_over(
    hass: HomeAssistant,
    receiver: _Receiver,
    quick_play_mock: MagicMock,
    take_over: Callable[[HomeAssistant], Awaitable[None]],
    played: list[str],
) -> None:
    """Test a camera that fails doesn't play HLS after the device was taken over."""
    camera_call = _play_camera(hass)
    await receiver.async_app_started()
    await take_over(hass)

    receiver.closed()
    await camera_call

    assert [
        call.args[2]["media_id"] for call in quick_play_mock.call_args_list
    ] == played


@pytest.mark.parametrize(
    "take_over",
    [
        pytest.param(_async_take_over_with_media, id="play_media"),
        pytest.param(_async_turn_off, id="turn_off"),
        pytest.param(_async_show_view, id="show_lovelace_view"),
    ],
)
async def test_play_media_camera_failure_after_device_taken_over_not_remembered(
    hass: HomeAssistant,
    receiver: _Receiver,
    take_over: Callable[[HomeAssistant], Awaitable[None]],
) -> None:
    """Test a failure caused by taking the device over doesn't skip WebRTC later."""
    camera_call = _play_camera(hass)
    await receiver.async_app_started()
    await take_over(hass)
    receiver.say(type="failed", reason="ice_connection_failed")
    await camera_call

    await receiver.async_cast(_play_camera(hass))

    assert len(receiver.controllers) == 2


async def test_ha_cast(hass: HomeAssistant, ha_controller_mock) -> None:
    """Test Home Assistant cast."""
    entity_id = "media_player.speaker"

    info = get_fake_chromecast_info()

    chromecast, _ = await async_setup_media_player_cast(hass, info)
    chromecast.cast_type = pychromecast.const.CAST_TYPE_CHROMECAST
    ha_controller = MagicMock()
    ha_controller_mock.return_value = ha_controller

    # Test show view signal for other entity is ignored
    controller_data = HomeAssistantControllerData(
        hass_url="url",
        hass_uuid="12341234",
        client_id="client_id_1234",
        refresh_token="refresh_token_1234",
    )
    async_dispatcher_send(
        hass,
        SIGNAL_HASS_CAST_SHOW_VIEW,
        controller_data,
        "media_player.other",
        "view_path",
        "url_path",
    )
    await hass.async_block_till_done()
    ha_controller_mock.assert_not_called()

    # Test show view signal is handled
    controller_data = HomeAssistantControllerData(
        hass_url="url",
        hass_uuid="12341234",
        client_id="client_id_1234",
        refresh_token="refresh_token_1234",
    )
    async_dispatcher_send(
        hass,
        SIGNAL_HASS_CAST_SHOW_VIEW,
        controller_data,
        entity_id,
        "view_path",
        "url_path",
    )
    await hass.async_block_till_done()

    ha_controller_mock.assert_called_once_with(
        client_id="client_id_1234",
        hass_url="url",
        hass_uuid="12341234",
        refresh_token="refresh_token_1234",
        unregister=ANY,
    )
    ha_controller.show_lovelace_view.assert_called_once_with("view_path", "url_path")
    chromecast.unregister_handler.assert_not_called()

    # Call unregister callback
    unregister_cb = ha_controller_mock.mock_calls[0][2]["unregister"]
    unregister_cb()
    chromecast.unregister_handler.assert_called_once_with(ha_controller)

    # Test unregister callback called again
    chromecast.unregister_handler.reset_mock()
    unregister_cb()
    chromecast.unregister_handler.assert_not_called()


async def test_entity_media_states_active_app_reported_idle(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity state when app is active but device reports idle (fixes #160814)."""
    entity_id = "media_player.speaker"
    info = get_fake_chromecast_info()
    chromecast, _ = await async_setup_media_player_cast(hass, info)
    cast_status_cb, conn_status_cb, _ = get_status_callbacks(chromecast)

    # Connect the device
    connection_status = MagicMock()
    connection_status.status = "CONNECTED"
    await async_send_connection_status(hass, conn_status_cb, connection_status)

    # Scenario: Custom App is running (e.g. DashCast), but device reports is_idle=True
    chromecast.app_id = "84912283"  # Example Custom App ID

    # Trigger a status update
    cast_status = MagicMock()
    cast_status_cb(cast_status)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "idle"

    # Scenario: Backdrop (Screensaver) is running. Should still be OFF.
    chromecast.app_id = pychromecast.config.APP_BACKDROP

    cast_status_cb(cast_status)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "off"
