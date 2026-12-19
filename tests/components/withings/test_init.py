"""Tests for the Withings component."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import urlparse

from aiohttp import ClientConnectionError
from aiohttp.hdrs import METH_HEAD
from aiowithings import (
    DeviceBattery,
    NotificationCategory,
    WithingsAuthenticationFailedError,
    WithingsConnectionError,
    WithingsError,
    WithingsInvalidParamsError,
    WithingsTooManyRequestsError,
    WithingsUnauthorizedError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_cloud_connection_status,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant import config_entries
from homeassistant.components import cloud
from homeassistant.components.cloud import CloudNotAvailable
from homeassistant.components.webhook import async_generate_url
from homeassistant.components.withings.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_WEBHOOK_ID, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.util import dt as dt_util

from . import (
    call_webhook,
    load_device_fixture,
    load_measurements_fixture,
    prepare_webhook_setup,
    setup_integration,
)
from .conftest import USER_ID, WEBHOOK_ID

from tests.components.cloud import mock_cloud


async def test_data_manager_webhook_subscription(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
) -> None:
    """Test data manager webhook subscriptions."""
    await setup_integration(hass, webhook_config_entry)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert withings.subscribe_notification.call_count == 7

    webhook_url = "https://example.com/api/webhook/55a7335ea8dee830eed4ef8f84cda8f6d80b83af0847dc74032e86120bffed5e"

    withings.subscribe_notification.assert_any_call(
        webhook_url, NotificationCategory.WEIGHT
    )
    withings.subscribe_notification.assert_any_call(
        webhook_url, NotificationCategory.TEMPERATURE
    )
    withings.subscribe_notification.assert_any_call(
        webhook_url, NotificationCategory.PRESSURE
    )
    withings.subscribe_notification.assert_any_call(
        webhook_url, NotificationCategory.ACTIVITY
    )
    withings.subscribe_notification.assert_any_call(
        webhook_url, NotificationCategory.SLEEP
    )

    withings.revoke_notification_configurations.assert_any_call(
        webhook_url, NotificationCategory.IN_BED
    )
    withings.revoke_notification_configurations.assert_any_call(
        webhook_url, NotificationCategory.OUT_BED
    )


async def test_webhook_subscription_polling_config(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test webhook subscriptions not run when polling."""
    await setup_integration(hass, polling_config_entry, False)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert withings.revoke_notification_configurations.call_count == 0
    assert withings.subscribe_notification.call_count == 0
    assert withings.list_notification_configurations.call_count == 0


async def test_head_request(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test we handle head requests Withings sends."""
    await setup_integration(hass, webhook_config_entry)
    client = await hass_client_no_auth()
    webhook_url = async_generate_url(hass, WEBHOOK_ID)

    response = await client.request(
        method=METH_HEAD,
        path=urlparse(webhook_url).path,
    )
    assert response.status == 200


@pytest.mark.parametrize(
    "notification_category",
    [
        pytest.param(NotificationCategory.WEIGHT, id="weight"),
        pytest.param(NotificationCategory.TEMPERATURE, id="temperature"),
        pytest.param(NotificationCategory.PRESSURE, id="pressure"),
    ],
)
async def test_webhooks_request_data(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    notification_category: NotificationCategory,
) -> None:
    """Test calling a webhook requests data."""
    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    client = await hass_client_no_auth()

    assert withings.get_measurement_since.call_count == 0
    assert withings.get_measurement_in_period.call_count == 1

    await call_webhook(
        hass,
        WEBHOOK_ID,
        {"userid": USER_ID, "appli": notification_category},
        client,
    )
    assert withings.get_measurement_since.call_count == 1
    assert withings.get_measurement_in_period.call_count == 1


@pytest.mark.parametrize(
    ("entity_id", "initial_value", "updated_value"),
    [
        pytest.param("sensor.henk_temperature", "40", "37.3", id="temperature"),
        pytest.param(
            "sensor.henk_body_temperature", "40", "37.3", id="body-temperature"
        ),
        pytest.param(
            "sensor.henk_skin_temperature", "20", "35.1", id="skin-temperature"
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_temperature_webhook_updates_sensor(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    initial_value: str,
    updated_value: str,
) -> None:
    """Test a temperature notification updates the existing sensor."""
    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)
    client = await hass_client_no_auth()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == initial_value
    withings.get_measurement_since.assert_not_called()

    withings.get_measurement_since.return_value = load_measurements_fixture(
        "withings/measurements_temperature.json"
    )
    response = await call_webhook(
        hass,
        WEBHOOK_ID,
        {"userid": USER_ID, "appli": NotificationCategory.TEMPERATURE},
        client,
    )

    assert response.message_code == 0
    withings.get_measurement_since.assert_awaited_once()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == updated_value


@pytest.mark.parametrize(
    "error",
    [
        WithingsUnauthorizedError(401),
        WithingsAuthenticationFailedError(500),
    ],
)
async def test_triggering_reauth(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    error: Exception,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test triggering reauth."""
    await setup_integration(hass, polling_config_entry, False)

    withings.get_measurement_since.side_effect = error
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()

    assert len(flows) == 1
    flow = flows[0]
    assert flow["step_id"] == "reauth_confirm"
    assert flow["handler"] == DOMAIN
    assert flow["context"]["source"] == config_entries.SOURCE_REAUTH
    assert "Authentication with Withings failed. Please reauthenticate" in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            WithingsConnectionError("Timeout occurred while connecting to Withings"),
            id="connection_error",
        ),
        pytest.param(
            WithingsError("Unexpected response from Withings"), id="withings_error"
        ),
    ],
)
async def test_update_failed_on_withings_error(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    error: Exception,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a Withings error during a refresh is logged as a failed update."""
    await setup_integration(hass, polling_config_entry, False)

    withings.get_measurement_since.side_effect = error
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        f"Error fetching Withings {USER_ID} measurements data: "
        "An error occurred while fetching data from Withings" in caplog.text
    )
    assert "Unexpected error fetching" not in caplog.text


@pytest.mark.parametrize(
    ("config_entry"),
    [
        MockConfigEntry(
            domain=DOMAIN,
            unique_id="123",
            data={
                "token": {"userid": 123},
                "profile": "henk",
                "use_webhook": False,
                "webhook_id": (
                    "3290798afaebd28519c4883d3d411c7197572e0cc9b8d507471f59a700a61a55"
                ),
            },
        ),
        MockConfigEntry(
            domain=DOMAIN,
            unique_id="123",
            data={
                "token": {"userid": 123},
                "profile": "henk",
                "use_webhook": False,
            },
        ),
    ],
)
async def test_config_flow_upgrade(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test config flow upgrade."""
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(config_entry.entry_id)

    assert entry.unique_id == "123"
    assert entry.data["token"]["userid"] == 123
    assert CONF_WEBHOOK_ID in entry.data


async def test_setup_with_cloudhook(
    hass: HomeAssistant, cloudhook_config_entry: MockConfigEntry, withings: AsyncMock
) -> None:
    """Test if set up with active cloud subscription and cloud hook."""

    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ) as fake_create_cloudhook,
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook"
        ) as fake_delete_cloudhook,
        patch("homeassistant.components.withings.webhook_generate_url"),
    ):
        await setup_integration(hass, cloudhook_config_entry)

        assert cloud.async_active_subscription(hass) is True

        assert (
            hass.config_entries.async_entries(DOMAIN)[0].data["cloudhook_url"]
            == "https://hooks.nabu.casa/ABCD"
        )

        await hass.async_block_till_done()
        assert hass.config_entries.async_entries(DOMAIN)
        fake_create_cloudhook.assert_not_called()

        for config_entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(config_entry.entry_id)
            fake_delete_cloudhook.assert_called_once()

        await hass.async_block_till_done()
        assert not hass.config_entries.async_entries(DOMAIN)


async def test_removing_entry_with_cloud_unavailable(
    hass: HomeAssistant, cloudhook_config_entry: MockConfigEntry, withings: AsyncMock
) -> None:
    """Test handling cloud unavailable when deleting entry."""

    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
            side_effect=CloudNotAvailable(),
        ),
        patch(
            "homeassistant.components.withings.webhook_generate_url",
        ),
    ):
        await setup_integration(hass, cloudhook_config_entry)

        assert cloud.async_active_subscription(hass) is True

        await hass.async_block_till_done()
        assert hass.config_entries.async_entries(DOMAIN)

        for config_entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(config_entry.entry_id)

        await hass.async_block_till_done()
        assert not hass.config_entries.async_entries(DOMAIN)


async def test_setup_with_cloud(
    hass: HomeAssistant,
    webhook_config_entry: MockConfigEntry,
    withings: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test if set up with active cloud subscription."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ) as fake_create_cloudhook,
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook"
        ) as fake_delete_cloudhook,
        patch("homeassistant.components.withings.webhook_generate_url"),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        assert cloud.async_active_subscription(hass) is True
        assert cloud.async_is_connected(hass) is True
        fake_create_cloudhook.assert_called_once()
        fake_delete_cloudhook.assert_called_once()

        assert (
            hass.config_entries.async_entries("withings")[0].data["cloudhook_url"]
            == "https://hooks.nabu.casa/ABCD"
        )

        await hass.async_block_till_done()
        assert hass.config_entries.async_entries(DOMAIN)

        for config_entry in hass.config_entries.async_entries("withings"):
            await hass.config_entries.async_remove(config_entry.entry_id)
            assert fake_delete_cloudhook.call_count == 2

        await hass.async_block_till_done()
        assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize(
    ("url", "expected_message"),
    [
        ("http://example.com", "HTTPS is required"),
        ("https://example.com:444", "port 443 is required"),
    ],
)
async def test_setup_no_webhook(
    hass: HomeAssistant,
    webhook_config_entry: MockConfigEntry,
    withings: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    url: str,
    expected_message: str,
) -> None:
    """Test if set up with cloud link and without https."""
    hass.config.components.add("cloud")
    with (
        patch(
            "homeassistant.helpers.network.get_url",
            return_value="http://example.nabu.casa",
        ),
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.withings.webhook_generate_url"
        ) as mock_async_generate_url,
    ):
        mock_async_generate_url.return_value = url
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        await hass.async_block_till_done()
        mock_async_generate_url.assert_called_once()

    assert expected_message in caplog.text
    assert caplog.text.count(expected_message) == 1


@pytest.mark.parametrize(
    ("url", "expected_message"),
    [
        ("http://example.com", "HTTPS is required"),
        ("https://example.com:444", "port 443 is required"),
    ],
)
async def test_setup_no_webhook_logged_once(
    hass: HomeAssistant,
    webhook_config_entry: MockConfigEntry,
    withings: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    url: str,
    expected_message: str,
) -> None:
    """Test webhook warning is only logged once on repeated retries."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value=url,
        ),
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
        ),
        patch("homeassistant.components.withings.webhook_generate_url"),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)
        await hass.async_block_till_done()

        assert caplog.text.count(expected_message) == 1

        # Simulate cloud disconnect then reconnect, triggering register_webhook again
        async_mock_cloud_connection_status(hass, False)
        await hass.async_block_till_done()

        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done()

        # Warning should still only be logged once
        assert caplog.text.count(expected_message) == 1


async def test_cloud_disconnect(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test disconnecting from the cloud."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
        ),
        patch(
            "homeassistant.components.withings.webhook_generate_url",
        ),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        assert cloud.async_active_subscription(hass) is True
        assert cloud.async_is_connected(hass) is True

        await hass.async_block_till_done()

        withings.list_notification_configurations.return_value = []

        assert withings.subscribe_notification.call_count == 7

        async_mock_cloud_connection_status(hass, False)
        await hass.async_block_till_done()

        assert withings.revoke_notification_configurations.call_count == 3

        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done()

        assert withings.subscribe_notification.call_count == 14


async def test_device_battery_polling_with_webhooks(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test device data continues to poll through webhook connection changes."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation"
        ),
        patch("homeassistant.components.cloud.async_delete_cloudhook"),
        patch("homeassistant.components.withings.webhook_generate_url"),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        initial_subscription_count = withings.subscribe_notification.call_count
        assert initial_subscription_count > 0
        initial_device_update_count = withings.get_devices.call_count
        assert initial_device_update_count > 0
        assert hass.states.get("sensor.body_battery").state == "high"

        medium_battery_device = load_device_fixture()[0]
        medium_battery_device.battery = DeviceBattery.MEDIUM
        withings.get_devices.return_value = [medium_battery_device]
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert withings.get_devices.call_count == initial_device_update_count + 1
        assert hass.states.get("sensor.body_battery").state == "medium"

        low_battery_device = load_device_fixture()[0]
        low_battery_device.battery = DeviceBattery.LOW
        withings.get_devices.return_value = [low_battery_device]
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert withings.get_devices.call_count == initial_device_update_count + 2
        assert hass.states.get("sensor.body_battery").state == "low"

        async_mock_cloud_connection_status(hass, False)
        await hass.async_block_till_done()

        high_battery_device = load_device_fixture()[0]
        high_battery_device.battery = DeviceBattery.HIGH
        withings.get_devices.return_value = [high_battery_device]
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert withings.get_devices.call_count == initial_device_update_count + 3
        assert hass.states.get("sensor.body_battery").state == "high"

        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done(wait_background_tasks=True)

        medium_battery_device = load_device_fixture()[0]
        medium_battery_device.battery = DeviceBattery.MEDIUM
        withings.get_devices.return_value = [medium_battery_device]
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert (
            withings.subscribe_notification.call_count == 2 * initial_subscription_count
        )
        assert withings.get_devices.call_count == initial_device_update_count + 4
        assert hass.states.get("sensor.body_battery").state == "medium"

        assert await hass.config_entries.async_unload(webhook_config_entry.entry_id)
        await hass.async_block_till_done()

        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert withings.get_devices.call_count == initial_device_update_count + 4


async def test_internet_disconnect(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we can recover from internet disconnects."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
        ),
        patch(
            "homeassistant.components.withings.webhook_generate_url",
        ),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        assert cloud.async_active_subscription(hass) is True
        assert cloud.async_is_connected(hass) is True
        assert withings.revoke_notification_configurations.call_count == 3
        assert withings.subscribe_notification.call_count == 7

        await hass.async_block_till_done()

        withings.list_notification_configurations.side_effect = ClientConnectionError

        async_mock_cloud_connection_status(hass, False)
        await hass.async_block_till_done()

        assert withings.revoke_notification_configurations.call_count == 3

        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done()

        assert withings.subscribe_notification.call_count == 14


async def test_cloud_disconnect_retry(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we retry to create webhook connection again after cloud disconnects."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(
            cloud, "async_active_subscription", return_value=True
        ) as mock_async_active_subscription,
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
        ),
        patch(
            "homeassistant.components.withings.webhook_generate_url",
        ),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        assert cloud.async_active_subscription(hass) is True
        assert cloud.async_is_connected(hass) is True
        assert mock_async_active_subscription.call_count == 3

        await hass.async_block_till_done()

        async_mock_cloud_connection_status(hass, False)
        await hass.async_block_till_done()

        assert mock_async_active_subscription.call_count == 3

        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert mock_async_active_subscription.call_count == 4


async def test_internet_timeout_then_restore(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we can recover from internet disconnects."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
        patch(
            "homeassistant.components.withings.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook",
        ),
        patch(
            "homeassistant.components.withings.webhook_generate_url",
        ),
    ):
        await setup_integration(hass, webhook_config_entry)
        await prepare_webhook_setup(hass, freezer)

        assert cloud.async_active_subscription(hass) is True
        assert cloud.async_is_connected(hass) is True
        assert withings.revoke_notification_configurations.call_count == 3
        assert withings.subscribe_notification.call_count == 7

        await hass.async_block_till_done()

        withings.list_notification_configurations.side_effect = WithingsConnectionError

        async_mock_cloud_connection_status(hass, False)
        await hass.async_block_till_done()

        assert withings.revoke_notification_configurations.call_count == 3
        withings.list_notification_configurations.side_effect = None

        async_mock_cloud_connection_status(hass, True)
        await hass.async_block_till_done()

        assert withings.subscribe_notification.call_count == 14


@pytest.mark.parametrize(
    ("body", "expected_code"),
    [
        ({"userid": 0, "appli": NotificationCategory.WEIGHT.value}, 0),  # Success
        ({"userid": None, "appli": 1}, 0),  # Success, we ignore the user_id.
        ({}, 12),  # No request body.
        ({"userid": "GG"}, 20),  # appli not provided.
        ({"userid": 0}, 20),  # appli not provided.
        (
            {"userid": 11, "appli": NotificationCategory.WEIGHT.value},
            0,
        ),  # Success, we ignore the user_id
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_webhook_post(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    body: dict[str, Any],
    expected_code: int,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test webhook callback."""
    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)
    client = await hass_client_no_auth()
    webhook_url = async_generate_url(hass, WEBHOOK_ID)

    resp = await client.post(urlparse(webhook_url).path, data=body)

    # Wait for remaining tasks to complete.
    await hass.async_block_till_done()

    data = await resp.json()
    resp.close()

    assert data["code"] == expected_code


async def test_devices(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test devices."""
    await setup_integration(hass, webhook_config_entry)

    await hass.async_block_till_done()

    for device_id in ("12345", "f998be4b9ccc9e136fd8cd8e8e344c31ec3b271d"):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, device_id), webhook_config_entry.entry_id
        )
        assert device is not None
        assert device == snapshot(name=device_id)


@pytest.mark.usefixtures("withings")
async def test_device_via_device_id(
    hass: HomeAssistant,
    webhook_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the physical device is linked to the account device via via_device_id."""
    await setup_integration(hass, webhook_config_entry)
    await hass.async_block_till_done()

    account_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(webhook_config_entry.unique_id)), webhook_config_entry.entry_id
    )
    assert account_device is not None

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "f998be4b9ccc9e136fd8cd8e8e344c31ec3b271d"),
        webhook_config_entry.entry_id,
    )
    assert device is not None
    assert device.via_device_id == account_device.id


async def test_oauth_implementation_not_available(
    hass: HomeAssistant,
    webhook_config_entry: MockConfigEntry,
) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    webhook_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.withings.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(webhook_config_entry.entry_id)
        await hass.async_block_till_done()

    assert webhook_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_webhook_subscription_retry_on_failure(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test webhook subscription is retried on failure."""
    call_count = 0

    async def subscribe_side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise WithingsError("The callback URL is either absent or incorrect")

    withings.subscribe_notification.side_effect = subscribe_side_effect

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    # Trigger first retry (30s delay for attempt 0)
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Trigger second retry (60s delay for attempt 1)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert withings.subscribe_notification.call_count >= 7


async def test_webhook_subscription_continues_retrying(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test webhook subscription continues retrying with exponential backoff."""
    withings.subscribe_notification.side_effect = WithingsError(
        "The callback URL is either absent or incorrect"
    )

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    # Tick through retry delays with exponential backoff: 30, 60, 120, 240, 480
    for delay in (30, 60, 120, 240, 480):
        freezer.tick(timedelta(seconds=delay))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert "Failed to subscribe to Withings webhooks" in caplog.text


async def test_webhook_subscription_rate_limited(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test webhook subscription handles rate limiting."""
    withings.subscribe_notification.side_effect = WithingsTooManyRequestsError(
        "Too many requests"
    )

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    assert "Rate limited by Withings API" in caplog.text


async def test_webhook_subscription_auth_failure(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test webhook subscription stops on auth failure and triggers reauth."""
    withings.subscribe_notification.side_effect = WithingsAuthenticationFailedError(
        "Authentication failed"
    )

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    assert "Authentication failed while subscribing to webhooks" in caplog.text
    assert withings.subscribe_notification.call_count == 1

    flows = hass.config_entries.flow.async_progress()
    assert any(
        flow["handler"] == DOMAIN and flow["context"]["source"] == "reauth"
        for flow in flows
    )


async def test_webhook_subscription_waits_for_start(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the webhook is only subscribed once Home Assistant has started."""
    hass.set_state(CoreState.not_running)

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    # Withings validates the callback URL by calling it, which cannot work
    # while our own HTTP server is still starting up
    assert withings.subscribe_notification.call_count == 0

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    await prepare_webhook_setup(hass, freezer)

    assert withings.subscribe_notification.call_count == 7


async def test_webhook_subscription_invalid_params(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test invalid params error is retried a limited number of times."""
    withings.subscribe_notification.side_effect = WithingsInvalidParamsError(
        "Invalid callback URL"
    )

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    # Retry with exponential backoff: 30, 60, 120 seconds, then give up.
    for delay in (30, 60, 120):
        freezer.tick(timedelta(seconds=delay))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert "Webhook URL rejected by Withings" in caplog.text
    # Initial attempt + 3 retries.
    assert withings.subscribe_notification.call_count == 4

    # No further retries are scheduled after the limit is reached.
    freezer.tick(timedelta(seconds=240))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert withings.subscribe_notification.call_count == 4


async def test_webhook_subscription_invalid_params_recovers(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a transient invalid params error recovers on retry."""
    call_count = 0

    async def subscribe_side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise WithingsInvalidParamsError(
                "The callback URL is either absent or incorrect"
            )

    withings.subscribe_notification.side_effect = subscribe_side_effect

    await setup_integration(hass, webhook_config_entry)
    await prepare_webhook_setup(hass, freezer)

    # Trigger first retry (30s delay for attempt 0)
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Trigger second retry (60s delay for attempt 1)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert withings.subscribe_notification.call_count >= 7


async def test_unload_during_webhook_subscription(
    hass: HomeAssistant,
    withings: AsyncMock,
    webhook_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading cancels an in-flight webhook subscription."""
    subscribe_started = asyncio.Event()
    release_subscribe = asyncio.Event()

    async def _subscribe_notification(*args: Any) -> None:
        subscribe_started.set()
        await release_subscribe.wait()

    withings.subscribe_notification.side_effect = _subscribe_notification

    await setup_integration(hass, webhook_config_entry)
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await subscribe_started.wait()

    assert await hass.config_entries.async_unload(webhook_config_entry.entry_id)
    release_subscribe.set()
    await hass.async_block_till_done()

    assert webhook_config_entry.state is ConfigEntryState.NOT_LOADED
    assert withings.subscribe_notification.call_count == 1
