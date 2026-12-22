"""Test the Cloud Google Config."""

from datetime import timedelta
from http import HTTPStatus
from unittest.mock import AsyncMock, Mock, PropertyMock, call, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
from hass_nabucasa.google_report_state import ErrorResponse
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.cloud import GACTIONS_SCHEMA, google_config
from homeassistant.components.cloud.const import (
    DATA_CLOUD,
    PREF_DISABLE_2FA,
    PREF_GOOGLE_DEFAULT_EXPOSE,
    PREF_GOOGLE_ENTITY_CONFIGS,
    PREF_SHOULD_EXPOSE,
)
from homeassistant.components.cloud.google_config import (
    NOT_FOUND_SYNC_COOLDOWN,
    CloudGoogleConfig,
)
from homeassistant.components.cloud.prefs import (
    GOOGLE_SETTINGS_VERSION,
    CloudPreferences,
)
from homeassistant.components.google_assistant import helpers as ga_helpers
from homeassistant.components.homeassistant.exposed_entities import (
    DATA_EXPOSED_ENTITIES,
    async_expose_entity,
    async_get_entity_settings,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_START,
    EVENT_HOMEASSISTANT_STARTED,
    EntityCategory,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow


@pytest.fixture
def mock_conf(hass: HomeAssistant, cloud_prefs: CloudPreferences) -> CloudGoogleConfig:
    """Mock Google conf."""
    return CloudGoogleConfig(
        hass,
        GACTIONS_SCHEMA({}),
        "mock-user-id",
        cloud_prefs,
        Mock(username="abcdefghjkl"),
    )


def expose_new(hass: HomeAssistant, expose_new: bool) -> None:
    """Enable exposing new entities to Google."""
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    exposed_entities.async_set_expose_new_entities("cloud.google_assistant", expose_new)


def expose_entity(hass: HomeAssistant, entity_id: str, should_expose: bool) -> None:
    """Expose an entity to Google."""
    async_expose_entity(hass, "cloud.google_assistant", entity_id, should_expose)


async def test_google_update_report_state(
    mock_conf: CloudGoogleConfig, hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test Google config responds to updating preference."""
    assert await async_setup_component(hass, "homeassistant", {})

    await mock_conf.async_initialize()
    await mock_conf.async_connect_agent_user("mock-user-id")

    mock_conf._cloud.subscription_expired = False

    with (
        patch.object(mock_conf, "async_sync_entities") as mock_sync,
        patch(
            "homeassistant.components.google_assistant.report_state.async_enable_report_state"
        ) as mock_report_state,
    ):
        await cloud_prefs.async_update(google_report_state=True)
        await hass.async_block_till_done()

    assert len(mock_sync.mock_calls) == 1
    assert len(mock_report_state.mock_calls) == 1


async def test_google_update_report_state_subscription_expired(
    mock_conf: CloudGoogleConfig, hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test Google config not reporting state when subscription has expired."""
    assert await async_setup_component(hass, "homeassistant", {})

    await mock_conf.async_initialize()
    await mock_conf.async_connect_agent_user("mock-user-id")

    assert mock_conf._cloud.subscription_expired

    with (
        patch.object(mock_conf, "async_sync_entities") as mock_sync,
        patch(
            "homeassistant.components.google_assistant.report_state.async_enable_report_state"
        ) as mock_report_state,
    ):
        await cloud_prefs.async_update(google_report_state=True)
        await hass.async_block_till_done()

    assert len(mock_sync.mock_calls) == 0
    assert len(mock_report_state.mock_calls) == 0


async def test_sync_entities(
    mock_conf: CloudGoogleConfig, hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test sync devices."""
    assert await async_setup_component(hass, "homeassistant", {})

    await mock_conf.async_initialize()
    assert len(mock_conf.async_get_agent_users()) == 0

    await mock_conf.async_connect_agent_user("mock-user-id")

    assert len(mock_conf.async_get_agent_users()) == 1

    mock_conf._cloud.google_report_state.request_sync = AsyncMock(
        return_value=Mock(status=HTTPStatus.NOT_FOUND)
    )

    assert await mock_conf.async_sync_entities("mock-user-id") == HTTPStatus.NOT_FOUND
    assert len(mock_conf.async_get_agent_users()) == 0
    assert len(mock_conf._cloud.google_report_state.request_sync.mock_calls) == 1


@pytest.mark.parametrize(
    ("error_code", "sync_status", "expected_syncs", "expected_agent_users"),
    [
        pytest.param(5, HTTPStatus.NOT_FOUND, 1, 0, id="not_found_unlinked"),
        pytest.param(5, HTTPStatus.OK, 1, 1, id="not_found_still_linked"),
        pytest.param(3, HTTPStatus.NOT_FOUND, 0, 1, id="other_error"),
    ],
)
async def test_report_state_not_found_triggers_sync(
    mock_conf: CloudGoogleConfig,
    hass: HomeAssistant,
    error_code: int,
    sync_status: HTTPStatus,
    expected_syncs: int,
    expected_agent_users: int,
) -> None:
    """Test a report state NOT_FOUND error schedules a sync to confirm the link."""
    assert await async_setup_component(hass, "homeassistant", {})

    await mock_conf.async_initialize()
    await mock_conf.async_connect_agent_user("mock-user-id")
    agent_user_id = mock_conf.async_get_agent_users()[0]

    mock_conf._cloud.google_report_state.async_send_message = AsyncMock(
        side_effect=ErrorResponse(error_code, "Requested entity was not found.")
    )
    mock_conf._cloud.google_report_state.request_sync = AsyncMock(
        return_value=Mock(status=sync_status)
    )

    with freeze_time(utcnow()), patch.object(ga_helpers, "SYNC_DELAY", 0):
        # Several failed reports schedule a single sync
        await mock_conf.async_report_state({"devices": {}}, agent_user_id)
        await mock_conf.async_report_state({"devices": {}}, agent_user_id)
        async_fire_time_changed(hass, utcnow())
        await hass.async_block_till_done()

    assert (
        len(mock_conf._cloud.google_report_state.request_sync.mock_calls)
        == expected_syncs
    )
    assert len(mock_conf.async_get_agent_users()) == expected_agent_users


async def test_report_state_not_found_sync_cooldown(
    mock_conf: CloudGoogleConfig,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test NOT_FOUND errors sync at most once per cooldown while still linked."""
    assert await async_setup_component(hass, "homeassistant", {})

    await mock_conf.async_initialize()
    await mock_conf.async_connect_agent_user("mock-user-id")
    agent_user_id = mock_conf.async_get_agent_users()[0]

    mock_conf._cloud.google_report_state.async_send_message = AsyncMock(
        side_effect=ErrorResponse(5, "Device ID cannot be found.")
    )
    request_sync = mock_conf._cloud.google_report_state.request_sync = AsyncMock(
        return_value=Mock(status=HTTPStatus.OK)
    )

    async def report_and_sync() -> None:
        await mock_conf.async_report_state({"devices": {}}, agent_user_id)
        freezer.tick(ga_helpers.SYNC_DELAY)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    await report_and_sync()
    assert len(request_sync.mock_calls) == 1

    # Still within the cooldown
    freezer.tick(NOT_FOUND_SYNC_COOLDOWN - timedelta(minutes=1))
    await report_and_sync()
    assert len(request_sync.mock_calls) == 1

    freezer.tick(timedelta(minutes=1))
    await report_and_sync()
    assert len(request_sync.mock_calls) == 2
    assert mock_conf.async_get_agent_users() == (agent_user_id,)


async def test_google_update_expose_trigger_sync(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    cloud_prefs: CloudPreferences,
) -> None:
    """Test Google config responds to updating exposed entities."""
    assert await async_setup_component(hass, "homeassistant", {})

    # Enable exposing new entities to Google
    expose_new(hass, True)
    # Register entities
    binary_sensor_entry = entity_registry.async_get_or_create(
        "binary_sensor", "test", "unique", suggested_object_id="door"
    )
    sensor_entry = entity_registry.async_get_or_create(
        "sensor", "test", "unique", suggested_object_id="temp"
    )
    light_entry = entity_registry.async_get_or_create(
        "light", "test", "unique", suggested_object_id="kitchen"
    )

    with freeze_time(utcnow()):
        config = CloudGoogleConfig(
            hass,
            GACTIONS_SCHEMA({}),
            "mock-user-id",
            cloud_prefs,
            Mock(username="abcdefghjkl"),
        )
        await config.async_initialize()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        await config.async_connect_agent_user("mock-user-id")

        with (
            patch.object(config, "async_sync_entities") as mock_sync,
            patch.object(ga_helpers, "SYNC_DELAY", 0),
        ):
            expose_entity(hass, light_entry.entity_id, True)
            await hass.async_block_till_done()
            async_fire_time_changed(hass, utcnow())
            await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 1

        with (
            patch.object(config, "async_sync_entities") as mock_sync,
            patch.object(ga_helpers, "SYNC_DELAY", 0),
        ):
            expose_entity(hass, light_entry.entity_id, False)
            expose_entity(hass, binary_sensor_entry.entity_id, True)
            expose_entity(hass, sensor_entry.entity_id, True)
            await hass.async_block_till_done()
            async_fire_time_changed(hass, utcnow())
            await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 1


@pytest.mark.usefixtures("mock_cloud_login")
async def test_google_entity_registry_sync(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    cloud_prefs: CloudPreferences,
) -> None:
    """Test Google config responds to entity registry."""

    # Enable exposing new entities to Google
    expose_new(hass, True)

    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )
    with (
        patch.object(config, "async_sync_entities_all"),
        patch.object(config, "async_enable_report_state"),
    ):
        await config.async_initialize()
        await config.async_connect_agent_user("mock-user-id")

    with (
        patch.object(config, "async_schedule_google_sync_all") as mock_sync,
        patch.object(config, "async_sync_entities_all"),
        patch.object(ga_helpers, "SYNC_DELAY", 0),
    ):
        # Created entity
        entry = entity_registry.async_get_or_create(
            "light", "test", "unique", suggested_object_id="kitchen"
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 1

        # Removed entity
        hass.bus.async_fire(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "remove", "entity_id": entry.entity_id},
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 2

        # Entity registry updated with relevant changes
        hass.bus.async_fire(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {
                "action": "update",
                "entity_id": entry.entity_id,
                "changes": ["entity_id"],
            },
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 3

        hass.bus.async_fire(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "update", "entity_id": entry.entity_id, "changes": ["area_id"]},
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 4

        # Entity registry updated with non-relevant changes
        hass.bus.async_fire(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "update", "entity_id": entry.entity_id, "changes": ["icon"]},
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 4

        # When hass is not started yet we wait till started
        hass.set_state(CoreState.starting)
        hass.bus.async_fire(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "create", "entity_id": entry.entity_id},
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 4


@pytest.mark.usefixtures("mock_cloud_login")
async def test_google_device_registry_sync(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    cloud_prefs: CloudPreferences,
) -> None:
    """Test Google config responds to device registry."""
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )

    # Enable exposing new entities to Google
    expose_new(hass, True)

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "light", "hue", "1234", device_id=device_entry.id, original_name="Light"
    )
    area = area_registry.async_create("ABCD")
    entity_entry = entity_registry.async_update_entity(
        entity_entry.entity_id, area_id=area.id
    )

    with patch.object(config, "async_sync_entities_all"):
        await config.async_initialize()
        await hass.async_block_till_done()
        await config.async_connect_agent_user("mock-user-id")
        await hass.async_block_till_done()

    with patch.object(config, "async_schedule_google_sync_all") as mock_sync:
        # Device registry updated with non-relevant changes
        hass.bus.async_fire(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {
                "action": "update",
                "device_id": device_entry.id,
                "changes": ["manufacturer"],
            },
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 0

        # Device registry updated with relevant changes
        # but entity has area ID so not impacted
        hass.bus.async_fire(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {
                "action": "update",
                "device_id": device_entry.id,
                "changes": ["area_id"],
            },
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 0

        entity_registry.async_update_entity(entity_entry.entity_id, area_id=None)

        mock_sync.reset_mock()

        # Device registry updated with relevant changes
        # and the entity inherits the device area
        hass.bus.async_fire(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {
                "action": "update",
                "device_id": device_entry.id,
                "changes": ["area_id"],
            },
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 1


@pytest.mark.usefixtures("mock_cloud_login")
async def test_google_device_registry_sync_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    cloud_prefs: CloudPreferences,
) -> None:
    """Test a parent area change syncs entities on area-inheriting children."""
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )

    # Enable exposing new entities to Google
    expose_new(hass, True)

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    parent_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    child_entry = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "child")},
        parent_device_id=parent_entry.id,
    )
    # Entity lives on the child device, which has no area of its own and so
    # inherits the parent's area.
    entity_registry.async_get_or_create(
        "light", "hue", "1234", device_id=child_entry.id
    )

    with patch.object(config, "async_sync_entities_all"):
        await config.async_initialize()
        await hass.async_block_till_done()
        await config.async_connect_agent_user("mock-user-id")
        await hass.async_block_till_done()

    with patch.object(config, "async_schedule_google_sync_all") as mock_sync:
        # The parent area changed, changing the child entity's effective area
        hass.bus.async_fire(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {
                "action": "update",
                "device_id": parent_entry.id,
                "changes": ["area_id"],
            },
        )
        await hass.async_block_till_done()

        assert len(mock_sync.mock_calls) == 1


@pytest.mark.usefixtures("mock_cloud_login")
async def test_sync_google_when_started(
    hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test Google config syncs on init."""
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )
    with patch.object(config, "async_sync_entities_all") as mock_sync:
        await config.async_initialize()
        await hass.async_block_till_done()
        assert len(mock_sync.mock_calls) == 1


@pytest.mark.usefixtures("mock_cloud_login")
async def test_sync_google_on_home_assistant_start(
    hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test Google config syncs when home assistant started."""
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )
    hass.set_state(CoreState.not_running)
    with patch.object(config, "async_sync_entities_all") as mock_sync:
        await config.async_initialize()
        await hass.async_block_till_done()
        assert len(mock_sync.mock_calls) == 0

        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done()
        assert len(mock_sync.mock_calls) == 0

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        assert len(mock_sync.mock_calls) == 1


async def test_google_config_expose_entity_prefs(
    hass: HomeAssistant,
    mock_conf: CloudGoogleConfig,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Google config should expose using prefs."""
    assert await async_setup_component(hass, "homeassistant", {})
    entity_entry1 = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_config_id",
        suggested_object_id="config_light",
        entity_category=EntityCategory.CONFIG,
    )
    entity_entry2 = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_diagnostic_id",
        suggested_object_id="diagnostic_light",
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    entity_entry3 = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_hidden_integration_id",
        suggested_object_id="hidden_integration_light",
        hidden_by=er.RegistryEntryHider.INTEGRATION,
    )
    entity_entry4 = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_hidden_user_id",
        suggested_object_id="hidden_user_light",
        hidden_by=er.RegistryEntryHider.USER,
    )
    entity_entry5 = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_basement_id",
        suggested_object_id="basement",
    )
    entity_entry6 = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_entrance_id",
        suggested_object_id="entrance",
    )

    expose_new(hass, True)
    expose_entity(hass, entity_entry5.entity_id, False)

    # an entity which is not in the entity registry can be exposed
    expose_entity(hass, "light.kitchen", True)
    assert mock_conf.should_expose("light.kitchen")
    # categorized and hidden entities should not be exposed
    assert not mock_conf.should_expose(entity_entry1.entity_id)
    assert not mock_conf.should_expose(entity_entry2.entity_id)
    assert not mock_conf.should_expose(entity_entry3.entity_id)
    assert not mock_conf.should_expose(entity_entry4.entity_id)
    # this has been hidden
    assert not mock_conf.should_expose(entity_entry5.entity_id)
    # exposed by default
    assert mock_conf.should_expose(entity_entry6.entity_id)

    expose_entity(hass, entity_entry5.entity_id, True)
    assert mock_conf.should_expose(entity_entry5.entity_id)

    expose_entity(hass, entity_entry5.entity_id, None)
    assert not mock_conf.should_expose(entity_entry5.entity_id)


@pytest.mark.usefixtures("mock_expired_cloud_login")
def test_enabled_requires_valid_sub(
    hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test that google config enabled requires a valid Cloud sub."""
    assert cloud_prefs.google_enabled
    assert hass.data[DATA_CLOUD].is_logged_in
    assert hass.data[DATA_CLOUD].subscription_expired

    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )

    assert not config.enabled


async def test_setup_google_assistant(
    hass: HomeAssistant, mock_conf: CloudGoogleConfig, cloud_prefs: CloudPreferences
) -> None:
    """Test that we set up the google_assistant integration if enabled in cloud."""
    assert await async_setup_component(hass, "homeassistant", {})
    mock_conf._cloud.subscription_expired = False

    assert "google_assistant" not in hass.config.components

    await mock_conf.async_initialize()
    await hass.async_block_till_done()
    assert "google_assistant" in hass.config.components

    hass.config.components.remove("google_assistant")

    await cloud_prefs.async_update()
    await hass.async_block_till_done()
    assert "google_assistant" in hass.config.components


@pytest.mark.usefixtures("mock_cloud_login")
async def test_google_handle_logout(
    hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test Google config responds to logging out."""
    gconf = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, Mock(is_logged_in=False)
    )

    await gconf.async_initialize()

    with patch(
        "homeassistant.components.google_assistant.report_state.async_enable_report_state",
    ) as mock_enable:
        gconf.async_enable_report_state()
        await hass.async_block_till_done()

    assert len(mock_enable.mock_calls) == 1
    assert len(gconf._on_deinitialize) == 6

    # This will trigger a prefs update when we logout.
    await cloud_prefs.get_cloud_user()

    with patch.object(
        hass.data[DATA_CLOUD].auth,
        "async_check_token",
        side_effect=AssertionError("Should not be called"),
    ):
        # Fake logging out; CloudClient.logout_cleanups sets username to None
        # and deinitializes the Google config.
        await cloud_prefs.async_set_username(None)
        gconf.async_deinitialize()
        await hass.async_block_till_done()
        # Check listeners are removed:
        assert not gconf._on_deinitialize

    assert len(mock_enable.return_value.mock_calls) == 1


@pytest.mark.parametrize("google_settings_version", [1, 2])
async def test_google_config_migrate_expose_entity_prefs(
    hass: HomeAssistant,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
    google_settings_version: int,
) -> None:
    """Test migrating Google entity config."""
    hass.set_state(CoreState.not_running)

    assert await async_setup_component(hass, "homeassistant", {})
    hass.states.async_set("light.state_only", "on")
    entity_exposed = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_exposed",
        suggested_object_id="exposed",
    )

    entity_no_2fa_exposed = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_no_2fa_exposed",
        suggested_object_id="no_2fa_exposed",
    )

    entity_migrated = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_migrated",
        suggested_object_id="migrated",
    )

    entity_config = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_config",
        suggested_object_id="config",
        entity_category=EntityCategory.CONFIG,
    )

    entity_default = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_default",
        suggested_object_id="default",
    )

    entity_blocked = entity_registry.async_get_or_create(
        "group",
        "test",
        "group_all_locks",
        suggested_object_id="all_locks",
    )
    assert entity_blocked.entity_id == "group.all_locks"

    await cloud_prefs.async_update(
        google_enabled=True,
        google_report_state=False,
        google_settings_version=google_settings_version,
    )
    expose_entity(hass, entity_migrated.entity_id, False)

    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS]["light.unknown"] = {
        PREF_SHOULD_EXPOSE: True,
        PREF_DISABLE_2FA: True,
    }
    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS]["light.state_only"] = {
        PREF_SHOULD_EXPOSE: False
    }
    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS][entity_exposed.entity_id] = {
        PREF_SHOULD_EXPOSE: True
    }
    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS][entity_no_2fa_exposed.entity_id] = {
        PREF_SHOULD_EXPOSE: True,
        PREF_DISABLE_2FA: True,
    }
    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS][entity_migrated.entity_id] = {
        PREF_SHOULD_EXPOSE: True
    }
    # The migration runs after start, when registry entities have a state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    await google_config.async_migrate_entity_settings(
        hass, GACTIONS_SCHEMA({}), cloud_prefs, Mock(is_logged_in=False)
    )

    assert async_get_entity_settings(hass, "light.unknown") == {
        "cloud.google_assistant": {"disable_2fa": True, "should_expose": True}
    }
    assert async_get_entity_settings(hass, "light.state_only") == {
        "cloud.google_assistant": {"should_expose": False}
    }
    assert async_get_entity_settings(hass, entity_exposed.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, entity_migrated.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, entity_no_2fa_exposed.entity_id) == {
        "cloud.google_assistant": {"disable_2fa": True, "should_expose": True}
    }
    assert async_get_entity_settings(hass, entity_config.entity_id) == {
        "cloud.google_assistant": {"should_expose": False}
    }
    assert async_get_entity_settings(hass, entity_default.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, entity_blocked.entity_id) == {
        "cloud.google_assistant": {"should_expose": False}
    }


async def test_google_config_migrate_expose_entity_prefs_v2_no_exposed(
    hass: HomeAssistant,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migrating Google entity config from v2 to v3 when no entity is exposed."""
    hass.set_state(CoreState.not_running)

    assert await async_setup_component(hass, "homeassistant", {})
    hass.states.async_set("light.state_only", "on")
    entity_migrated = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_migrated",
        suggested_object_id="migrated",
    )
    await cloud_prefs.async_update(
        google_enabled=True,
        google_report_state=False,
        google_settings_version=2,
    )
    expose_entity(hass, "light.state_only", False)
    expose_entity(hass, entity_migrated.entity_id, False)

    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS]["light.state_only"] = {
        PREF_SHOULD_EXPOSE: True
    }
    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS][entity_migrated.entity_id] = {
        PREF_SHOULD_EXPOSE: True
    }
    # The migration runs after start, when registry entities have a state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    await google_config.async_migrate_entity_settings(
        hass, GACTIONS_SCHEMA({}), cloud_prefs, Mock(is_logged_in=False)
    )

    assert async_get_entity_settings(hass, "light.state_only") == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, entity_migrated.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }


async def test_google_config_migrate_expose_entity_prefs_v2_exposed(
    hass: HomeAssistant,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migrating Google entity config from v2 to v3 when an entity is exposed."""
    hass.set_state(CoreState.not_running)

    assert await async_setup_component(hass, "homeassistant", {})
    hass.states.async_set("light.state_only", "on")
    entity_migrated = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_migrated",
        suggested_object_id="migrated",
    )
    await cloud_prefs.async_update(
        google_enabled=True,
        google_report_state=False,
        google_settings_version=2,
    )
    expose_entity(hass, "light.state_only", False)
    expose_entity(hass, entity_migrated.entity_id, True)

    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS]["light.state_only"] = {
        PREF_SHOULD_EXPOSE: True
    }
    cloud_prefs._prefs[PREF_GOOGLE_ENTITY_CONFIGS][entity_migrated.entity_id] = {
        PREF_SHOULD_EXPOSE: True
    }
    # The migration runs after start, when registry entities have a state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    await google_config.async_migrate_entity_settings(
        hass, GACTIONS_SCHEMA({}), cloud_prefs, Mock(is_logged_in=False)
    )

    assert async_get_entity_settings(hass, "light.state_only") == {
        "cloud.google_assistant": {"should_expose": False}
    }
    assert async_get_entity_settings(hass, entity_migrated.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }


async def test_google_config_migrate_expose_entity_prefs_default_none(
    hass: HomeAssistant,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migrating Google entity config."""
    hass.set_state(CoreState.not_running)

    assert await async_setup_component(hass, "homeassistant", {})
    entity_default = entity_registry.async_get_or_create(
        "light",
        "test",
        "light_default",
        suggested_object_id="default",
    )

    await cloud_prefs.async_update(
        google_enabled=True,
        google_report_state=False,
        google_settings_version=1,
    )

    cloud_prefs._prefs[PREF_GOOGLE_DEFAULT_EXPOSE] = None
    # The migration runs after start, when registry entities have a state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    await google_config.async_migrate_entity_settings(
        hass, GACTIONS_SCHEMA({}), cloud_prefs, Mock(is_logged_in=False)
    )

    assert async_get_entity_settings(hass, entity_default.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }


async def test_google_config_migrate_expose_entity_prefs_default(
    hass: HomeAssistant,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test migrating Google entity config."""
    hass.set_state(CoreState.not_running)

    assert await async_setup_component(hass, "homeassistant", {})

    binary_sensor_supported = entity_registry.async_get_or_create(
        "binary_sensor",
        "test",
        "binary_sensor_supported",
        original_device_class="door",
        suggested_object_id="supported",
    )

    binary_sensor_unsupported = entity_registry.async_get_or_create(
        "binary_sensor",
        "test",
        "binary_sensor_unsupported",
        original_device_class="battery",
        suggested_object_id="unsupported",
    )

    light = entity_registry.async_get_or_create(
        "light",
        "test",
        "unique",
        suggested_object_id="light",
    )

    sensor_supported = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "sensor_supported",
        original_device_class="temperature",
        suggested_object_id="supported",
    )

    sensor_unsupported = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "sensor_unsupported",
        original_device_class="battery",
        suggested_object_id="unsupported",
    )

    water_heater = entity_registry.async_get_or_create(
        "water_heater",
        "test",
        "unique",
        suggested_object_id="water_heater",
    )

    await cloud_prefs.async_update(
        google_enabled=True,
        google_report_state=False,
        google_settings_version=1,
    )

    cloud_prefs._prefs[PREF_GOOGLE_DEFAULT_EXPOSE] = [
        "binary_sensor",
        "light",
        "sensor",
        "water_heater",
    ]
    # The migration runs after start, when registry entities have a state
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    await google_config.async_migrate_entity_settings(
        hass, GACTIONS_SCHEMA({}), cloud_prefs, Mock(is_logged_in=False)
    )

    assert async_get_entity_settings(hass, binary_sensor_supported.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, binary_sensor_unsupported.entity_id) == {
        "cloud.google_assistant": {"should_expose": False}
    }
    assert async_get_entity_settings(hass, light.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, sensor_supported.entity_id) == {
        "cloud.google_assistant": {"should_expose": True}
    }
    assert async_get_entity_settings(hass, sensor_unsupported.entity_id) == {
        "cloud.google_assistant": {"should_expose": False}
    }
    assert async_get_entity_settings(hass, water_heater.entity_id) == {
        "cloud.google_assistant": {"should_expose": False}
    }


@pytest.mark.parametrize(
    ("enabled", "logged_in", "subscription_expired", "expected_entity_ids"),
    [
        pytest.param(True, True, False, ["light.exposed"], id="enabled"),
        pytest.param(False, True, False, [], id="disabled"),
        pytest.param(True, False, False, [], id="logged_out"),
        pytest.param(True, True, True, ["light.exposed"], id="subscription_expired"),
    ],
)
async def test_google_config_migrate_entity_names(
    hass: HomeAssistant,
    cloud_prefs: CloudPreferences,
    entity_registry: er.EntityRegistry,
    enabled: bool,
    logged_in: bool,
    subscription_expired: bool,
    expected_entity_ids: list[str],
) -> None:
    """Test the v4 migration preserves the names of exposed entities as aliases.

    Nothing is preserved for a disabled or logged out Google Assistant, it exposed
    nothing. An expired subscription still did, so its names are preserved.
    """
    assert await async_setup_component(hass, "homeassistant", {})
    entity_exposed = entity_registry.async_get_or_create(
        "light", "test", "light_exposed", suggested_object_id="exposed"
    )
    entity_not_exposed = entity_registry.async_get_or_create(
        "light", "test", "light_not_exposed", suggested_object_id="not_exposed"
    )
    entity_yaml_name = entity_registry.async_get_or_create(
        "light", "test", "light_yaml_name", suggested_object_id="yaml_name"
    )
    entity_unsupported = entity_registry.async_get_or_create(
        "device_tracker", "test", "unsupported", suggested_object_id="unsupported"
    )
    for entity in (
        entity_exposed,
        entity_not_exposed,
        entity_yaml_name,
        entity_unsupported,
    ):
        hass.states.async_set(entity.entity_id, "on")
    expose_entity(hass, entity_exposed.entity_id, True)
    expose_entity(hass, entity_not_exposed.entity_id, False)
    expose_entity(hass, entity_yaml_name.entity_id, True)
    expose_entity(hass, entity_unsupported.entity_id, True)

    await cloud_prefs.async_update(
        google_enabled=enabled,
        google_report_state=False,
        google_settings_version=3,
    )
    config = GACTIONS_SCHEMA(
        {"entity_config": {entity_yaml_name.entity_id: {"name": "Configured"}}}
    )
    cloud = Mock(is_logged_in=logged_in, subscription_expired=subscription_expired)
    with (
        patch(
            "homeassistant.helpers.entity_registry.async_preserve_compat_name_as_alias"
        ) as mock_preserve,
        # Initializing the config would sync and report state to Google
        patch.object(CloudGoogleConfig, "async_initialize") as mock_init,
    ):
        await google_config.async_migrate_entity_settings(
            hass, config, cloud_prefs, cloud
        )

    assert mock_preserve.mock_calls == [
        call(hass, entity_id) for entity_id in expected_entity_ids
    ]
    mock_init.assert_not_called()
    assert cloud_prefs.google_settings_version == GOOGLE_SETTINGS_VERSION


@pytest.mark.usefixtures("mock_cloud_login")
async def test_google_config_get_agent_user_id(
    hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test overridden get_agent_user_id_from_webhook method."""
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, hass.data[DATA_CLOUD]
    )
    assert (
        config.get_agent_user_id_from_webhook(cloud_prefs.google_local_webhook_id)
        == config.agent_user_id
    )
    assert config.get_agent_user_id_from_webhook("other_id") != config.agent_user_id


@pytest.mark.usefixtures("mock_cloud_login")
async def test_google_config_get_agent_users(
    hass: HomeAssistant, cloud_prefs: CloudPreferences
) -> None:
    """Test overridden async_get_agent_users method."""
    username_mock = PropertyMock(return_value="blah")

    # We should not call Cloud.username when not logged in
    cloud_prefs._prefs["google_connected"] = True
    assert cloud_prefs.google_connected
    mock_cloud = Mock(is_logged_in=False)
    type(mock_cloud).username = username_mock
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, mock_cloud
    )
    assert config.async_get_agent_users() == ()
    username_mock.assert_not_called()

    # We should not call Cloud.username when not connected
    cloud_prefs._prefs["google_connected"] = False
    assert not cloud_prefs.google_connected
    mock_cloud = Mock(is_logged_in=True)
    type(mock_cloud).username = username_mock
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, mock_cloud
    )
    assert config.async_get_agent_users() == ()
    username_mock.assert_not_called()

    # Logged in and connected
    cloud_prefs._prefs["google_connected"] = True
    assert cloud_prefs.google_connected
    mock_cloud = Mock(is_logged_in=True)
    type(mock_cloud).username = username_mock
    config = CloudGoogleConfig(
        hass, GACTIONS_SCHEMA({}), "mock-user-id", cloud_prefs, mock_cloud
    )
    assert config.async_get_agent_users() == ("blah",)
    username_mock.assert_called()
