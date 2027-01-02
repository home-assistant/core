"""Type definitions for the Fish Audio integration."""

import asyncio
from dataclasses import dataclass, field

from fishaudio import AsyncFishAudio

from homeassistant.config_entries import ConfigEntry

from .const import MAX_CONCURRENT_REQUESTS


@dataclass
class FishAudioData:
    """Runtime data of a Fish Audio account."""

    client: AsyncFishAudio
    request_limit: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    )


type FishAudioConfigEntry = ConfigEntry[FishAudioData]
