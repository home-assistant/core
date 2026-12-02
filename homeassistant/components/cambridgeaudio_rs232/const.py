"""Constants for the Cambridge Audio RS-232 integration."""

import logging

from cambridgeaudio_rs232 import AzurReceiver

from homeassistant.config_entries import ConfigEntry

LOGGER = logging.getLogger(__package__)
DOMAIN = "cambridgeaudio_rs232"

type CambridgeAudioRS232ConfigEntry = ConfigEntry[AzurReceiver]
