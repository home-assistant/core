"""go2rtc platform for UniFi Protect."""

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback

if TYPE_CHECKING:
    from homeassistant.components.camera import Camera


@callback
def async_modify_stream_source(
    hass: HomeAssistant, camera: Camera, stream_source: str
) -> str:
    """Append #keyframe=resetup to UniFi Protect RTSP streams for go2rtc.

    UniFi Protect ignores RTCP PLI/FIR and can omit the initial video keyframe
    on multi-track (audio+video) RTSP sessions; go2rtc 1.10.0+ #keyframe=resetup
    forces a fresh IDR on PLI/FIR and when new consumers join an active stream.
    """
    if (
        stream_source.startswith(("rtsp://", "rtsps://"))
        and "#keyframe=" not in stream_source
    ):
        return f"{stream_source}#keyframe=resetup"
    return stream_source
