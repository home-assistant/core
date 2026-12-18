"""Typed config entry for the mobile_app integration."""

from homeassistant.config_entries import ConfigEntry

from .native_audio import NativeAudioChannel

type MobileAppConfigEntry = ConfigEntry[NativeAudioChannel]
