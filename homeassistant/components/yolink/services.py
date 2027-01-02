"""YoLink services."""

from enum import StrEnum

import probatio
from yolink.devices import YoLinkSpeakerHub

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .const import DOMAIN


class YoLinkService(StrEnum):
    """Store keys for YoLink services."""

    PLAY_ON_SPEAKER_HUB = "play_on_speaker_hub"


class YoLinkServiceArgument(StrEnum):
    """Store keys for YoLink service arguments."""

    TARGET_DEVICE = "target_device"
    MESSAGE = "message"
    TONE = "tone"
    VOLUME = "volume"
    REPEAT = "repeat"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register services for YoLink integration."""

    async def handle_speaker_hub_play_call(service_call: ServiceCall) -> None:
        """Handle Speaker Hub audio play call."""
        service_data = service_call.data
        device, config_entry = dr.async_get_device_and_config_entry_for_domain(
            hass, service_data[YoLinkServiceArgument.TARGET_DEVICE], domain=DOMAIN
        )
        if device is not None:
            if (
                config_entry is None
                or config_entry.state is not ConfigEntryState.LOADED
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="invalid_config_entry",
                )
            entry_data = config_entry.runtime_data
            for identifier in device.identifiers:
                if (
                    device_coordinator := entry_data.device_coordinators.get(
                        identifier[1]
                    )
                ) is not None:
                    speaker = device_coordinator.device
                    if not isinstance(speaker, YoLinkSpeakerHub):
                        raise ServiceValidationError(
                            translation_domain=DOMAIN,
                            translation_key="invalid_speaker_hub",
                        )
                    await device_coordinator.async_execute(
                        speaker.play_audio(
                            service_data[YoLinkServiceArgument.MESSAGE],
                            repeat=service_data[YoLinkServiceArgument.REPEAT],
                            volume=service_data.get(YoLinkServiceArgument.VOLUME),
                            tone=service_data.get(YoLinkServiceArgument.TONE),
                        )
                    )

    hass.services.async_register(
        domain=DOMAIN,
        service=YoLinkService.PLAY_ON_SPEAKER_HUB,
        schema=probatio.Schema(
            {
                probatio.Required(YoLinkServiceArgument.TARGET_DEVICE): cv.string,
                probatio.Optional(YoLinkServiceArgument.TONE): cv.string,
                probatio.Required(YoLinkServiceArgument.MESSAGE): cv.string,
                probatio.Optional(YoLinkServiceArgument.VOLUME): probatio.All(
                    probatio.Coerce(int), probatio.Range(min=0, max=15)
                ),
                probatio.Optional(
                    YoLinkServiceArgument.REPEAT, default=0
                ): probatio.All(probatio.Coerce(int), probatio.Range(min=0, max=10)),
            },
        ),
        service_func=handle_speaker_hub_play_call,
    )
