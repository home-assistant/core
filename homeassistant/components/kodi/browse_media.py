"""Support for media browsing."""

import asyncio
import contextlib
from typing import Any

from jsonrpc_base.jsonrpc import ProtocolError
from pykodi import Kodi

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaType,
)

PLAYABLE_MEDIA_TYPES = [
    MediaType.ALBUM,
    MediaType.ARTIST,
    MediaType.SEASON,
    MediaType.TVSHOW,
]

CONTAINER_TYPES_SPECIFIC_MEDIA_CLASS = {
    MediaType.ALBUM: MediaClass.ALBUM,
    MediaType.ARTIST: MediaClass.ARTIST,
    MediaType.SEASON: MediaClass.SEASON,
    MediaType.TVSHOW: MediaClass.TV_SHOW,
}

CHILD_TYPE_MEDIA_CLASS = {
    MediaType.SEASON: MediaClass.SEASON,
    MediaType.ALBUM: MediaClass.ALBUM,
    MediaType.ARTIST: MediaClass.ARTIST,
    MediaType.MOVIE: MediaClass.MOVIE,
    MediaType.TRACK: MediaClass.TRACK,
    MediaType.TVSHOW: MediaClass.TV_SHOW,
    MediaType.CHANNEL: MediaClass.CHANNEL,
    MediaType.EPISODE: MediaClass.EPISODE,
}

# A season has its own ID format, and the radio folder is a channel type with a name
LIBRARY_ID_MEDIA_TYPES = [
    MediaType.ALBUM,
    MediaType.ARTIST,
    MediaType.EPISODE,
    MediaType.MOVIE,
    MediaType.TRACK,
    MediaType.TVSHOW,
]

# The ID of the folder with the radio channels
RADIO_CHANNELS = "radio"

# Invalid params up to Kodi 21, not found since Kodi 22
KODI_UNKNOWN_ID_ERRORS = (-32602, -32098)


def _is_unknown_id_error(err: ProtocolError) -> bool:
    """Return whether Kodi does not know the requested ID."""
    return bool(err.args) and err.args[0] in KODI_UNKNOWN_ID_ERRORS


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
        children.sort(key=lambda x: x.title.casefold().removeprefix("the "))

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
    # calculate_children_class fails on an empty list
    elif children:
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
        can_play = True
        can_expand = True
    elif "tvshowid" in item:
        media_content_type = MediaType.TVSHOW
        media_content_id = f"{item['tvshowid']}"
        can_play = True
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
        media_content_id = item.get("folder_id", "")
        can_play = False
        can_expand = True

    if media_class is None:
        media_class = CHILD_TYPE_MEDIA_CLASS[media_content_type]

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
        ("library_music", ""): "Music",
        (MediaType.MOVIE, ""): "Movies",
        (MediaType.TVSHOW, ""): "TV shows",
        (MediaType.CHANNEL, ""): "Channels",
        (MediaType.CHANNEL, RADIO_CHANNELS): "Radio",
    }

    library_info.children = await asyncio.gather(
        *(
            item_payload(
                {
                    "label": name,
                    "type": type_,
                    "uri": type_,
                    "folder_id": folder_id,
                },
            )
            for (type_, folder_id), name in library.items()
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


async def resolve_season(media_library: Kodi, media_id: str) -> tuple[int, int] | None:
    """Return the TV show ID and the season number of a season, None if invalid."""
    if "/" in media_id:
        ids: list[Any] = media_id.split("/", 1)
    elif media_id.isdecimal():
        try:
            details = await media_library.get_season_details(
                season_id=int(media_id), properties=["tvshowid", "season"]
            )
        except ProtocolError as err:
            if not _is_unknown_id_error(err):
                raise
            return None
        season_details = details.get("seasondetails") or {}
        ids = [season_details.get("tvshowid"), season_details.get("season")]
    else:
        return None

    if not all(str(item).isdecimal() for item in ids):
        return None
    return int(ids[0]), int(ids[1])


async def _get_season_info(media_library, search_id, properties):
    """Fetch episodes and metadata for a TV show season."""
    if (resolved := await resolve_season(media_library, search_id)) is None:
        return None, None, None
    tv_show_id, season_id = resolved

    try:
        episodes = await media_library.get_episodes(
            tv_show_id=tv_show_id,
            season_id=season_id,
            properties=["thumbnail", "art"],
        )
    except ProtocolError as err:
        if not _is_unknown_id_error(err):
            raise
        return None, None, None

    thumbnail = None
    title = None
    media = episodes.get("episodes")
    if media is not None:
        # The episodes of a season can include specials Kodi sorts into it
        seasons = await media_library.get_seasons(
            tv_show_id=tv_show_id, properties=["season", *properties]
        )
        season = next(
            (
                item
                for item in seasons.get("seasons") or []
                if item["season"] == season_id
            ),
            None,
        )
        if season is None:
            title = f"Season {season_id}"
        else:
            thumbnail = media_library.thumbnail_url(
                season["art"].get("poster", season.get("thumbnail"))
            )
            title = season["label"]

    return thumbnail, title, media


async def get_media_info(media_library, search_id, search_type):
    """Fetch media/album."""
    thumbnail = None
    title = None
    media = None

    if (
        search_id
        and search_type in LIBRARY_ID_MEDIA_TYPES
        and not search_id.isdecimal()
    ):
        return None, None, None

    properties = ["thumbnail", "art"]
    # Kodi leaves out the list when no album, artist or song matches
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
            media = media.get("songs", [])
        else:
            media = await media_library.get_albums(properties=properties)
            media = media.get("albums", [])
            title = "Albums"

    elif search_type == MediaType.ARTIST:
        if search_id:
            media = await media_library.get_albums(
                artist_id=int(search_id), properties=properties
            )
            media = media.get("albums", [])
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
            media = media.get("artists", [])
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
        thumbnail, title, media = await _get_season_info(
            media_library, search_id, properties
        )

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
        if search_id in ("", RADIO_CHANNELS):
            radio = search_id == RADIO_CHANNELS
            channels = await media_library.get_channels(
                channel_group_id="allradio" if radio else "alltv",
                properties=["thumbnail", "channeltype", "channel", "broadcastnow"],
            )
            media = channels.get("channels")
            title = "Radio" if radio else "Channels"
        elif search_id.isdecimal():
            # The media player proxy asks for the image of a single channel
            channel = await media_library.get_channel_details(
                channel_id=int(search_id), properties=["thumbnail"]
            )
            thumbnail = media_library.thumbnail_url(
                channel["channeldetails"].get("thumbnail")
            )

    return thumbnail, title, media
