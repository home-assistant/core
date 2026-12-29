"""Support for Z-Wave controls using the select platform."""

from typing import cast, override

from zwave_js_server.const import TARGET_VALUE_PROPERTY, CommandClass
from zwave_js_server.const.command_class.lock import TARGET_MODE_PROPERTY, DoorLockMode
from zwave_js_server.const.command_class.protection import LOCAL_PROPERTY, RF_PROPERTY
from zwave_js_server.const.command_class.sound_switch import (
    DEFAULT_TONE_ID_PROPERTY,
    TONE_ID_PROPERTY,
    ToneID,
)
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.value import (
    ConfigurationValue,
    ConfigurationValueType,
    Value as ZwaveValue,
)

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntity,
    SelectEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONFIG_PARAMETER_WRITEABLE_VALUE_SCHEMA,
    DOMAIN,
    DOOR_LOCK_CURRENT_MODE_SCHEMA,
    EVENT_METADATA_UPDATED,
    SIREN_TONE_SCHEMA,
    SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
)
from .entity import NewZwaveDiscoveryInfo, ZWaveBaseEntity
from .models import (
    BaseDiscoverySchemaDataTemplate,
    NewZWaveDiscoverySchema,
    ValueType,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0

# Tone IDs the default tone select doesn't offer as options
EXCLUDED_DEFAULT_TONE_IDS = (ToneID.DEFAULT, ToneID.OFF)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave Select entity from Config Entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_select(info: NewZwaveDiscoveryInfo) -> None:
        """Add Z-Wave select entity."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        async_add_entities([info.entity_class(config_entry, driver, info)])

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{SELECT_DOMAIN}",
            async_add_select,
        )
    )


class ZwaveSelectEntity(ZWaveBaseEntity, SelectEntity):
    """Representation of a Z-Wave select entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveSelectEntity entity."""
        super().__init__(config_entry, driver, info)

        # Entity class attributes
        self._attr_name = self.generate_name(include_value_name=True)
        self._attr_options = list(self.info.primary_value.metadata.states.values())

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        if (value := self.info.primary_value.value) is None:
            return None
        return self.info.primary_value.metadata.states.get(str(value))

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        key = next(
            key
            for key, val in self.info.primary_value.metadata.states.items()
            if val == option
        )
        await self._async_set_value(self.info.primary_value, int(key))


class ZWaveDoorLockSelectEntity(ZwaveSelectEntity):
    """Representation of a Z-Wave door lock CC mode select entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveDoorLockSelectEntity entity."""
        super().__init__(config_entry, driver, info)
        target_value = self.get_zwave_value(TARGET_MODE_PROPERTY)
        # We know we can assert because this value is part of the discovery schema
        assert target_value is not None
        self._target_value = target_value

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.info.node.on(EVENT_METADATA_UPDATED, self._target_metadata_updated)
        )

    @callback
    def _target_metadata_updated(self, event_data: dict) -> None:
        """Write state when the target mode metadata changes the options."""
        if event_data["value"].value_id != self._target_value.value_id:
            return
        self.async_write_ha_state()

    @property
    @override
    def options(self) -> list[str]:
        """Return a set of selectable options."""
        return [
            val
            for key, val in self._target_value.metadata.states.items()
            if int(key) != DoorLockMode.UNKNOWN
        ]

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        # Report no current option for modes that can't be set,
        # so select next and previous start from the first and last option.
        if (current_option := super().current_option) not in self.options:
            return None
        return current_option

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        key = next(
            key
            for key, val in self._target_value.metadata.states.items()
            if val == option
        )
        await self._async_set_value(self._target_value, int(key))


class ZWaveConfigParameterSelectEntity(ZwaveSelectEntity):
    """Representation of a Z-Wave config parameter select."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveConfigParameterSelect entity."""
        super().__init__(config_entry, driver, info)

        property_key_name = self.info.primary_value.property_key_name
        # Entity class attributes
        self._attr_name = self.generate_name(
            alternate_value_name=self.info.primary_value.property_name,
            additional_info=[property_key_name] if property_key_name else None,
        )


class ZwaveDefaultToneSelectEntity(ZWaveBaseEntity, SelectEntity):
    """Representation of a Z-Wave default tone select entity."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveDefaultToneSelectEntity entity."""
        super().__init__(config_entry, driver, info)
        self._tones_value = self.get_zwave_value(
            TONE_ID_PROPERTY, command_class=CommandClass.SOUND_SWITCH
        )

        # Entity class attributes
        self._attr_name = self.generate_name(alternate_value_name="Default tone")

    @property
    @override
    def options(self) -> list[str]:
        """Return a set of selectable options."""
        # We know we can assert because this value is part of the discovery schema
        assert self._tones_value
        return [
            val
            for key, val in self._tones_value.metadata.states.items()
            if int(key) not in EXCLUDED_DEFAULT_TONE_IDS
        ]

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        # We know we can assert because this value is part of the discovery schema
        assert self._tones_value
        value = self.info.primary_value.value
        if value is None or int(value) in EXCLUDED_DEFAULT_TONE_IDS:
            return None
        return self._tones_value.metadata.states.get(str(value))

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        # We know we can assert because this value is part of the discovery schema
        assert self._tones_value
        key = next(
            key
            for key, val in self._tones_value.metadata.states.items()
            if val == option
        )
        await self._async_set_value(self.info.primary_value, int(key))


class ZwaveMultilevelSwitchSelectEntity(ZWaveBaseEntity, SelectEntity):
    """Representation of a Z-Wave Multilevel Switch CC select entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveMultilevelSwitchSelectEntity entity."""
        super().__init__(config_entry, driver, info)
        self._target_value = self.get_zwave_value(TARGET_VALUE_PROPERTY)
        assert self.info.platform_data_template
        self._lookup_map = cast(
            dict[int, str], self.info.platform_data_template.static_data
        )

        # Entity class attributes
        self._attr_options = list(self._lookup_map.values())

    @property
    @override
    def current_option(self) -> str | None:
        """Return the selected entity option to represent the entity state."""
        if (value := self.info.primary_value.value) is None:
            return None
        return self._lookup_map.get(int(value))

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        assert self._target_value is not None
        key = next(key for key, val in self._lookup_map.items() if val == option)
        await self._async_set_value(self._target_value, int(key))


def _is_enumerated_config_parameter(value: ZwaveValue) -> bool:
    """Return if the Configuration CC value is an enumerated parameter."""
    return (
        cast(ConfigurationValue, value).configuration_value_type
        == ConfigurationValueType.ENUMERATED
    )


DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    # FortrezZ SSA1/SSA2/SSA3
    NewZWaveDiscoverySchema(
        platform=Platform.SELECT,
        manufacturer_id={0x0084},
        product_id={0x0107, 0x0108, 0x0109, 0x010B, 0x0205},
        product_type={0x0311, 0x0313, 0x0331, 0x0341, 0x0343},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        data_template=BaseDiscoverySchemaDataTemplate(
            {
                0: "Off",
                33: "Strobe ONLY",
                66: "Siren ONLY",
                99: "Siren & Strobe FULL Alarm",
            },
        ),
        entity_description=SelectEntityDescription(key="multilevel_switch"),
        entity_class=ZwaveMultilevelSwitchSelectEntity,
    ),
    # Door Lock CC current lock mode select
    NewZWaveDiscoverySchema(
        platform=Platform.SELECT,
        primary_value=DOOR_LOCK_CURRENT_MODE_SCHEMA,
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.DOOR_LOCK},
                property={TARGET_MODE_PROPERTY},
                type={ValueType.NUMBER},
            )
        ],
        entity_description=SelectEntityDescription(
            key="door_lock_mode", entity_category=EntityCategory.CONFIG
        ),
        entity_class=ZWaveDoorLockSelectEntity,
    ),
    # Merten 507801 Connect Roller Shutter.
    # Disable endpoint 2, as it has no practical function. CC: Protection
    NewZWaveDiscoverySchema(
        platform=Platform.SELECT,
        manufacturer_id={0x007A},
        product_id={0x0001},
        product_type={0x8003},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.PROTECTION},
            property={LOCAL_PROPERTY, RF_PROPERTY},
            endpoint={2},
            type={ValueType.NUMBER},
        ),
        entity_description=SelectEntityDescription(
            key="protection",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZwaveSelectEntity,
    ),
    # Protection CC
    NewZWaveDiscoverySchema(
        platform=Platform.SELECT,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.PROTECTION},
            property={LOCAL_PROPERTY, RF_PROPERTY},
            type={ValueType.NUMBER},
        ),
        entity_description=SelectEntityDescription(
            key="protection", entity_category=EntityCategory.CONFIG
        ),
        entity_class=ZwaveSelectEntity,
    ),
    # Sound Switch CC default tone
    NewZWaveDiscoverySchema(
        platform=Platform.SELECT,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SOUND_SWITCH},
            property={DEFAULT_TONE_ID_PROPERTY},
            type={ValueType.NUMBER},
        ),
        required_values=[SIREN_TONE_SCHEMA],
        entity_description=SelectEntityDescription(key="default_tone"),
        entity_class=ZwaveDefaultToneSelectEntity,
    ),
    # Configuration CC parameters
    NewZWaveDiscoverySchema(
        platform=Platform.SELECT,
        primary_value=CONFIG_PARAMETER_WRITEABLE_VALUE_SCHEMA,
        primary_value_filter=_is_enumerated_config_parameter,
        entity_description=SelectEntityDescription(
            key="config_parameter",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveConfigParameterSelectEntity,
    ),
]
