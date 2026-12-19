"""The tests for Core components."""

from enum import StrEnum
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntityPlatform,
    MockUser,
    async_capture_events,
    async_mock_service,
    import_and_test_deprecated_constant_enum,
    patch_yaml_files,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import yaml

from homeassistant import config, core as ha
from homeassistant.components import homeassistant as homeassistant_integration
from homeassistant.components.homeassistant import (
    DOMAIN,
    HomeAssistantService,
    HomeAssistantServiceArgument,
)
from homeassistant.components.light import LightService
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_EXCLUDE,
    ENTITY_MATCH_ALL,
    ENTITY_MATCH_NONE,
    EVENT_CORE_CONFIG_UPDATE,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import entity, entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component


async def test_turn_on_without_entities(hass: HomeAssistant) -> None:
    """Test turn_on method without entities."""
    await async_setup_component(hass, ha.DOMAIN, {})
    calls = async_mock_service(hass, "light", LightService.TURN_ON)
    await hass.services.async_call(
        ha.DOMAIN, HomeAssistantService.TURN_ON, blocking=True
    )
    assert len(calls) == 0


async def test_turn_on(hass: HomeAssistant) -> None:
    """Test turn_on method."""
    await async_setup_component(hass, ha.DOMAIN, {})
    calls = async_mock_service(hass, "light", LightService.TURN_ON)
    await hass.services.async_call(
        ha.DOMAIN,
        HomeAssistantService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.Ceiling"},
        blocking=True,
    )
    assert len(calls) == 1


async def test_turn_off(hass: HomeAssistant) -> None:
    """Test turn_off method."""
    await async_setup_component(hass, ha.DOMAIN, {})
    calls = async_mock_service(hass, "light", LightService.TURN_OFF)
    await hass.services.async_call(
        ha.DOMAIN,
        HomeAssistantService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.Bowl"},
        blocking=True,
    )
    assert len(calls) == 1


async def test_toggle(hass: HomeAssistant) -> None:
    """Test toggle method."""
    await async_setup_component(hass, ha.DOMAIN, {})
    calls = async_mock_service(hass, "light", LightService.TOGGLE)
    await hass.services.async_call(
        ha.DOMAIN,
        HomeAssistantService.TOGGLE,
        {TargetKey.ENTITY_ID: "light.Bowl"},
        blocking=True,
    )
    assert len(calls) == 1


@patch("homeassistant.config.os.path.isfile", Mock(return_value=True))
async def test_reload_core_conf(hass: HomeAssistant) -> None:
    """Test reload core conf service."""
    await async_setup_component(hass, ha.DOMAIN, {})
    ent = entity.Entity()
    ent.entity_id = "test.entity"
    ent.hass = hass
    platform = MockEntityPlatform(hass, domain="test", platform_name="test")
    await platform.async_add_entities([ent])
    ent.async_write_ha_state()

    state = hass.states.get("test.entity")
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes == {}

    files = {
        config.YAML_CONFIG_FILE: yaml.dump(
            {
                ha.DOMAIN: {
                    "country": "SE",  # To avoid creating issue country_not_configured
                    "latitude": 10,
                    "longitude": 20,
                    "customize": {"test.Entity": {"hello": "world"}},
                }
            }
        )
    }
    with patch_yaml_files(files, True):
        await hass.services.async_call(
            ha.DOMAIN, HomeAssistantService.RELOAD_CORE_CONFIG, blocking=True
        )

    assert hass.config.latitude == 10
    assert hass.config.longitude == 20

    ent.async_write_ha_state()

    state = hass.states.get("test.entity")
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes.get("hello") == "world"


@patch("homeassistant.config.os.path.isfile", Mock(return_value=True))
@patch("homeassistant.components.homeassistant.services._LOGGER.error")
@patch("homeassistant.core_config.async_process_ha_core_config")
@pytest.mark.parametrize(
    ("files_patch", "expected_error"),
    [
        (
            {config.YAML_CONFIG_FILE: yaml.dump(["invalid", "config"])},
            "YAML file .*configuration.yaml does not contain a dict",
        ),
        ({"not_existing": "blabla"}, "File not found: .*configuration.yaml"),
    ],
)
async def test_reload_core_with_wrong_conf(
    mock_process,
    mock_error,
    hass: HomeAssistant,
    files_patch: dict[str, str],
    expected_error: str,
) -> None:
    """Test reload core conf service."""
    await async_setup_component(hass, ha.DOMAIN, {})
    with (
        patch_yaml_files(files_patch, True),
        pytest.raises(
            HomeAssistantError,
            match=(
                "Failed to reload the Home Assistant Core configuration - "
                f"{expected_error}"
            ),
        ),
    ):
        await hass.services.async_call(
            ha.DOMAIN, HomeAssistantService.RELOAD_CORE_CONFIG, blocking=True
        )

    assert mock_error.called is False
    assert mock_process.called is False


@patch("homeassistant.core.HomeAssistant.async_stop", return_value=None)
@patch(
    "homeassistant.config.async_check_ha_config_file",
    side_effect=HomeAssistantError("Test error"),
)
async def test_restart_homeassistant_wrong_conf(
    mock_check, mock_restart, hass: HomeAssistant
) -> None:
    """Test restart service with error."""
    await async_setup_component(hass, ha.DOMAIN, {})
    with pytest.raises(HomeAssistantError, match="Test error"):
        await hass.services.async_call(
            ha.DOMAIN, HomeAssistantService.RESTART, blocking=True
        )
    assert mock_check.called
    assert not mock_restart.called


@patch("homeassistant.core.HomeAssistant.async_stop", return_value=None)
@patch("homeassistant.config.async_check_ha_config_file", return_value=None)
async def test_check_config(mock_check, mock_stop, hass: HomeAssistant) -> None:
    """Test stop service."""
    await async_setup_component(hass, ha.DOMAIN, {})
    await hass.services.async_call(
        ha.DOMAIN, HomeAssistantService.CHECK_CONFIG, blocking=True
    )
    assert mock_check.called
    assert not mock_stop.called


async def test_turn_on_skips_domains_without_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test if turn_on is blocking domain with no service."""
    await async_setup_component(hass, DOMAIN, {})
    async_mock_service(hass, "light", LightService.TURN_ON)
    hass.states.async_set("light.Bowl", STATE_ON)
    hass.states.async_set("light.Ceiling", STATE_OFF)

    # We can't test if our service call results in services being called
    # because by mocking out the call service method, we mock out all
    # So we mimic how the service registry calls services
    service_call = ha.ServiceCall(
        hass,
        "homeassistant",
        "turn_on",
        {"entity_id": ["light.test", "sensor.bla", "binary_sensor.blub", "light.bla"]},
    )
    service = hass.services.async_services_for_domain("homeassistant")["turn_on"]

    with patch(
        "homeassistant.core.ServiceRegistry.async_call",
        return_value=None,
    ) as mock_call:
        await service.job.target(service_call)

    assert mock_call.call_count == 1
    assert mock_call.call_args_list[0][0] == (
        "light",
        "turn_on",
        {"entity_id": ["light.bla", "light.test"]},
    )
    assert mock_call.call_args_list[0][1] == {
        "blocking": True,
        "context": service_call.context,
    }
    assert (
        "The service homeassistant.turn_on does not support"
        " entities binary_sensor.blub, sensor.bla" in caplog.text
    )


async def test_entity_update(hass: HomeAssistant) -> None:
    """Test being able to call entity update."""
    await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.components.homeassistant.services.async_update_entity",
        return_value=None,
    ) as mock_update:
        await hass.services.async_call(
            DOMAIN,
            "update_entity",
            {"entity_id": ["light.kitchen"]},
            blocking=True,
        )

    assert len(mock_update.mock_calls) == 1
    assert mock_update.mock_calls[0][1][1] == "light.kitchen"


async def test_entity_update_user(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test a user with control permission can call entity update."""
    await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.components.homeassistant.services.async_update_entity",
        return_value=None,
    ) as mock_update:
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {ATTR_ENTITY_ID: ["light.kitchen"]},
            context=ha.Context(user_id=hass_admin_user.id),
            blocking=True,
        )

    assert len(mock_update.mock_calls) == 1


async def test_entity_update_read_only_user(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Test a user without control permission cannot call entity update."""
    await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {ATTR_ENTITY_ID: ["light.kitchen"]},
            context=ha.Context(user_id=hass_read_only_user.id),
            blocking=True,
        )


async def test_entity_update_unknown_user(hass: HomeAssistant) -> None:
    """Test an unknown user cannot call entity update."""
    await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(UnknownUser):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {ATTR_ENTITY_ID: ["light.kitchen"]},
            context=ha.Context(user_id="unknown-user"),
            blocking=True,
        )


async def test_setting_location(hass: HomeAssistant) -> None:
    """Test setting the location."""
    await async_setup_component(hass, DOMAIN, {})
    events = async_capture_events(hass, EVENT_CORE_CONFIG_UPDATE)
    # Just to make sure that we are updating values.
    assert hass.config.latitude != 30
    assert hass.config.longitude != 40
    elevation = hass.config.elevation
    assert elevation != 50
    await hass.services.async_call(
        DOMAIN,
        HomeAssistantService.SET_LOCATION,
        {
            HomeAssistantServiceArgument.LATITUDE: 30,
            HomeAssistantServiceArgument.LONGITUDE: 40,
        },
        blocking=True,
    )
    assert len(events) == 1
    assert hass.config.latitude == 30
    assert hass.config.longitude == 40
    assert hass.config.elevation == elevation

    await hass.services.async_call(
        DOMAIN,
        HomeAssistantService.SET_LOCATION,
        {
            HomeAssistantServiceArgument.LATITUDE: 30,
            HomeAssistantServiceArgument.LONGITUDE: 40,
            HomeAssistantServiceArgument.ELEVATION: 50,
        },
        blocking=True,
    )
    assert hass.config.latitude == 30
    assert hass.config.longitude == 40
    assert hass.config.elevation == 50

    await hass.services.async_call(
        DOMAIN,
        HomeAssistantService.SET_LOCATION,
        {
            HomeAssistantServiceArgument.LATITUDE: 30,
            HomeAssistantServiceArgument.LONGITUDE: 40,
            HomeAssistantServiceArgument.ELEVATION: 0.6,
        },
        blocking=True,
    )
    assert hass.config.latitude == 30
    assert hass.config.longitude == 40
    assert hass.config.elevation == 0


async def test_require_admin(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Test services requiring admin."""
    await async_setup_component(hass, DOMAIN, {})

    for service in (
        HomeAssistantService.RESTART,
        HomeAssistantService.STOP,
        HomeAssistantService.CHECK_CONFIG,
        HomeAssistantService.RELOAD_CORE_CONFIG,
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                ha.DOMAIN,
                service,
                {},
                context=ha.Context(user_id=hass_read_only_user.id),
                blocking=True,
            )

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            ha.DOMAIN,
            HomeAssistantService.SET_LOCATION,
            {
                HomeAssistantServiceArgument.LATITUDE: 0,
                HomeAssistantServiceArgument.LONGITUDE: 0,
            },
            context=ha.Context(user_id=hass_read_only_user.id),
            blocking=True,
        )


async def test_turn_on_off_toggle_schema(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Test the schemas for the turn on/off/toggle services."""
    await async_setup_component(hass, DOMAIN, {})

    for service in (
        HomeAssistantService.TURN_ON,
        HomeAssistantService.TURN_OFF,
        HomeAssistantService.TOGGLE,
    ):
        for invalid in None, "nothing", ENTITY_MATCH_ALL, ENTITY_MATCH_NONE:
            with pytest.raises(probatio.Invalid):
                await hass.services.async_call(
                    ha.DOMAIN,
                    service,
                    {"entity_id": invalid},
                    context=ha.Context(user_id=hass_read_only_user.id),
                    blocking=True,
                )


async def test_turn_on_exclude(hass: HomeAssistant) -> None:
    """Test turn_on skips entities matched by the exclude block."""
    await async_setup_component(hass, DOMAIN, {})
    calls = async_mock_service(hass, "light", LightService.TURN_ON)

    await hass.services.async_call(
        ha.DOMAIN,
        HomeAssistantService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ["light.ceiling", "light.kitchen"],
            CONF_EXCLUDE: {TargetKey.ENTITY_ID: "light.kitchen"},
        },
        blocking=True,
    )
    assert len(calls) == 1
    assert calls[0].data[ATTR_ENTITY_ID] == ["light.ceiling"]


@pytest.mark.parametrize(
    "service",
    [
        HomeAssistantService.TURN_ON,
        HomeAssistantService.TURN_OFF,
        HomeAssistantService.TOGGLE,
    ],
)
@pytest.mark.parametrize(
    "exclude",
    [
        pytest.param("light.kitchen", id="string"),
        pytest.param(["light.kitchen"], id="list"),
        pytest.param({ATTR_ENTITY_ID: ENTITY_MATCH_ALL}, id="entity_id_all"),
        pytest.param({CONF_EXCLUDE: {}}, id="nested_exclude"),
    ],
)
async def test_turn_on_off_toggle_invalid_exclude(
    hass: HomeAssistant, service: str, exclude: object
) -> None:
    """Test an invalid exclude is rejected before any entity is acted on."""
    await async_setup_component(hass, DOMAIN, {})
    calls = async_mock_service(hass, "light", service)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            ha.DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: ["light.ceiling", "light.kitchen"],
                CONF_EXCLUDE: exclude,
            },
            blocking=True,
        )
    assert not calls


async def test_not_allowing_recursion(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test we do not allow recursion."""
    await async_setup_component(hass, DOMAIN, {})

    for service in (
        HomeAssistantService.TURN_ON,
        HomeAssistantService.TURN_OFF,
        HomeAssistantService.TOGGLE,
    ):
        await hass.services.async_call(
            ha.DOMAIN,
            service,
            {"entity_id": "homeassistant.light"},
            blocking=True,
        )
        assert (
            f"Called service homeassistant.{service} with"
            " invalid entities homeassistant.light" in caplog.text
        ), service


async def test_reload_config_entry_by_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test being able to reload a config entry by entity_id."""
    await async_setup_component(hass, DOMAIN, {})
    entry1 = MockConfigEntry(domain="mockdomain")
    entry1.add_to_hass(hass)
    entry2 = MockConfigEntry(domain="mockdomain")
    entry2.add_to_hass(hass)
    reg_entity1 = entity_registry.async_get_or_create(
        "binary_sensor", "powerwall", "battery_charging", config_entry=entry1
    )
    reg_entity2 = entity_registry.async_get_or_create(
        "binary_sensor", "powerwall", "battery_status", config_entry=entry2
    )
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        return_value=None,
    ) as mock_reload:
        await hass.services.async_call(
            DOMAIN,
            "reload_config_entry",
            {"entity_id": f"{reg_entity1.entity_id},{reg_entity2.entity_id}"},
            blocking=True,
        )

    assert len(mock_reload.mock_calls) == 2
    assert {mock_reload.mock_calls[0][1][0], mock_reload.mock_calls[1][1][0]} == {
        entry1.entry_id,
        entry2.entry_id,
    }
    assert (
        "Reloading a config entry by target is deprecated and will stop working in "
        "Home Assistant 2027.4, please specify the config entry to reload in the "
        "'entry_id' parameter instead. Called from an action outside of automations "
        "and scripts with target {'entity_id': "
        f"['{reg_entity1.entity_id}', '{reg_entity2.entity_id}']}}"
    ) in caplog.text

    with pytest.raises(ValueError):
        await hass.services.async_call(
            DOMAIN,
            "reload_config_entry",
            {"entity_id": "unknown.entity_id"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("domain", "config", "entity_id", "service", "caller"),
    [
        pytest.param(
            "automation",
            {
                "automation": {
                    "id": "kitchen_reload_id",
                    "alias": "Kitchen reload",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {
                        "action": "homeassistant.reload_config_entry",
                        "target": {"entity_id": "binary_sensor.kitchen"},
                    },
                }
            },
            "automation.kitchen_reload",
            "trigger",
            "from automation.kitchen_reload",
            id="automation",
        ),
        pytest.param(
            "automation",
            {
                "automation": {
                    "alias": "Kitchen reload",
                    "triggers": {"trigger": "event", "event_type": "test_event"},
                    "actions": {
                        "action": "homeassistant.reload_config_entry",
                        "target": {"entity_id": "binary_sensor.kitchen"},
                    },
                }
            },
            "automation.kitchen_reload",
            "trigger",
            "from an automation or script without an ID",
            id="automation_without_id",
        ),
        pytest.param(
            "script",
            {
                "script": {
                    "reload_kitchen": {
                        "sequence": {
                            "action": "homeassistant.reload_config_entry",
                            "target": {"entity_id": "binary_sensor.kitchen"},
                        }
                    }
                }
            },
            "script.reload_kitchen",
            "turn_on",
            "from script.reload_kitchen",
            id="script",
        ),
    ],
)
async def test_reload_config_entry_by_target_logs_caller(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    domain: str,
    config: dict[str, Any],
    entity_id: str,
    service: str,
    caller: str,
) -> None:
    """Test the deprecation warning names the automation or script."""
    await async_setup_component(hass, DOMAIN, {})
    entry = MockConfigEntry(domain="mockdomain")
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "binary_sensor",
        "mockdomain",
        "kitchen",
        suggested_object_id="kitchen",
        config_entry=entry,
    )
    assert await async_setup_component(hass, domain, config)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        return_value=None,
    ) as mock_reload:
        await hass.services.async_call(
            domain, service, {"entity_id": entity_id}, blocking=True
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(entry.entry_id)
    assert (
        f"Called {caller} with target {{'entity_id': ['binary_sensor.kitchen']}}"
    ) in caplog.text


async def test_reload_config_entry_by_target_logs_user(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the deprecation warning names the user of a direct action call."""
    await async_setup_component(hass, DOMAIN, {})
    entry = MockConfigEntry(domain="mockdomain")
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "binary_sensor",
        "mockdomain",
        "kitchen",
        suggested_object_id="kitchen",
        config_entry=entry,
    )

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        return_value=None,
    ):
        await hass.services.async_call(
            DOMAIN,
            "reload_config_entry",
            {"entity_id": "binary_sensor.kitchen"},
            blocking=True,
            context=ha.Context(user_id=hass_admin_user.id),
        )

    assert (
        "Called by user Mock User outside of automations and scripts with target "
        "{'entity_id': ['binary_sensor.kitchen']}"
    ) in caplog.text


async def test_reload_config_entry_by_entry_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test being able to reload a config entry by config entry id."""
    await async_setup_component(hass, DOMAIN, {})

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_reload",
        return_value=None,
    ) as mock_reload:
        await hass.services.async_call(
            DOMAIN,
            "reload_config_entry",
            {HomeAssistantServiceArgument.ENTRY_ID: "8955375327824e14ba89e4b29cc3ec9a"},
            blocking=True,
        )

    assert len(mock_reload.mock_calls) == 1
    assert mock_reload.mock_calls[0][1][0] == "8955375327824e14ba89e4b29cc3ec9a"
    assert "Reloading a config entry by target is deprecated" not in caplog.text


@pytest.mark.parametrize(
    "service", [HomeAssistantService.RESTART, HomeAssistantService.STOP]
)
async def test_raises_when_db_upgrade_in_progress(
    hass: HomeAssistant, service: str
) -> None:
    """Test an exception is raised when the database migration is in progress."""
    await async_setup_component(hass, DOMAIN, {})

    with (
        pytest.raises(
            HomeAssistantError,
            match=f"The system cannot {service} while a database upgrade is in progress",
        ),
        patch(
            "homeassistant.helpers.recorder.async_migration_in_progress",
            return_value=True,
        ) as mock_async_migration_in_progress,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            blocking=True,
        )
    assert mock_async_migration_in_progress.called

    with (
        patch(
            "homeassistant.helpers.recorder.async_migration_in_progress",
            return_value=False,
        ) as mock_async_migration_in_progress,
        patch("homeassistant.config.async_check_ha_config_file", return_value=None),
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            blocking=True,
        )

    assert mock_async_migration_in_progress.called


async def test_raises_when_config_is_invalid(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an exception is raised when the configuration is invalid."""
    await async_setup_component(hass, DOMAIN, {})

    with (
        pytest.raises(HomeAssistantError),
        patch(
            "homeassistant.helpers.recorder.async_migration_in_progress",
            return_value=False,
        ),
        patch(
            "homeassistant.config.async_check_ha_config_file", return_value=["Error 1"]
        ) as mock_async_check_ha_config_file,
    ):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.RESTART,
            blocking=True,
        )
    assert "The system cannot" in caplog.text
    assert "because the configuration is not valid" in caplog.text
    assert "Error 1" in caplog.text

    assert mock_async_check_ha_config_file.called
    caplog.clear()

    with (
        patch(
            "homeassistant.helpers.recorder.async_migration_in_progress",
            return_value=False,
        ),
        patch(
            "homeassistant.config.async_check_ha_config_file", return_value=None
        ) as mock_async_check_ha_config_file,
    ):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.RESTART,
            blocking=True,
        )

    assert mock_async_check_ha_config_file.called


@pytest.mark.parametrize(
    ("service_data", "safe_mode_enabled"),
    [
        ({}, False),
        ({HomeAssistantServiceArgument.SAFE_MODE: False}, False),
        ({HomeAssistantServiceArgument.SAFE_MODE: True}, True),
    ],
)
async def test_restart_homeassistant(
    hass: HomeAssistant, service_data: dict, safe_mode_enabled: bool
) -> None:
    """Test we can restart when there is no configuration error."""
    await async_setup_component(hass, DOMAIN, {})
    with (
        patch(
            "homeassistant.config.async_check_ha_config_file", return_value=None
        ) as mock_check,
        patch("homeassistant.config.async_enable_safe_mode") as mock_safe_mode,
        patch(
            "homeassistant.core.HomeAssistant.async_stop", return_value=None
        ) as mock_restart,
    ):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.RESTART,
            service_data,
            blocking=True,
        )
        assert mock_check.called
        await hass.async_block_till_done()
        assert mock_restart.called
        assert mock_safe_mode.called == safe_mode_enabled


async def test_stop_homeassistant(hass: HomeAssistant) -> None:
    """Test we can stop when there is a configuration error."""
    await async_setup_component(hass, DOMAIN, {})
    with (
        patch(
            "homeassistant.config.async_check_ha_config_file", return_value=None
        ) as mock_check,
        patch(
            "homeassistant.core.HomeAssistant.async_stop", return_value=None
        ) as mock_restart,
    ):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.STOP,
            blocking=True,
        )
        assert not mock_check.called
        await hass.async_block_till_done()
        assert mock_restart.called


async def test_save_persistent_states(hass: HomeAssistant) -> None:
    """Test we can call save_persistent_states."""
    await async_setup_component(hass, DOMAIN, {})
    with patch(
        "homeassistant.helpers.restore_state.RestoreStateData.async_save_persistent_states",
        return_value=None,
    ) as mock_save:
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.SAVE_PERSISTENT_STATES,
            blocking=True,
        )
        assert mock_save.called


async def test_reload_custom_templates(hass: HomeAssistant) -> None:
    """Test we can call reload_custom_templates."""
    await async_setup_component(hass, DOMAIN, {})
    with patch(
        "homeassistant.components.homeassistant.services.async_load_custom_templates",
        return_value=None,
    ) as mock_load_custom_templates:
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.RELOAD_CUSTOM_TEMPLATES,
            blocking=True,
        )
        assert mock_load_custom_templates.called


async def test_reload_all(hass: HomeAssistant) -> None:
    """Test reload_all service."""
    await async_setup_component(hass, DOMAIN, {})
    test1 = async_mock_service(hass, "test1", "reload")
    test2 = async_mock_service(hass, "test2", "reload")
    no_reload = async_mock_service(hass, "test3", "not_reload")
    notify = async_mock_service(hass, "notify", "reload")
    core_config = async_mock_service(hass, DOMAIN, "reload_core_config")
    themes = async_mock_service(hass, "frontend", "reload_themes")
    jinja = async_mock_service(hass, DOMAIN, "reload_custom_templates")

    with patch(
        "homeassistant.config.async_check_ha_config_file",
        return_value=None,
    ) as mock_async_check_ha_config_file:
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.RELOAD_ALL,
            blocking=True,
        )

    assert mock_async_check_ha_config_file.called
    assert len(test1) == 1
    assert len(test2) == 1
    assert len(no_reload) == 0
    assert len(notify) == 0
    assert len(core_config) == 1
    assert len(themes) == 1

    with (
        pytest.raises(
            HomeAssistantError,
            match=(
                "Cannot quick reload all YAML configurations"
                " because the configuration is "
                "not valid: Oh no, drama!"
            ),
        ),
        patch(
            "homeassistant.config.async_check_ha_config_file",
            return_value="Oh no, drama!",
        ) as mock_async_check_ha_config_file,
    ):
        await hass.services.async_call(
            DOMAIN,
            HomeAssistantService.RELOAD_ALL,
            blocking=True,
        )

    assert mock_async_check_ha_config_file.called

    # None have been called again
    assert len(test1) == 1
    assert len(test2) == 1
    assert len(core_config) == 1
    assert len(themes) == 1
    assert len(jinja) == 1


@pytest.mark.parametrize(
    ("arch", "bit_32", "installation_type", "venv", "expected_issues"),
    [
        ("i386", True, "Unknown", False, [("unsupported_local_deps", None)]),
        ("armhf", True, "Unknown", False, [("unsupported_local_deps", None)]),
        ("armv7", True, "Unknown", False, [("unsupported_local_deps", None)]),
        ("aarch64", False, "Unknown", False, [("unsupported_local_deps", None)]),
        ("generic-x86-64", False, "Unknown", False, [("unsupported_local_deps", None)]),
        (
            "i386",
            True,
            "Home Assistant Core",
            True,
            [
                (
                    "deprecated_method_architecture",
                    {"installation_type": "Core", "arch": "i386"},
                )
            ],
        ),
        (
            "armhf",
            True,
            "Home Assistant Core",
            True,
            [
                (
                    "deprecated_method_architecture",
                    {"installation_type": "Core", "arch": "armhf"},
                )
            ],
        ),
        (
            "armv7",
            True,
            "Home Assistant Core",
            True,
            [
                (
                    "deprecated_method_architecture",
                    {"installation_type": "Core", "arch": "armv7"},
                )
            ],
        ),
        (
            "aarch64",
            False,
            "Home Assistant Core",
            True,
            [("deprecated_method", {"installation_type": "Core", "arch": "aarch64"})],
        ),
        (
            "generic-x86-64",
            False,
            "Home Assistant Core",
            True,
            [
                (
                    "deprecated_method",
                    {"installation_type": "Core", "arch": "generic-x86-64"},
                )
            ],
        ),
    ],
)
async def test_deprecated_installation_issue_core(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    arch: str,
    bit_32: bool,
    installation_type: str,
    venv: bool,
    expected_issues: list[tuple[str, dict[str, str | None]]],
) -> None:
    """Test deprecated installation issue."""
    with (
        patch(
            "homeassistant.components.homeassistant.async_get_system_info",
            return_value={
                "installation_type": installation_type,
                "arch": arch,
                "docker": False,
                "virtualenv": venv,
            },
        ),
        patch(
            "homeassistant.components.homeassistant._is_32_bit",
            return_value=bit_32,
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    assert len(issue_registry.issues) == len(expected_issues)
    for expected_issue, expected_placeholders in expected_issues:
        issue = issue_registry.async_get_issue(DOMAIN, expected_issue)
        assert issue.domain == DOMAIN
        assert issue.severity == ir.IssueSeverity.WARNING
        assert issue.translation_placeholders == expected_placeholders


@pytest.mark.parametrize(
    "arch",
    [
        "i386",
        "armv7",
        "armhf",
    ],
)
async def test_deprecated_installation_issue_container_32bit(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    arch: str,
) -> None:
    """Test deprecated installation issue."""
    with (
        patch(
            "homeassistant.components.homeassistant.async_get_system_info",
            return_value={
                "installation_type": "Home Assistant Container",
                "container_arch": arch,
                "arch": arch,
                "docker": True,
                "virtualenv": False,
            },
        ),
        patch(
            "homeassistant.components.homeassistant._is_32_bit",
            return_value=True,
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    assert len(issue_registry.issues) == 1
    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_container")
    assert issue.domain == DOMAIN
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {"arch": arch}


async def test_remove_legacy_almond_user(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test the system user of the removed almond integration is removed."""
    almond_user = await hass.auth.async_create_system_user("Almond")
    other_user = await hass.auth.async_create_system_user("Other")
    hass_storage["almond"] = {
        "version": 1,
        "key": "almond",
        "data": {"almond_user": almond_user.id},
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert await hass.auth.async_get_user(almond_user.id) is None
    assert await hass.auth.async_get_user(other_user.id) is not None
    assert "almond" not in hass_storage


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"almond_user": "unknown"}, id="unknown_user"),
        pytest.param({}, id="no_user"),
    ],
)
async def test_remove_legacy_almond_store_without_user(
    hass: HomeAssistant, hass_storage: dict[str, Any], data: dict[str, Any]
) -> None:
    """Test the almond store is removed if it does not reference an existing user."""
    other_user = await hass.auth.async_create_system_user("Other")
    hass_storage["almond"] = {"version": 1, "key": "almond", "data": data}

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert await hass.auth.async_get_user(other_user.id) is not None
    assert "almond" not in hass_storage


async def test_no_legacy_almond_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test no user is removed without an almond store."""
    other_user = await hass.auth.async_create_system_user("Other")

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert await hass.auth.async_get_user(other_user.id) is not None


@pytest.mark.parametrize(
    ("module", "replacement", "constant_prefix"),
    [
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.CHECK_CONFIG,
            "SERVICE_",
            id="root-SERVICE_CHECK_CONFIG",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.RESTART,
            "SERVICE_HOMEASSISTANT_",
            id="root-SERVICE_HOMEASSISTANT_RESTART",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.STOP,
            "SERVICE_HOMEASSISTANT_",
            id="root-SERVICE_HOMEASSISTANT_STOP",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.RELOAD_ALL,
            "SERVICE_",
            id="root-SERVICE_RELOAD_ALL",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.RELOAD_CONFIG_ENTRY,
            "SERVICE_",
            id="root-SERVICE_RELOAD_CONFIG_ENTRY",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.RELOAD_CORE_CONFIG,
            "SERVICE_",
            id="root-SERVICE_RELOAD_CORE_CONFIG",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.RELOAD_CUSTOM_TEMPLATES,
            "SERVICE_",
            id="root-SERVICE_RELOAD_CUSTOM_TEMPLATES",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.SET_LOCATION,
            "SERVICE_",
            id="root-SERVICE_SET_LOCATION",
        ),
        pytest.param(
            homeassistant_integration,
            HomeAssistantService.UPDATE_ENTITY,
            "SERVICE_",
            id="root-SERVICE_UPDATE_ENTITY",
        ),
        pytest.param(
            homeassistant_integration.const,
            HomeAssistantService.RESTART,
            "SERVICE_HOMEASSISTANT_",
            id="const-SERVICE_HOMEASSISTANT_RESTART",
        ),
        pytest.param(
            homeassistant_integration.const,
            HomeAssistantService.STOP,
            "SERVICE_HOMEASSISTANT_",
            id="const-SERVICE_HOMEASSISTANT_STOP",
        ),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )


async def test_container_version_notifications(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
) -> None:
    """Container provides a Core update without adding an integration entry."""
    aioclient_mock.get(
        "https://version.home-assistant.io/stable.json",
        json={"channel": "stable", "homeassistant": {"default": "2027.1.0"}},
    )
    with (
        patch(
            "homeassistant.components.homeassistant.async_get_system_info",
            return_value={
                "installation_type": "Home Assistant Container",
                "arch": "x86_64",
                "docker": True,
                "virtualenv": False,
            },
        ),
        patch(
            "homeassistant.components.homeassistant._is_32_bit",
            return_value=False,
        ),
        patch("homeassistant.components.homeassistant.update.HA_VERSION", "2026.12.0"),
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.async_entries("version")
    state = hass.states.get("update.home_assistant_core_update")
    assert state is not None
    assert state.state == "on"
    assert state.attributes["latest_version"] == "2027.1.0"
    assert state.attributes["supported_features"] == 0
    registry_entry = entity_registry.async_get(state.entity_id)
    assert registry_entry is not None
    assert registry_entry.platform == DOMAIN
