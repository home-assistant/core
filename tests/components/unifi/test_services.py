"""UniFi service tests."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import aiounifi
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.unifi.const import CONF_SITE_ID, DOMAIN
from homeassistant.components.unifi.services import UnifiService
from homeassistant.const import ATTR_DEVICE_ID, CONF_HOST, CONF_PORT
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry as dr


@pytest.mark.parametrize(
    "client_payload", [[{"is_wired": False, "mac": "00:00:00:00:00:01"}]]
)
async def test_reconnect_client(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify call to reconnect client is performed as expected."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/stamgr",
    )

    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, client_payload[0]["mac"])},
    )

    await hass.services.async_call(
        DOMAIN,
        UnifiService.RECONNECT_CLIENT,
        service_data={ATTR_DEVICE_ID: device_entry.id},
        blocking=True,
    )
    assert aioclient_mock.call_count == 1


@pytest.mark.usefixtures("config_entry_setup")
async def test_reconnect_non_existent_device(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Verify ServiceValidationError is raised if device does not exist."""
    aioclient_mock.clear_requests()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            UnifiService.RECONNECT_CLIENT,
            service_data={ATTR_DEVICE_ID: "device_entry.id"},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "reconnect_client_device_not_found"
    assert aioclient_mock.call_count == 0


async def test_reconnect_device_without_mac(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify ServiceValidationError is raised if device does not have a known mac."""
    aioclient_mock.clear_requests()

    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        connections={("other connection", "not mac")},
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            UnifiService.RECONNECT_CLIENT,
            service_data={ATTR_DEVICE_ID: device_entry.id},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "reconnect_client_no_mac"
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "client_payload", [[{"is_wired": False, "mac": "00:00:00:00:00:01"}]]
)
async def test_reconnect_client_hub_unavailable(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify no call is made if hub is unavailable."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/stamgr",
    )

    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, client_payload[0]["mac"])},
    )

    with patch(
        "homeassistant.components.unifi.UnifiHub.available", new_callable=PropertyMock
    ) as ws_mock:
        ws_mock.return_value = False
        await hass.services.async_call(
            DOMAIN,
            UnifiService.RECONNECT_CLIENT,
            service_data={ATTR_DEVICE_ID: device_entry.id},
            blocking=True,
        )
    assert aioclient_mock.call_count == 0


async def test_reconnect_client_unknown_mac(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify no call is made if trying to reconnect a mac unknown to hub."""
    aioclient_mock.clear_requests()
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "mac unknown to hub")},
    )

    await hass.services.async_call(
        DOMAIN,
        UnifiService.RECONNECT_CLIENT,
        service_data={ATTR_DEVICE_ID: device_entry.id},
        blocking=True,
    )
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "client_payload", [[{"is_wired": True, "mac": "00:00:00:00:00:01"}]]
)
async def test_reconnect_wired_client(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify no call is made if client is wired."""
    aioclient_mock.clear_requests()
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, client_payload[0]["mac"])},
    )

    await hass.services.async_call(
        DOMAIN,
        UnifiService.RECONNECT_CLIENT,
        service_data={ATTR_DEVICE_ID: device_entry.id},
        blocking=True,
    )
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "mac": "00:00:00:00:00:00",
            },
            {"first_seen": 100, "last_seen": 500, "mac": "00:00:00:00:00:01"},
            {"first_seen": 100, "last_seen": 1100, "mac": "00:00:00:00:00:02"},
            {
                "first_seen": 100,
                "last_seen": 500,
                "fixed_ip": "1.2.3.4",
                "mac": "00:00:00:00:00:03",
            },
            {
                "first_seen": 100,
                "last_seen": 500,
                "hostname": "hostname",
                "mac": "00:00:00:00:00:04",
            },
            {
                "first_seen": 100,
                "last_seen": 500,
                "name": "name",
                "mac": "00:00:00:00:00:05",
            },
        ]
    ],
)
async def test_remove_clients(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify removing different variations of clients work."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/stamgr",
    )

    await hass.services.async_call(DOMAIN, UnifiService.REMOVE_CLIENTS, blocking=True)
    assert aioclient_mock.mock_calls[0][2] == {
        "cmd": "forget-sta",
        "macs": ["00:00:00:00:00:00", "00:00:00:00:00:01"],
    }

    assert await hass.config_entries.async_unload(config_entry_setup.entry_id)


@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "first_seen": 100,
                "last_seen": 500,
                "mac": "00:00:00:00:00:01",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_remove_clients_hub_unavailable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Verify no call is made if UniFi Network is unavailable."""
    aioclient_mock.clear_requests()
    with patch(
        "homeassistant.components.unifi.UnifiHub.available", new_callable=PropertyMock
    ) as ws_mock:
        ws_mock.return_value = False
        await hass.services.async_call(
            DOMAIN, UnifiService.REMOVE_CLIENTS, blocking=True
        )
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "first_seen": 100,
                "last_seen": 1100,
                "mac": "00:00:00:00:00:01",
            }
        ]
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_remove_clients_no_call_on_empty_list(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Verify no call is made if no fitting client has been added to the list."""
    aioclient_mock.clear_requests()
    await hass.services.async_call(DOMAIN, UnifiService.REMOVE_CLIENTS, blocking=True)
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "first_seen": 100,
                "last_seen": 500,
                "mac": "00:00:00:00:00:01",
            }
        ]
    ],
)
async def test_services_handle_unloaded_config_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
    clients_all_payload: dict[str, Any],
) -> None:
    """Verify no call is made if config entry is unloaded."""
    await hass.config_entries.async_unload(config_entry_setup.entry_id)
    await hass.async_block_till_done()

    aioclient_mock.clear_requests()

    await hass.services.async_call(DOMAIN, UnifiService.REMOVE_CLIENTS, blocking=True)
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "client_payload", [[{"is_wired": False, "mac": "00:00:00:00:00:01"}]]
)
async def test_reconnect_client_request_failed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
    client_payload: list[dict[str, Any]],
) -> None:
    """Verify HomeAssistantError is raised when API request fails."""
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, client_payload[0]["mac"])},
    )

    with (
        patch.object(
            config_entry_setup.runtime_data.api,
            "request",
            side_effect=aiounifi.AiounifiException,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            UnifiService.RECONNECT_CLIENT,
            service_data={ATTR_DEVICE_ID: device_entry.id},
            blocking=True,
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "reconnect_client_request_failed"


@pytest.mark.parametrize(
    "clients_all_payload",
    [
        [
            {
                "first_seen": 100,
                "last_seen": 500,
                "mac": "00:00:00:00:00:01",
            }
        ]
    ],
)
async def test_remove_clients_request_failed(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    clients_all_payload: list[dict[str, Any]],
) -> None:
    """Verify HomeAssistantError is raised when API request fails."""
    with (
        patch.object(
            config_entry_setup.runtime_data.api,
            "request",
            side_effect=aiounifi.AiounifiException,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN, UnifiService.REMOVE_CLIENTS, blocking=True
        )
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "remove_clients_request_failed"


async def test_create_backup_console(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify a UniFi OS console gets a console backup, outside the Network proxy."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        "/api/backup/now?destination=local",
        status=204,
    )

    config_entry_setup.runtime_data.api.connectivity.is_unifi_os = True
    await hass.services.async_call(DOMAIN, UnifiService.CREATE_BACKUP, blocking=True)

    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][0] == "post"
    assert aioclient_mock.mock_calls[0][1].path == "/api/backup/now"


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_network_controller(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify a stand-alone UniFi Network controller gets a Network backup."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/backup",
    )

    await hass.services.async_call(DOMAIN, UnifiService.CREATE_BACKUP, blocking=True)

    assert aioclient_mock.call_count == 1


async def test_create_backup_console_falls_back_to_network(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify a Network backup is created if the console backup fails."""
    caplog.set_level("INFO")
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        "/api/backup/now?destination=local",
        status=404,
    )
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/proxy/network/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/backup",
    )

    config_entry_setup.runtime_data.api.connectivity.is_unifi_os = True
    await hass.services.async_call(DOMAIN, UnifiService.CREATE_BACKUP, blocking=True)

    assert aioclient_mock.call_count == 2
    assert "console backup is not available" in caplog.text


async def test_create_backup_console_forbidden(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify a refused console backup is logged before the fallback."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        "/api/backup/now?destination=local",
        status=403,
    )
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/proxy/network/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/backup",
    )

    config_entry_setup.runtime_data.api.connectivity.is_unifi_os = True
    await hass.services.async_call(DOMAIN, UnifiService.CREATE_BACKUP, blocking=True)

    assert aioclient_mock.call_count == 2
    assert "Super Admin" in caplog.text


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_request_failed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Verify an error is raised if no backup could be created."""
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"https://{config_entry_setup.data[CONF_HOST]}:1234"
        f"/api/s/{config_entry_setup.data[CONF_SITE_ID]}/cmd/backup",
        status=500,
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN, UnifiService.CREATE_BACKUP, blocking=True
        )
    assert exc_info.value.translation_key == "create_backup_request_failed"


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_hub_unavailable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Verify no backup is requested from an unavailable hub."""
    aioclient_mock.clear_requests()

    with patch(
        "homeassistant.components.unifi.UnifiHub.available", new_callable=PropertyMock
    ) as ws_mock:
        ws_mock.return_value = False
        await hass.services.async_call(
            DOMAIN, UnifiService.CREATE_BACKUP, blocking=True
        )
    assert aioclient_mock.call_count == 0


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_requires_admin(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_read_only_user: MockUser,
) -> None:
    """Verify only admin users can create a backup."""
    aioclient_mock.clear_requests()

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            UnifiService.CREATE_BACKUP,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )

    assert aioclient_mock.call_count == 0


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_continues_after_failure(hass: HomeAssistant) -> None:
    """Verify the remaining entries get a backup if one entry fails."""
    failing = MagicMock()
    failing.runtime_data.available = True
    failing.runtime_data.api.connectivity.is_unifi_os = False
    failing.runtime_data.api.request = AsyncMock(side_effect=aiounifi.RequestError)
    working = MagicMock()
    working.runtime_data.available = True
    working.runtime_data.api.connectivity.is_unifi_os = False
    working.runtime_data.api.request = AsyncMock()

    with (
        patch.object(
            hass.config_entries,
            "async_loaded_entries",
            return_value=[failing, working],
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN, UnifiService.CREATE_BACKUP, blocking=True
        )

    working.runtime_data.api.request.assert_awaited_once()


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_console_once_for_all_sites(hass: HomeAssistant) -> None:
    """Verify a console backup is only created once for entries on one console."""

    def entry(host: str) -> MagicMock:
        config_entry = MagicMock()
        config_entry.data = {CONF_HOST: host, CONF_PORT: 443}
        config_entry.runtime_data.available = True
        config_entry.runtime_data.api.connectivity.is_unifi_os = True
        config_entry.runtime_data.api.request = AsyncMock()
        return config_entry

    site_1, site_2, other_console = entry("1.2.3.4"), entry("1.2.3.4"), entry("5.6.7.8")

    with patch.object(
        hass.config_entries,
        "async_loaded_entries",
        return_value=[site_1, site_2, other_console],
    ):
        await hass.services.async_call(
            DOMAIN, UnifiService.CREATE_BACKUP, blocking=True
        )

    site_1.runtime_data.api.request.assert_awaited_once()
    site_2.runtime_data.api.request.assert_not_awaited()
    other_console.runtime_data.api.request.assert_awaited_once()


@pytest.mark.usefixtures("config_entry_setup")
async def test_create_backup_timeout(hass: HomeAssistant) -> None:
    """Verify a timeout falls back to a Network backup and then raises."""
    config_entry = MagicMock()
    config_entry.data = {CONF_HOST: "1.2.3.4", CONF_PORT: 443}
    config_entry.runtime_data.available = True
    config_entry.runtime_data.api.connectivity.is_unifi_os = True
    config_entry.runtime_data.api.request = AsyncMock(side_effect=TimeoutError)

    with (
        patch.object(
            hass.config_entries, "async_loaded_entries", return_value=[config_entry]
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN, UnifiService.CREATE_BACKUP, blocking=True
        )

    assert config_entry.runtime_data.api.request.await_count == 2
