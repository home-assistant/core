"""Expose Radio Browser as a media source."""

import mimetypes
from typing import override

from radios import FilterBy, Order, RadioBrowser, RadioBrowserError, Station

from homeassistant.components.media_player import (
    BrowseError,
    MediaClass,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.location import vincenty

from . import RadioBrowserConfigEntry
from .const import DOMAIN
from .continents import CONTINENT_BY_COUNTRY

CODEC_TO_MIMETYPE = {
    "MP3": "audio/mpeg",
    "AAC": "audio/aac",
    "AAC+": "audio/aac",
    "OGG": "application/ogg",
}

MAX_SEARCH_RESULTS = 100

CONTINENTS = {
    "africa": "Africa",
    "asia": "Asia",
    "europe": "Europe",
    "north_america": "North America",
    "oceania": "Oceania",
    "south_america": "South America",
    "other": "Other",
}


async def async_get_media_source(hass: HomeAssistant) -> RadioMediaSource:
    """Set up Radio Browser media source."""
    # Radio browser supports only a single config entry
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    return RadioMediaSource(hass, entry)


class RadioMediaSource(MediaSource):
    """Provide Radio stations as media sources."""

    name = "Radio Browser"

    def __init__(self, hass: HomeAssistant, entry: RadioBrowserConfigEntry) -> None:
        """Initialize RadioMediaSource."""
        super().__init__(DOMAIN)
        self.hass = hass
        self.entry = entry

    @property
    def radios(self) -> RadioBrowser:
        """Return the radio browser."""
        return self.entry.runtime_data

    @override
    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Resolve selected Radio station to a streaming URL."""

        if self.entry.state is not ConfigEntryState.LOADED:
            raise Unresolvable(
                translation_domain=DOMAIN,
                translation_key="config_entry_not_ready",
            )
        radios = self.radios
        try:
            station = await radios.station(uuid=item.identifier)
        except RadioBrowserError as e:
            raise Unresolvable(
                translation_domain=DOMAIN,
                translation_key="radio_browser_error",
            ) from e
        if not station:
            raise Unresolvable(
                translation_domain=DOMAIN,
                translation_key="station_not_found",
            )

        if not (mime_type := self._async_get_station_mime_type(station)):
            raise Unresolvable(
                translation_domain=DOMAIN,
                translation_key="unknown_stream_type",
            )

        # Register "click" with Radio Browser
        await radios.station_click(uuid=station.uuid)

        return PlayMedia(station.url_resolved, mime_type)

    @override
    async def async_browse_media(
        self,
        item: MediaSourceItem,
    ) -> BrowseMediaSource:
        """Return media."""

        if self.entry.state is not ConfigEntryState.LOADED:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="config_entry_not_ready",
            )
        radios = self.radios

        try:
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=None,
                media_class=MediaClass.CHANNEL,
                media_content_type=MediaType.MUSIC,
                title=self.entry.title,
                can_play=False,
                can_expand=True,
                can_search=True,
                children_media_class=MediaClass.DIRECTORY,
                children=[
                    *await self._async_build_popular(radios, item),
                    *await self._async_build_by_tag(radios, item),
                    *await self._async_build_by_language(radios, item),
                    *await self._async_build_local(radios, item),
                    *await self._async_build_by_country(radios, item),
                ],
            )
        except RadioBrowserError as e:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="radio_browser_error",
            ) from e

    @override
    async def async_search_media(
        self, item: MediaSourceItem, query: SearchMediaQuery
    ) -> SearchMedia:
        """Search media."""

        if self.entry.state is not ConfigEntryState.LOADED:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="config_entry_not_ready",
            )
        radios = self.radios

        try:
            return SearchMedia(
                result=self._async_build_stations(
                    radios,
                    # Order by popularity so the limit keeps the best matches
                    await radios.search(
                        name=query.search_query,
                        hide_broken=True,
                        limit=MAX_SEARCH_RESULTS,
                        order=Order.CLICK_COUNT,
                        reverse=True,
                    ),
                )
            )
        except RadioBrowserError as e:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="radio_browser_error",
            ) from e

    @callback
    @staticmethod
    def _async_get_station_mime_type(station: Station) -> str | None:
        """Determine mime type of a radio station."""
        mime_type = CODEC_TO_MIMETYPE.get(station.codec)
        if not mime_type:
            mime_type, _ = mimetypes.guess_type(station.url)
        return mime_type

    @callback
    def _async_build_stations(
        self, radios: RadioBrowser, stations: list[Station]
    ) -> list[BrowseMediaSource]:
        """Build list of media sources from radio stations."""
        items: list[BrowseMediaSource] = []

        for station in stations:
            if station.codec == "UNKNOWN" or not (
                mime_type := self._async_get_station_mime_type(station)
            ):
                continue

            items.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=station.uuid,
                    media_class=MediaClass.MUSIC,
                    media_content_type=mime_type,
                    title=station.name,
                    can_play=True,
                    can_expand=False,
                    thumbnail=station.favicon,
                )
            )

        return items

    async def _async_build_by_country(
        self, radios: RadioBrowser, item: MediaSourceItem
    ) -> list[BrowseMediaSource]:
        """Handle browsing radio stations by country."""
        category, _, country_code = (item.identifier or "").partition("/")
        if category == "country" and country_code:
            stations = await radios.stations(
                filter_by=FilterBy.COUNTRY_CODE_EXACT,
                filter_term=country_code,
                hide_broken=True,
                order=Order.NAME,
                reverse=False,
            )
            return self._async_build_stations(radios, stations)

        if category == "country":
            countries = await radios.countries(order=Order.NAME)
            continents = {
                CONTINENT_BY_COUNTRY.get(country.code, "other") for country in countries
            }
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"continent/{continent}",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title=title,
                    can_play=False,
                    can_expand=True,
                )
                for continent, title in CONTINENTS.items()
                if continent in continents
            ]

        if category == "continent":
            if country_code not in CONTINENTS:
                return []

            countries = await radios.countries(order=Order.NAME)
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"country/{country.code}",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title=country.name,
                    can_play=False,
                    can_expand=True,
                    thumbnail=country.favicon,
                )
                for country in countries
                if CONTINENT_BY_COUNTRY.get(country.code, "other") == country_code
            ]

        if not item.identifier:
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier="country",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title="By Country",
                    can_play=False,
                    can_expand=True,
                )
            ]

        return []

    async def _async_build_by_language(
        self, radios: RadioBrowser, item: MediaSourceItem
    ) -> list[BrowseMediaSource]:
        """Handle browsing radio stations by language."""
        category, _, language = (item.identifier or "").partition("/")
        if category == "language" and language:
            stations = await radios.stations(
                filter_by=FilterBy.LANGUAGE_EXACT,
                filter_term=language,
                hide_broken=True,
                order=Order.NAME,
                reverse=False,
            )
            return self._async_build_stations(radios, stations)

        if category == "language":
            languages = await radios.languages(order=Order.NAME, hide_broken=True)
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"language/{language.name.lower()}",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title=language.name,
                    can_play=False,
                    can_expand=True,
                    thumbnail=language.favicon,
                )
                for language in languages
            ]

        if not item.identifier:
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier="language",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title="By Language",
                    can_play=False,
                    can_expand=True,
                )
            ]

        return []

    async def _async_build_popular(
        self, radios: RadioBrowser, item: MediaSourceItem
    ) -> list[BrowseMediaSource]:
        """Handle browsing popular radio stations."""
        if item.identifier == "popular":
            stations = await radios.stations(
                hide_broken=True,
                limit=250,
                order=Order.CLICK_COUNT,
                reverse=True,
            )
            return self._async_build_stations(radios, stations)

        if not item.identifier:
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier="popular",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title="Popular",
                    can_play=False,
                    can_expand=True,
                )
            ]

        return []

    async def _async_build_by_tag(
        self, radios: RadioBrowser, item: MediaSourceItem
    ) -> list[BrowseMediaSource]:
        """Handle browsing radio stations by tags."""
        category, _, tag = (item.identifier or "").partition("/")
        if category == "tag" and tag:
            stations = await radios.stations(
                filter_by=FilterBy.TAG_EXACT,
                filter_term=tag,
                hide_broken=True,
                order=Order.NAME,
                reverse=False,
            )
            return self._async_build_stations(radios, stations)

        if category == "tag":
            tags = await radios.tags(
                hide_broken=True,
                limit=100,
                order=Order.STATION_COUNT,
                reverse=True,
            )

            # Now we have the top tags, reorder them by name
            tags.sort(key=lambda tag: tag.name)

            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"tag/{tag.name}",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title=tag.name.title(),
                    can_play=False,
                    can_expand=True,
                )
                for tag in tags
            ]

        if not item.identifier:
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier="tag",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title="By Category",
                    can_play=False,
                    can_expand=True,
                )
            ]

        return []

    def _filter_local_stations(
        self, stations: list[Station], latitude: float, longitude: float
    ) -> list[Station]:
        return [
            station
            for station in stations
            if station.latitude is not None
            and station.longitude is not None
            and (
                (
                    dist := vincenty(
                        (latitude, longitude),
                        (station.latitude, station.longitude),
                        False,
                    )
                )
                is not None
            )
            and dist < 100
        ]

    async def _async_build_local(
        self, radios: RadioBrowser, item: MediaSourceItem
    ) -> list[BrowseMediaSource]:
        """Handle browsing local radio stations."""

        if item.identifier == "local":
            country = self.hass.config.country
            stations = await radios.stations(
                filter_by=FilterBy.COUNTRY_CODE_EXACT,
                filter_term=country,
                hide_broken=True,
                order=Order.NAME,
                reverse=False,
            )

            local_stations = await self.hass.async_add_executor_job(
                self._filter_local_stations,
                stations,
                self.hass.config.latitude,
                self.hass.config.longitude,
            )

            return self._async_build_stations(radios, local_stations)

        if not item.identifier:
            return [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier="local",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    title="Local stations",
                    can_play=False,
                    can_expand=True,
                )
            ]

        return []
