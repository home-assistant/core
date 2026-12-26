"""Component providing support for Reolink binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from reolink_aio.api import (
    FACE_DETECTION_TYPE,
    PACKAGE_DETECTION_TYPE,
    PERSON_DETECTION_TYPE,
    PET_DETECTION_TYPE,
    VEHICLE_DETECTION_TYPE,
    Host,
)

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    ReolinkChannelCoordinatorEntity,
    ReolinkChannelEntityDescription,
    ReolinkEntityDescription,
)
from .util import ReolinkConfigEntry, ReolinkData

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ReolinkBinarySensorEntityDescription(
    BinarySensorEntityDescription,
    ReolinkChannelEntityDescription,
):
    """A class that describes binary sensor entities."""

    value: Callable[[Host, int, int | None], bool]


@dataclass(frozen=True, kw_only=True)
class ReolinkSmartAIBinarySensorEntityDescription(
    BinarySensorEntityDescription,
    ReolinkEntityDescription,
):
    """A class that describes Smart AI binary sensor entities."""

    smart_type: str
    value: Callable[[Host, int, int | None, int], bool]
    supported: Callable[[Host, int, int | None, int], bool] = lambda api, ch, sub, loc: (
        True
    )


@dataclass(frozen=True, kw_only=True)
class ReolinkIndexBinarySensorEntityDescription(
    BinarySensorEntityDescription,
    ReolinkEntityDescription,
):
    """A class that describes binary sensor entities with an extra index."""

    value: Callable[[Host, int, int], bool | None]
    supported: Callable[[Host, int, int], bool] = lambda api, ch, idx: True


BINARY_PUSH_SENSORS = (
    ReolinkBinarySensorEntityDescription(
        key="motion",
        cmd_id=33,
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.motion_detected(ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "motion_detection", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key=FACE_DETECTION_TYPE,
        cmd_id=33,
        translation_key="face",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected(FACE_DETECTION_TYPE, ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_face", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key="person",
        cmd_id=[33, 600, 696],
        translation_key="person",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected(PERSON_DETECTION_TYPE, ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_people", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key=VEHICLE_DETECTION_TYPE,
        cmd_id=[33, 600, 696],
        translation_key="vehicle",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected(VEHICLE_DETECTION_TYPE, ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_vehicle", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key="non-motor_vehicle",
        cmd_id=[600, 696],
        translation_key="non-motor_vehicle",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected("non-motor vehicle", ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_non-motor vehicle", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key="pet",
        cmd_id=[33, 600, 696],
        translation_key="pet",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected(PET_DETECTION_TYPE, ch, sub),
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_dog_cat", sub)
            and not api.supported(ch, "ai_animal", sub)
        ),
    ),
    ReolinkBinarySensorEntityDescription(
        key="pet",
        cmd_id=[33, 600, 696],
        translation_key="animal",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected(PET_DETECTION_TYPE, ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_animal", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key=PACKAGE_DETECTION_TYPE,
        cmd_id=[33, 600, 696],
        translation_key="package",
        device_class=BinarySensorDeviceClass.MOTION,
        lens_entity=True,
        value=lambda api, ch, sub: api.ai_detected(PACKAGE_DETECTION_TYPE, ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_package", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key="visitor",
        cmd_id=33,
        translation_key="visitor",
        value=lambda api, ch, sub: api.visitor_detected(ch),
        supported=lambda api, ch, sub: api.supported(ch, "visitor", sub),
        always_available=True,
    ),
    ReolinkBinarySensorEntityDescription(
        key="cry",
        cmd_id=[33],
        translation_key="cry",
        value=lambda api, ch, sub: api.ai_detected("cry", ch, sub),
        supported=lambda api, ch, sub: api.supported(ch, "ai_cry", sub),
    ),
    ReolinkBinarySensorEntityDescription(
        key="tamper",
        translation_key="tamper",
        cmd_id=[33],
        device_class=BinarySensorDeviceClass.TAMPER,
        value=lambda api, ch, sub: api.baichuan.tamper_state(ch),
        supported=lambda api, ch, sub: api.supported(ch, "tamper", sub),
    ),
)

BINARY_SENSORS = (
    ReolinkBinarySensorEntityDescription(
        key="sleep",
        cmd_id=145,
        cmd_key="GetChannelstatus",
        translation_key="sleep",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda api, ch, sub: api.sleeping(ch),
        supported=lambda api, ch, sub: api.supported(ch, "sleep", sub),
    ),
)

BINARY_SMART_AI_SENSORS = (
    ReolinkSmartAIBinarySensorEntityDescription(
        key="crossline_person",
        smart_type="crossline",
        cmd_id=33,
        translation_key="crossline_person",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "crossline", loc, "people", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_crossline", sub)
            and "people" in api.baichuan.smart_ai_type_list(ch, "crossline", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="crossline_vehicle",
        smart_type="crossline",
        cmd_id=33,
        translation_key="crossline_vehicle",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "crossline", loc, "vehicle", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_crossline", sub)
            and "vehicle" in api.baichuan.smart_ai_type_list(ch, "crossline", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="crossline_dog_cat",
        smart_type="crossline",
        cmd_id=33,
        translation_key="crossline_dog_cat",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "crossline", loc, "dog_cat", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_crossline", sub)
            and "dog_cat" in api.baichuan.smart_ai_type_list(ch, "crossline", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="intrusion_person",
        smart_type="intrusion",
        cmd_id=33,
        translation_key="intrusion_person",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "intrusion", loc, "people", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_intrusion", sub)
            and "people" in api.baichuan.smart_ai_type_list(ch, "intrusion", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="intrusion_vehicle",
        smart_type="intrusion",
        cmd_id=33,
        translation_key="intrusion_vehicle",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "intrusion", loc, "vehicle", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_intrusion", sub)
            and "vehicle" in api.baichuan.smart_ai_type_list(ch, "intrusion", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="intrusion_dog_cat",
        smart_type="intrusion",
        cmd_id=33,
        translation_key="intrusion_dog_cat",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "intrusion", loc, "dog_cat", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_intrusion", sub)
            and "dog_cat" in api.baichuan.smart_ai_type_list(ch, "intrusion", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="linger_person",
        smart_type="loitering",
        cmd_id=33,
        translation_key="linger_person",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "loitering", loc, "people", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_linger", sub)
            and "people" in api.baichuan.smart_ai_type_list(ch, "loitering", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="linger_vehicle",
        smart_type="loitering",
        cmd_id=33,
        translation_key="linger_vehicle",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "loitering", loc, "vehicle", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_linger", sub)
            and "vehicle" in api.baichuan.smart_ai_type_list(ch, "loitering", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="linger_dog_cat",
        smart_type="loitering",
        cmd_id=33,
        translation_key="linger_dog_cat",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "loitering", loc, "dog_cat", sub
        ),
        supported=lambda api, ch, sub, loc: (
            api.supported(ch, "ai_linger", sub)
            and "dog_cat" in api.baichuan.smart_ai_type_list(ch, "loitering", loc)
        ),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="forgotten_item",
        smart_type="legacy",
        cmd_id=33,
        translation_key="forgotten_item",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "legacy", loc, sub_channel=sub
        ),
        supported=lambda api, ch, sub, loc: api.supported(ch, "ai_forgotten_item", sub),
    ),
    ReolinkSmartAIBinarySensorEntityDescription(
        key="taken_item",
        smart_type="loss",
        cmd_id=33,
        translation_key="taken_item",
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_state(
            ch, "loss", loc, sub_channel=sub
        ),
        supported=lambda api, ch, sub, loc: api.supported(ch, "ai_taken_item", sub),
    ),
)

BINARY_IO_INPUT_SENSOR = ReolinkIndexBinarySensorEntityDescription(
    key="io_input",
    cmd_id=677,
    translation_key="io_input",
    value=lambda api, ch, idx: api.baichuan.io_input_state(ch, idx),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ReolinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Reolink IP Camera."""
    reolink_data: ReolinkData = config_entry.runtime_data
    api = reolink_data.host.api

    entities: list[BinarySensorEntity] = []
    for channel in api.stream_channels:
        entities.extend(
            ReolinkPushBinarySensorEntity(
                reolink_data, channel, sub_channel, entity_description
            )
            for entity_description in BINARY_PUSH_SENSORS
            for sub_channel in api.sub_channels(channel)
            if entity_description.supported(api, channel, sub_channel)
        )
        entities.extend(
            ReolinkBinarySensorEntity(
                reolink_data, channel, sub_channel, entity_description
            )
            for entity_description in BINARY_SENSORS
            for sub_channel in api.sub_channels(channel)
            if entity_description.supported(api, channel, sub_channel)
        )
        entities.extend(
            ReolinkSmartAIBinarySensorEntity(
                reolink_data, channel, sub_channel, location, entity_description
            )
            for entity_description in BINARY_SMART_AI_SENSORS
            for sub_channel in api.sub_channels(channel)
            for location in api.baichuan.smart_location_list(
                channel, entity_description.smart_type
            )
            if entity_description.supported(api, channel, sub_channel, location)
        )
        entities.extend(
            ReolinkIndexBinarySensorEntity(
                reolink_data, channel, index, BINARY_IO_INPUT_SENSOR
            )
            for index in api.baichuan.io_inputs(channel)
        )

    async_add_entities(entities)


class ReolinkBinarySensorEntity(ReolinkChannelCoordinatorEntity, BinarySensorEntity):
    """Base binary-sensor class for Reolink IP camera."""

    entity_description: ReolinkBinarySensorEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        entity_description: ReolinkBinarySensorEntityDescription,
    ) -> None:
        """Initialize Reolink binary sensor."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel, sub_channel)

    @property
    @override
    def is_on(self) -> bool:
        """State of the sensor."""
        return self.entity_description.value(
            self._host.api, self._channel, self._sub_channel
        )


class ReolinkPushBinarySensorEntity(ReolinkBinarySensorEntity):
    """Binary-sensor class for Reolink IP camera motion sensors."""

    @override
    async def async_added_to_hass(self) -> None:
        """Entity created."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{self._host.unique_id}_{self._channel}",
                self._async_handle_event,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{self._host.unique_id}_all",
                self._async_handle_event,
            )
        )

    async def _async_handle_event(self, event: str) -> None:
        """Handle incoming event for motion detection."""
        self.async_write_ha_state()


class ReolinkSmartAIBinarySensorEntity(
    ReolinkChannelCoordinatorEntity, BinarySensorEntity
):
    """Binary-sensor class for Reolink IP camera Smart AI sensors."""

    entity_description: ReolinkSmartAIBinarySensorEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        location: int,
        entity_description: ReolinkSmartAIBinarySensorEntityDescription,
    ) -> None:
        """Initialize Reolink binary sensor."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel, sub_channel)
        unique_index = self._host.api.baichuan.smart_ai_index(
            channel, entity_description.smart_type, location
        )
        self._attr_unique_id = f"{self._attr_unique_id}_{unique_index}"

        self._location = location
        self._attr_translation_placeholders = {
            "zone_name": self._host.api.baichuan.smart_ai_name(
                channel, entity_description.smart_type, location
            )
        }

    @property
    @override
    def is_on(self) -> bool:
        """State of the sensor."""
        return self.entity_description.value(
            self._host.api, self._channel, self._sub_channel, self._location
        )


class ReolinkIndexBinarySensorEntity(
    ReolinkChannelCoordinatorEntity, BinarySensorEntity
):
    """Binary-sensor class for Reolink IP camera with an extra index."""

    entity_description: ReolinkIndexBinarySensorEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        index: int,
        entity_description: ReolinkIndexBinarySensorEntityDescription,
    ) -> None:
        """Initialize Reolink binary sensor."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel)
        self._attr_unique_id = f"{self._attr_unique_id}_{index}"

        self._index = index
        self._attr_translation_placeholders = {"index": str(index)}

    @property
    @override
    def is_on(self) -> bool | None:
        """State of the sensor."""
        return self.entity_description.value(self._host.api, self._channel, self._index)
