"""Tests for home_connect light entities."""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call

from aiohomeconnect.model import (
    ApplianceType,
    ArrayOfEvents,
    ArrayOfSettings,
    Event,
    EventKey,
    EventMessage,
    EventType,
    GetSetting,
    HomeAppliance,
    SettingKey,
)
from aiohomeconnect.model.error import (
    ConflictError,
    HomeConnectApiError,
    HomeConnectError,
    UnauthorizedError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.home_connect.const import (
    BSH_AMBIENT_LIGHT_COLOR_CUSTOM_COLOR,
    DOMAIN,
)
from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

TEST_HC_APP = ApplianceType.HOOD


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.LIGHT]


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
@pytest.mark.parametrize(
    ("entity_key", "event_key", "updates"),
    [
        pytest.param(
            EventKey(SettingKey.COOKING_COMMON_LIGHTING.value),
            EventKey(SettingKey.COOKING_COMMON_LIGHTING.value),
            ((False, STATE_OFF), (True, STATE_ON)),
            id="setting",
        )
    ],
)
async def test_entity_is_created_when_data_first_arrives(
    hass: HomeAssistant,
    client: MagicMock,
    appliance: HomeAppliance,
    entity_registry: er.EntityRegistry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_key: EventKey,
    event_key: EventKey,
    updates: tuple[tuple[bool, str], ...],
) -> None:
    """Test entity creation when its setting is missing during setup."""
    original_get_settings = client.get_settings
    settings_response: ArrayOfSettings = await original_get_settings(appliance.ha_id)
    client.get_settings = AsyncMock(
        return_value=ArrayOfSettings(
            [
                setting
                for setting in settings_response.settings
                if setting.key.value != entity_key.value
            ]
        )
    )
    assert await integration_setup(client)

    unique_id = f"{appliance.ha_id}-{entity_key.value}"
    assert (
        entity_registry.async_get_entity_id(Platform.LIGHT, DOMAIN, unique_id) is None
    )

    for event_value, expected_state in updates:
        await client.add_events(
            [
                EventMessage(
                    appliance.ha_id,
                    EventType.NOTIFY,
                    ArrayOfEvents(
                        [
                            Event(
                                event_key,
                                event_key.value,
                                0,
                                level="",
                                handling="",
                                value=event_value,
                            )
                        ]
                    ),
                )
            ]
        )
        await hass.async_block_till_done()

        entity_id = entity_registry.async_get_entity_id(
            Platform.LIGHT, DOMAIN, unique_id
        )
        assert entity_id
        assert hass.states.is_state(entity_id, expected_state)


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_paired_depaired_devices_flow(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test device removal and re-addition on API events."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    assert device
    entity_entries = entity_registry.entities.get_entries_for_device_id(device.id)
    assert entity_entries

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.DEPAIRED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    assert not device
    for entity_entry in entity_entries:
        assert not entity_registry.async_get(entity_entry.entity_id)

    # Now that all everything related to the device is removed, pair it again
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.PAIRED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    for entity_entry in entity_entries:
        assert entity_registry.async_get(entity_entry.entity_id)


@pytest.mark.parametrize(
    ("appliance", "keys_to_check"),
    [
        (
            ApplianceType.HOOD,
            (SettingKey.COOKING_COMMON_LIGHTING,),
        )
    ],
    indirect=["appliance"],
)
async def test_connected_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    keys_to_check: tuple,
) -> None:
    """Test that devices reconnected.

    Specifically those devices whose settings, status, etc. could
    not be obtained while disconnected and once connected, the entities are added.
    """
    get_settings_original_mock = client.get_settings

    async def get_settings_side_effect(ha_id: str):
        if ha_id == appliance.ha_id:
            raise HomeConnectApiError(
                "SDK.Error.HomeAppliance.Connection.Initialization.Failed"
            )
        return await get_settings_original_mock.side_effect(ha_id)

    client.get_settings = AsyncMock(side_effect=get_settings_side_effect)
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    client.get_settings = get_settings_original_mock

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    assert device
    for key in keys_to_check:
        assert not entity_registry.async_get_entity_id(
            Platform.LIGHT,
            DOMAIN,
            f"{appliance.ha_id}-{key}",
        )

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    for key in keys_to_check:
        assert entity_registry.async_get_entity_id(
            Platform.LIGHT,
            DOMAIN,
            f"{appliance.ha_id}-{key}",
        )


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_light_availability(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test light entities availability based on appliance connection."""
    entity_ids = [
        "light.hood_functional_light",
    ]
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state != STATE_UNAVAILABLE

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.DISCONNECTED,
                ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.CONNECTED,
                ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("entity_id", "settings", "expected_state", "expected_color"),
    [
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: False,
                SettingKey.COOKING_COMMON_LIGHTING_BRIGHTNESS: 25,
            },
            STATE_OFF,
            None,
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS: 80,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR: (
                    BSH_AMBIENT_LIGHT_COLOR_CUSTOM_COLOR
                ),
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR: "#ff0000",
            },
            STATE_ON,
            (255, 0, 0),
        ),
    ],
    ids=["brightness light", "color light"],
)
@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_light_async_update_fetches_all_used_settings(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    settings: dict[SettingKey, bool | int | str],
    expected_state: str,
    expected_color: tuple[int, int, int] | None,
) -> None:
    """Test manual updates fetch each setting used by the light."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    client.get_setting = AsyncMock(
        side_effect=lambda ha_id, setting_key: GetSetting(
            setting_key, setting_key.value, settings[setting_key]
        )
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    client.get_setting.assert_has_awaits(
        [call(appliance.ha_id, setting_key=setting_key) for setting_key in settings]
    )
    assert client.get_setting.await_count == len(settings)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes.get(LightEntityStateAttribute.RGB_COLOR) == expected_color


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_light_async_update_skips_missing_brightness_setting(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test manual updates skip an optional setting missing from the appliance."""
    original_get_settings_side_effect = client.get_settings.side_effect
    assert original_get_settings_side_effect

    async def get_settings_without_brightness(ha_id: str) -> ArrayOfSettings:
        settings = await original_get_settings_side_effect(ha_id)
        if ha_id != appliance.ha_id:
            return settings
        return ArrayOfSettings(
            [
                setting
                for setting in settings.settings
                if setting.key != SettingKey.COOKING_COMMON_LIGHTING_BRIGHTNESS
            ]
        )

    client.get_settings = AsyncMock(side_effect=get_settings_without_brightness)
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    client.get_setting = AsyncMock(
        return_value=GetSetting(
            SettingKey.COOKING_COMMON_LIGHTING,
            SettingKey.COOKING_COMMON_LIGHTING.value,
            False,
        )
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: "light.hood_functional_light"},
        blocking=True,
    )

    client.get_setting.assert_awaited_once_with(
        appliance.ha_id, setting_key=SettingKey.COOKING_COMMON_LIGHTING
    )
    state = hass.states.get("light.hood_functional_light")
    assert state
    assert state.state == STATE_OFF
    assert LightEntityStateAttribute.BRIGHTNESS not in state.attributes


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_light_async_update_additional_unauthorized_error_starts_reauth(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unauthorized updates start reauth and still fetch all light settings."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    primary_setting = SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED
    brightness_setting = SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS
    color_setting = SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR
    custom_color_setting = SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR

    async def get_setting(ha_id: str, setting_key: SettingKey) -> GetSetting:
        if setting_key == brightness_setting:
            raise UnauthorizedError("unauthorized")
        return GetSetting(setting_key, setting_key.value, True)

    client.get_setting = AsyncMock(side_effect=get_setting)

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: "light.hood_ambient_light"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert client.get_setting.await_args_list == [
        call(appliance.ha_id, setting_key=primary_setting),
        call(appliance.ha_id, setting_key=brightness_setting),
        call(appliance.ha_id, setting_key=color_setting),
        call(appliance.ha_id, setting_key=custom_color_setting),
    ]
    assert "Error fetching state of light.hood_ambient_light" in caplog.text
    flows_in_progress = hass.config_entries.flow.async_progress()
    assert len(flows_in_progress) == 1
    assert flows_in_progress[0]["context"]["entry_id"] == config_entry.entry_id
    assert flows_in_progress[0]["context"]["source"] == "reauth"


@pytest.mark.parametrize(
    ("failed_setting", "expected_state"),
    [
        (SettingKey.COOKING_COMMON_LIGHTING, STATE_UNAVAILABLE),
        (SettingKey.COOKING_COMMON_LIGHTING_BRIGHTNESS, STATE_ON),
    ],
    ids=["primary setting", "brightness setting"],
)
@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_light_async_update_availability_uses_primary_setting(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    failed_setting: SettingKey,
    expected_state: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test only a failure updating the primary setting marks the light unavailable."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    async def get_setting(ha_id: str, setting_key: SettingKey) -> GetSetting:
        if setting_key is failed_setting:
            raise ConflictError("SDK.Error.UnsupportedSetting")
        value = setting_key is SettingKey.COOKING_COMMON_LIGHTING
        return GetSetting(setting_key, setting_key.value, value)

    client.get_setting = AsyncMock(side_effect=get_setting)
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: "light.hood_functional_light"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.is_state("light.hood_functional_light", expected_state)
    assert "Error fetching state of light.hood_functional_light" in caplog.text


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
async def test_light_secondary_setting_does_not_restore_primary_availability(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test dependent setting events do not restore availability after a primary failure."""
    entity_id = "light.hood_functional_light"
    primary_setting = SettingKey.COOKING_COMMON_LIGHTING
    brightness_setting = SettingKey.COOKING_COMMON_LIGHTING_BRIGHTNESS

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    client.get_setting = AsyncMock(
        side_effect=ConflictError("SDK.Error.UnsupportedSetting")
    )
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    event_key = EventKey(brightness_setting)
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=50,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    async def get_setting(ha_id: str, setting_key: SettingKey) -> GetSetting:
        value = setting_key is primary_setting
        return GetSetting(setting_key, setting_key.value, value)

    client.get_setting = AsyncMock(side_effect=get_setting)
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert hass.states.is_state(entity_id, STATE_ON)


@pytest.mark.parametrize(
    (
        "entity_id",
        "set_settings_args",
        "service",
        "service_data",
        "expected_attributes",
        "state",
        "appliance",
    ),
    [
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: True,
            },
            LightService.TURN_ON,
            {},
            {},
            STATE_ON,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: True,
                SettingKey.COOKING_COMMON_LIGHTING_BRIGHTNESS: 80,
            },
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 199},
            {LightEntityStateAttribute.BRIGHTNESS: 199},
            STATE_ON,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: False,
            },
            LightService.TURN_OFF,
            {},
            {},
            STATE_OFF,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS: 80,
            },
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 199},
            {LightEntityStateAttribute.BRIGHTNESS: 199},
            STATE_ON,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: False,
            },
            LightService.TURN_OFF,
            {},
            {},
            STATE_OFF,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
            },
            LightService.TURN_ON,
            {},
            {},
            STATE_ON,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR: (
                    BSH_AMBIENT_LIGHT_COLOR_CUSTOM_COLOR
                ),
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR: "#ffff00",
            },
            LightService.TURN_ON,
            {
                LightServiceArgument.RGB_COLOR: (255, 255, 0),
            },
            {
                LightEntityStateAttribute.RGB_COLOR: (255, 255, 0),
            },
            STATE_ON,
            ApplianceType.HOOD,
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR: (
                    BSH_AMBIENT_LIGHT_COLOR_CUSTOM_COLOR
                ),
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR: "#b5adcc",
            },
            LightService.TURN_ON,
            {
                LightServiceArgument.HS_COLOR: (255.484, 15.196),
                LightServiceArgument.BRIGHTNESS: 199,
            },
            {
                LightEntityStateAttribute.HS_COLOR: (255.484, 15.196),
                LightEntityStateAttribute.BRIGHTNESS: 199,
            },
            STATE_ON,
            ApplianceType.HOOD,
        ),
        (
            "light.fridgefreezer_external_light",
            {
                SettingKey.REFRIGERATION_COMMON_LIGHT_EXTERNAL_POWER: True,
            },
            LightService.TURN_ON,
            {},
            {},
            STATE_ON,
            ApplianceType.FRIDGE_FREEZER,
        ),
    ],
    indirect=["appliance"],
)
async def test_light_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_id: str,
    set_settings_args: dict[SettingKey, Any],
    service: str,
    service_data: dict[str, Any],
    expected_attributes: dict[str, Any],
    state: str,
    appliance: HomeAppliance,
) -> None:
    """Test light functionality."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    data = {**service_data, TargetKey.ENTITY_ID: entity_id}
    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {key: value for key, value in data.items() if value is not None},
    )
    await hass.async_block_till_done()
    client.set_setting.assert_has_calls(
        [
            call(appliance.ha_id, setting_key=setting_key, value=value)
            for setting_key, value in set_settings_args.items()
        ]
    )
    entity_state = hass.states.get(entity_id)
    assert entity_state is not None
    assert entity_state.state == state
    for key, value in expected_attributes.items():
        assert entity_state.attributes[key] == value


@pytest.mark.parametrize(
    (
        "entity_id",
        "events",
        "appliance",
    ),
    [
        (
            "light.hood_ambient_light",
            {
                EventKey.BSH_COMMON_SETTING_AMBIENT_LIGHT_COLOR: (
                    "BSH.Common.EnumType.AmbientLightColor.Color1"
                ),
            },
            ApplianceType.HOOD,
        ),
    ],
    indirect=["appliance"],
)
async def test_light_color_different_than_custom(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_id: str,
    events: dict[EventKey, Any],
    appliance: HomeAppliance,
) -> None:
    """Test light color attributes not set if color differs from custom."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            LightServiceArgument.RGB_COLOR: (255, 255, 0),
            TargetKey.ENTITY_ID: entity_id,
        },
    )
    await hass.async_block_till_done()
    entity_state = hass.states.get(entity_id)
    assert entity_state is not None
    assert entity_state.state == STATE_ON
    assert entity_state.attributes[LightEntityStateAttribute.RGB_COLOR] is not None
    assert entity_state.attributes[LightEntityStateAttribute.HS_COLOR] is not None

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=value,
                        )
                        for event_key, value in events.items()
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    entity_state = hass.states.get(entity_id)
    assert entity_state is not None
    assert entity_state.state == STATE_ON
    assert entity_state.attributes[LightEntityStateAttribute.RGB_COLOR] is None
    assert entity_state.attributes[LightEntityStateAttribute.HS_COLOR] is None


@pytest.mark.parametrize(
    (
        "entity_id",
        "setting",
        "service",
        "service_data",
        "attr_side_effect",
        "exception_match",
    ),
    [
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: True,
            },
            LightService.TURN_ON,
            {},
            [HomeConnectError, HomeConnectError],
            r"Error.*turn.*on.*",
        ),
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: True,
                SettingKey.COOKING_COMMON_LIGHTING_BRIGHTNESS: 70,
            },
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 200},
            [HomeConnectError, HomeConnectError],
            r"Error.*turn.*on.*",
        ),
        (
            "light.hood_functional_light",
            {
                SettingKey.COOKING_COMMON_LIGHTING: False,
            },
            LightService.TURN_OFF,
            {},
            [HomeConnectError, HomeConnectError],
            r"Error.*turn.*off.*",
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS: 70,
            },
            LightService.TURN_ON,
            {},
            [HomeConnectError, HomeConnectError],
            r"Error.*turn.*on.*",
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS: 70,
            },
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 200},
            [HomeConnectError, None, HomeConnectError],
            r"Error.*set.*brightness.*",
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS: 70,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR: 70,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR: "#ffff00",
            },
            LightService.TURN_ON,
            {LightServiceArgument.RGB_COLOR: (255, 255, 0)},
            [HomeConnectError, None, HomeConnectError],
            r"Error.*select.*custom color.*",
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_BRIGHTNESS: 70,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR: (
                    BSH_AMBIENT_LIGHT_COLOR_CUSTOM_COLOR
                ),
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR: "#ffff00",
            },
            LightService.TURN_ON,
            {LightServiceArgument.RGB_COLOR: (255, 255, 0)},
            [HomeConnectError, None, None, HomeConnectError],
            r"Error.*set.*color.*",
        ),
        (
            "light.hood_ambient_light",
            {
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_ENABLED: True,
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR: (
                    BSH_AMBIENT_LIGHT_COLOR_CUSTOM_COLOR
                ),
                SettingKey.BSH_COMMON_AMBIENT_LIGHT_CUSTOM_COLOR: "#b5adcc",
            },
            LightService.TURN_ON,
            {
                LightServiceArgument.HS_COLOR: (255.484, 15.196),
                LightServiceArgument.BRIGHTNESS: 199,
            },
            [HomeConnectError, None, None, HomeConnectError],
            r"Error.*set.*color.*",
        ),
    ],
)
async def test_light_exception_handling(
    hass: HomeAssistant,
    client_with_exception: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_id: str,
    setting: dict[SettingKey, dict[str, Any]],
    service: str,
    service_data: dict,
    attr_side_effect: list[type[HomeConnectError] | None],
    exception_match: str,
) -> None:
    """Test light exception handling."""
    client_with_exception.get_settings.side_effect = None
    client_with_exception.get_settings.return_value = ArrayOfSettings(
        [
            GetSetting(
                key=setting_key,
                raw_key=setting_key.value,
                value=value,
            )
            for setting_key, value in setting.items()
        ]
    )
    client_with_exception.set_setting.side_effect = [
        exception() if exception else None for exception in attr_side_effect
    ]
    assert await integration_setup(client_with_exception)
    assert config_entry.state is ConfigEntryState.LOADED

    # Assert that an exception is called.
    with pytest.raises(HomeConnectError):
        await client_with_exception.set_setting()

    service_data[TargetKey.ENTITY_ID] = entity_id
    with pytest.raises(HomeAssistantError, match=exception_match):
        await hass.services.async_call(
            LIGHT_DOMAIN, service, service_data, blocking=True
        )
    assert client_with_exception.set_setting.call_count == len(attr_side_effect)
