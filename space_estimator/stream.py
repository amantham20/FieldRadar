"""Reads PhotonVision's MJPEG video, always keeping only the newest frame."""

from __future__ import annotations

import http.client
import logging
import threading
import urllib.request

from .photon import now

log = logging.getLogger(__name__)
_MAX_JPEG = 8 * 1024 * 1024


def read_part(stream) -> bytes:
    """Next JPEG from a multipart stream whose parts carry Content-Length."""
    length = 0
    while True:
        line = stream.readline(1024)
        if not line:
            raise ConnectionError("stream ended")
        line = line.strip()
        if not line and length:
            break
        name, _, value = line.partition(b":")
        if name.lower() == b"content-length":
            length = int(value)
            if not 0 < length <= _MAX_JPEG:
                raise ConnectionError(f"bad frame length {length}")
    jpeg = stream.read(length)
    if len(jpeg) < length:
        raise ConnectionError("stream ended mid-frame")
    return jpeg


class VideoStream:
    def __init__(self, url: str):
        self.url = url
        self.size: tuple[int, int] | None = None  # set by whoever decodes the frames
        self._latest: tuple[float, bytes] | None = None
        self._arrived = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="video", daemon=True)
        self._last = 0.0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def alive(self) -> bool:
        return now() - self._last < 2.0

    def take(self) -> tuple[float, bytes] | None:
        """The newest (arrival time, JPEG) not already taken."""
        with self._arrived:
            frame, self._latest = self._latest, None
            return frame

    def _run(self) -> None:
        complained = False
        while not self._stop.is_set():
            try:
                with urllib.request.urlopen(self.url, timeout=3) as stream:
                    log.info("video connected: %s", self.url)
                    complained = False
                    while not self._stop.is_set():
                        jpeg = read_part(stream)
                        with self._arrived:
                            self._last = now()
                            self._latest = (self._last, jpeg)
            except (OSError, ValueError, http.client.HTTPException) as err:
                if not complained:
                    log.warning("video unavailable (%s): %s", self.url, err)
                    complained = True
                self._stop.wait(1.0)
