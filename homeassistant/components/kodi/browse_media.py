"""Support for media browsing."""

import asyncio
import contextlib
import logging

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.helpers.network import is_internal_request

PLAYABLE_MEDIA_TYPES = [
    MediaType.ALBUM,
    MediaType.ARTIST,
    MediaType.TRACK,
]

CONTAINER_TYPES_SPECIFIC_MEDIA_CLASS = {
    MediaType.ALBUM: MediaClass.ALBUM,
    MediaType.ARTIST: MediaClass.ARTIST,
    MediaType.PLAYLIST: MediaClass.PLAYLIST,
    MediaType.SEASON: MediaClass.SEASON,
    MediaType.TVSHOW: MediaClass.TV_SHOW,
}

CHILD_TYPE_MEDIA_CLASS = {
    MediaType.SEASON: MediaClass.SEASON,
    MediaType.ALBUM: MediaClass.ALBUM,
    MediaType.ARTIST: MediaClass.ARTIST,
    MediaType.MOVIE: MediaClass.MOVIE,
    MediaType.PLAYLIST: MediaClass.PLAYLIST,
    MediaType.TRACK: MediaClass.TRACK,
    MediaType.TVSHOW: MediaClass.TV_SHOW,
    MediaType.CHANNEL: MediaClass.CHANNEL,
    MediaType.EPISODE: MediaClass.EPISODE,
}

_LOGGER = logging.getLogger(__name__)


class UnknownMediaType(BrowseError):
    """Unknown media type."""


async def build_item_response(media_library, payload, get_thumbnail_url=None):
    """Create response payload for the provided media query."""
    search_id = payload["search_id"]
    search_type = payload["search_type"]

    thumbnail, title, media = await get_media_info(
        media_library, search_id, search_type
    )
    if media is None:
        return None

    if thumbnail is not None and get_thumbnail_url is not None:
        thumbnail = await get_thumbnail_url(search_type, search_id)

    children = await asyncio.gather(
        *(item_payload(item, get_thumbnail_url) for item in media)
    )

    if search_type in (MediaType.TVSHOW, MediaType.MOVIE) and search_id == "":
        children.sort(key=lambda x: x.title.replace("The ", "", 1), reverse=False)

    response = BrowseMedia(
        media_class=CONTAINER_TYPES_SPECIFIC_MEDIA_CLASS.get(
            search_type, MediaClass.DIRECTORY
        ),
        media_content_id=search_id,
        media_content_type=search_type,
        title=title,
        can_play=bool(search_type in PLAYABLE_MEDIA_TYPES and search_id),
        can_expand=True,
        children=children,
        thumbnail=thumbnail,
    )

    if search_type == "library_music":
        response.children_media_class = MediaClass.MUSIC
    else:
        response.calculate_children_class()

    return response


async def item_payload(item, get_thumbnail_url=None):
    """Create response payload for a single media item.

    Used by async_browse_media.
    """
    title = item["label"]

    media_class = None

    if "songid" in item:
        media_content_type = MediaType.TRACK
        media_content_id = f"{item['songid']}"
        can_play = True
        can_expand = False
    elif "albumid" in item:
        media_content_type = MediaType.ALBUM
        media_content_id = f"{item['albumid']}"
        can_play = True
        can_expand = True
    elif "artistid" in item:
        media_content_type = MediaType.ARTIST
        media_content_id = f"{item['artistid']}"
        can_play = True
        can_expand = True
    elif "movieid" in item:
        media_content_type = MediaType.MOVIE
        media_content_id = f"{item['movieid']}"
        can_play = True
        can_expand = False
    elif "episodeid" in item:
        media_content_type = MediaType.EPISODE
        media_content_id = f"{item['episodeid']}"
        can_play = True
        can_expand = False
    elif "seasonid" in item:
        media_content_type = MediaType.SEASON
        media_content_id = f"{item['tvshowid']}/{item['season']}"
        can_play = False
        can_expand = True
    elif "tvshowid" in item:
        media_content_type = MediaType.TVSHOW
        media_content_id = f"{item['tvshowid']}"
        can_play = False
        can_expand = True
    elif "channelid" in item:
        media_content_type = MediaType.CHANNEL
        media_content_id = f"{item['channelid']}"
        if broadcasting := item.get("broadcastnow"):
            show = broadcasting.get("title")
            title = f"{title} - {show}"
        can_play = True
        can_expand = False
    else:
        # this case is for the top folder of each type
        # possible content types: album, artist, movie, library_music, tvshow, channel
        media_class = MediaClass.DIRECTORY
        media_content_type = item["type"]
        media_content_id = ""
        can_play = False
        can_expand = True

    if media_class is None:
        try:
            media_class = CHILD_TYPE_MEDIA_CLASS[media_content_type]
        except KeyError as err:
            _LOGGER.debug("Unknown media type received: %s", media_content_type)
            raise UnknownMediaType from err

    if "art" in item:
        thumbnail = item["art"].get("poster", item.get("thumbnail"))
    else:
        thumbnail = item.get("thumbnail")
    if thumbnail is not None and get_thumbnail_url is not None:
        thumbnail = await get_thumbnail_url(
            media_content_type, media_content_id, thumbnail_url=thumbnail
        )

    return BrowseMedia(
        title=title,
        media_class=media_class,
        media_content_type=media_content_type,
        media_content_id=media_content_id,
        can_play=can_play,
        can_expand=can_expand,
        thumbnail=thumbnail,
    )


def media_source_content_filter(item: BrowseMedia) -> bool:
    """Content filter for media sources."""
    # Filter out cameras using PNG over MJPEG. They don't work in Kodi.
    return not (
        item.media_content_id.startswith("media-source://camera/")
        and item.media_content_type == "image/png"
    )


async def library_payload(hass):
    """Create response payload to describe contents of a specific library.

    Used by async_browse_media.
    """
    library_info = BrowseMedia(
        media_class=MediaClass.DIRECTORY,
        media_content_id="library",
        media_content_type="library",
        title="Media Library",
        can_play=False,
        can_expand=True,
        children=[],
    )

    library = {
        "library_music": "Music",
        MediaType.MOVIE: "Movies",
        MediaType.TVSHOW: "TV shows",
        MediaType.CHANNEL: "Channels",
    }

    library_info.children = await asyncio.gather(
        *(
            item_payload(
                {
                    "label": item["label"],
                    "type": item["type"],
                    "uri": item["type"],
                },
            )
            for item in [
                {"label": name, "type": type_} for type_, name in library.items()
            ]
        )
    )

    for child in library_info.children:
        child.thumbnail = "/api/brands/integration/kodi/logo.png"

    with contextlib.suppress(BrowseError):
        item = await media_source.async_browse_media(
            hass, None, content_filter=media_source_content_filter
        )
        # If domain is None, it's overview of available sources
        if item.domain is None:
            library_info.children.extend(item.children)
        else:
            library_info.children.append(item)

    return library_info


async def get_media_info(media_library, search_id, search_type):
    """Fetch media/album."""
    thumbnail = None
    title = None
    media = None

    properties = ["thumbnail", "art"]
    if search_type == MediaType.ALBUM:
        if search_id:
            album = await media_library.get_album_details(
                album_id=int(search_id), properties=properties
            )
            thumbnail = media_library.thumbnail_url(
                album["albumdetails"]["art"].get(
                    "poster", album["albumdetails"].get("thumbnail")
                )
            )
            title = album["albumdetails"]["label"]
            media = await media_library.get_songs(
                album_id=int(search_id),
                properties=[
                    "albumid",
                    "artist",
                    "duration",
                    "album",
                    "thumbnail",
                    "track",
                    "art",
                ],
            )
            media = media.get("songs")
        else:
            media = await media_library.get_albums(properties=properties)
            media = media.get("albums")
            title = "Albums"

    elif search_type == MediaType.ARTIST:
        if search_id:
            media = await media_library.get_albums(
                artist_id=int(search_id), properties=properties
            )
            media = media.get("albums")
            artist = await media_library.get_artist_details(
                artist_id=int(search_id), properties=properties
            )
            thumbnail = media_library.thumbnail_url(
                artist["artistdetails"]["art"].get(
                    "poster", artist["artistdetails"].get("thumbnail")
                )
            )
            title = artist["artistdetails"]["label"]
        else:
            media = await media_library.get_artists(properties)
            media = media.get("artists")
            title = "Artists"

    elif search_type == "library_music":
        library = {MediaType.ALBUM: "Albums", MediaType.ARTIST: "Artists"}
        media = [{"label": name, "type": type_} for type_, name in library.items()]
        title = "Music Library"

    elif search_type == MediaType.MOVIE:
        if search_id:
            movie = await media_library.get_movie_details(
                movie_id=int(search_id), properties=properties
            )
            thumbnail = media_library.thumbnail_url(
                movie["moviedetails"]["art"].get(
                    "poster", movie["moviedetails"].get("thumbnail")
                )
            )
        else:
            media = await media_library.get_movies(properties)
            media = media.get("movies")
            title = "Movies"

    elif search_type == MediaType.TVSHOW:
        if search_id:
            media = await media_library.get_seasons(
                tv_show_id=int(search_id),
                properties=["thumbnail", "season", "tvshowid", "art"],
            )
            media = media.get("seasons")
            tvshow = await media_library.get_tv_show_details(
                tv_show_id=int(search_id), properties=properties
            )
            thumbnail = media_library.thumbnail_url(
                tvshow["tvshowdetails"]["art"].get(
                    "poster", tvshow["tvshowdetails"].get("thumbnail")
                )
            )
            title = tvshow["tvshowdetails"]["label"]
        else:
            media = await media_library.get_tv_shows(properties)
            media = media.get("tvshows")
            title = "TV Shows"

    elif search_type == MediaType.SEASON:
        tv_show_id, season_id = search_id.split("/", 1)
        media = await media_library.get_episodes(
            tv_show_id=int(tv_show_id),
            season_id=int(season_id),
            properties=["thumbnail", "tvshowid", "seasonid", "art"],
        )
        media = media.get("episodes")
        if media:
            season = await media_library.get_season_details(
                season_id=int(media[0]["seasonid"]), properties=properties
            )
            thumbnail = media_library.thumbnail_url(
                season["seasondetails"]["art"].get(
                    "poster", season["seasondetails"].get("thumbnail")
                )
            )
            title = season["seasondetails"]["label"]

    elif search_type == MediaType.EPISODE:
        if search_id:
            episode = await media_library.call_method(
                "VideoLibrary.GetEpisodeDetails",
                episodeid=int(search_id),
                properties=properties,
            )
            thumbnail = media_library.thumbnail_url(
                episode["episodedetails"]["art"].get(
                    "poster", episode["episodedetails"].get("thumbnail")
                )
            )
            title = episode["episodedetails"]["label"]

    elif search_type == MediaType.TRACK:
        if search_id:
            song = await media_library.call_method(
                "AudioLibrary.GetSongDetails",
                songid=int(search_id),
                properties=properties,
            )
            thumbnail = media_library.thumbnail_url(
                song["songdetails"]["art"].get(
                    "poster", song["songdetails"].get("thumbnail")
                )
            )
            title = song["songdetails"]["label"]

    elif search_type == MediaType.CHANNEL:
        # A channel is asked for by id when its thumbnail is fetched through the
        # media player proxy, the route an external client takes. There is no
        # call for a single channel, so it is picked out of the list; the EPG
        # that the listing needs is then not worth fetching.
        channel_properties = ["thumbnail"]
        if not search_id:
            channel_properties += ["channeltype", "channel", "broadcastnow"]

        channels = await media_library.get_channels(
            channel_group_id="alltv", properties=channel_properties
        )
        media = channels.get("channels")

        title = "Channels"

        if search_id:
            channel = next(
                (item for item in media or [] if str(item["channelid"]) == search_id),
                None,
            )
            if channel:
                thumbnail = media_library.thumbnail_url(channel.get("thumbnail"))

    return thumbnail, title, media


async def search_items(
    hass, media_library, query: SearchMediaQuery, get_browse_image_url
) -> SearchMedia:
    """Search the items for the query."""
    media_filter_classes = query.media_filter_classes or []

    media_filter_classes_supported_for_search = [
        MediaClass.MOVIE,
        MediaClass.TV_SHOW,
    ]
    is_internal = is_internal_request(hass)

    media_filter_classes = [
        t
        for t in media_filter_classes
        if t in media_filter_classes_supported_for_search
    ]
    if not media_filter_classes:
        media_filter_classes = media_filter_classes_supported_for_search

    if query.media_content_id and media_source.is_media_source_id(
        query.media_content_id
    ):
        result = await media_source.async_browse_media(
            hass, query.media_content_id, content_filter=media_source_content_filter
        )
        return SearchMedia(result=[result])

    async def _get_thumbnail_url(
        media_content_type,
        media_content_id,
        media_image_id=None,
        thumbnail_url=None,
    ):
        if is_internal:
            return media_library.thumbnail_url(thumbnail_url)

        return get_browse_image_url(
            media_content_type,
            media_content_id,
            media_image_id,
        )

    search_results: list[BrowseMedia] = []

    if MediaClass.MOVIE in media_filter_classes:
        results = (await media_library.get_movies()).get("movies", [])

        bm = await asyncio.gather(
            *(item_payload(item, _get_thumbnail_url) for item in results)
        )
        sm = SearchMedia.filter_from_BrowseMedia_array(bm, query).result
        search_results += sm

    if MediaClass.TV_SHOW in media_filter_classes:
        results = (await media_library.get_tv_shows()).get("tvshows", [])

        bm = await asyncio.gather(*(item_payload(item) for item in results))

        filtered_shows = SearchMedia.filter_from_BrowseMedia_array(bm, query).result
        sm = []

        # Kodi cannot play a TV show. It can play episodes of the show.
        # Search for the unwatched episodes of the show.
        for show in filtered_shows:
            tvshowid = int(show.media_content_id)
            episodes = (
                await media_library.get_episodes(
                    tvshowid,
                    None,
                    properties=["playcount", "firstaired", "season", "episode"],
                )
            )["episodes"]
            episodes = [ep for ep in episodes if not ep["playcount"]]

            # The specials are marked as season 0.
            # So, season+episode is not the right way for sorting the unwatched episodes.
            # firstaired is the right order for episodes.
            # Addign season+episode as fallback in case firstaired is unavailable
            episodes.sort(
                key=lambda ep: (ep["firstaired"], ep["season"], ep["episode"])
            )

            if episodes:
                sm += await asyncio.gather(*(item_payload(item) for item in episodes))

        search_results += sm

    if search_results:
        return SearchMedia(result=search_results)

    _LOGGER.error("No search results found for %s", query.search_query)
    return SearchMedia(result=[])
