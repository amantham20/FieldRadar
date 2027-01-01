"""Reading PhotonVision's video, and carrying on when it is interrupted."""

import io
import socketserver
import threading
import time
import urllib.error
import urllib.request

import cscore
import cv2
import numpy as np
import pytest

from field_radar import stream
from field_radar.stream import VideoStream, read_part

HEADERS = b"HTTP/1.0 200 OK\r\nContent-Type: multipart/x-mixed-replace;boundary=boundarydonotcross\r\n\r\n"
PATIENCE = 60  # seconds, because the computer may be busy


def part(jpeg, length=None):
    """One frame, laid out as cscore does it."""
    return b"\r\n--boundarydonotcross\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\nX-Timestamp: 1.5\r\n\r\n%s" % (
        len(jpeg) if length is None else length,
        jpeg,
    )


@pytest.fixture(autouse=True)
def working_clock(monkeypatch):
    # Tests that call ntcore._setNow leave its clock standing still.
    monkeypatch.setattr(stream, "now", time.monotonic)


@pytest.fixture
def serve():
    """Starts a video server that follows a script: what to send to each connection in turn.

    Each entry is a list of byte strings, or a generator to decide when they are sent. The
    connection closes when its entry runs out.
    """
    servers = []

    def start(*script):
        script = iter(script)

        class Connection(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.recv(4096)
                for data in next(script, []):
                    self.request.sendall(data)

        server = socketserver.TCPServer(("127.0.0.1", 0), Connection)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/stream.mjpg"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def watch(serve):
    """Starts watching a stream. The reading thread has to end when the test does."""
    started = []

    def start(url):
        started.append(VideoStream(url))
        started[-1].start()
        return started[-1]

    yield start
    for video in started:
        video.stop()
        video._thread.join(PATIENCE)
        assert not video._thread.is_alive()


def next_frame(video):
    deadline = time.monotonic() + PATIENCE
    while not (frame := video.take()):
        assert video._thread.is_alive(), "the reading thread died"
        if time.monotonic() > deadline:
            raise TimeoutError("no frame arrived")
        time.sleep(0.002)
    return frame


class PhotonVideo:
    """Serves frames with the library PhotonVision uses, set up the same way."""

    def __init__(self, port, width, height):
        self.shape = (height, width, 3)
        self.source = cscore.CvSource("front", cscore.VideoMode.PixelFormat.kMJPEG, width, height, 30)
        self.server = cscore.MjpegServer("serve_front", "127.0.0.1", port)
        self.server.setSource(self.source)
        self.server.setCompression(75)

    def show(self, brightness):
        self.source.putFrame(np.full(self.shape, brightness, np.uint8))


@pytest.fixture
def port():
    with socketserver.TCPServer(("127.0.0.1", 0), None) as unused:
        return unused.server_address[1]


def decode(jpeg):
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


# One frame at a time


def test_reads_what_photonvision_sends(port):
    camera = PhotonVideo(port, 64, 48)
    deadline = time.monotonic() + PATIENCE
    while True:
        try:
            connection = urllib.request.urlopen(f"http://127.0.0.1:{port}/stream.mjpg", timeout=PATIENCE)
            break
        except urllib.error.URLError:  # it starts listening in its own time
            assert time.monotonic() < deadline
            time.sleep(0.01)
    with connection:
        for brightness in (40, 120, 200):
            # Sent over and over, because one sent before the server knows its reader is lost.
            arrived = threading.Event()

            def keep_showing(brightness=brightness, arrived=arrived):
                while not arrived.wait(0.05):
                    camera.show(brightness)

            sender = threading.Thread(target=keep_showing, daemon=True)
            sender.start()
            try:
                images = (decode(read_part(connection)) for _ in range(20))  # some of the last one first
                image = next(i for i in images if i.mean() == pytest.approx(brightness, abs=2))
            finally:
                arrived.set()
                sender.join()
            assert image.shape == (48, 64, 3)


def test_frames_may_contain_anything():
    looks_like_a_header = b"\xff\xd8\r\n\r\nContent-Length: 3\r\n\r\n\xff\xd9"
    video = io.BytesIO(part(b"first") + part(looks_like_a_header) + part(b"last"))
    assert [read_part(video) for _ in range(3)] == [b"first", looks_like_a_header, b"last"]


def test_a_stream_cut_off_anywhere_gives_no_frame():
    whole = part(b"thirteen byte")
    assert read_part(io.BytesIO(whole)) == b"thirteen byte"
    for length in range(len(whole)):
        with pytest.raises((ConnectionError, ValueError)):  # VideoStream reconnects after either
            read_part(io.BytesIO(whole[:length]))


@pytest.mark.parametrize("length", [b"0", b"-5", b"8388609", b"1" + b"0" * 30, b"", b"unknown"])
def test_impossible_lengths_are_refused(length):
    data = b"--b\r\nContent-Length: " + length + b"\r\n\r\n" + b"x" * 100
    with pytest.raises((ConnectionError, ValueError)):
        read_part(io.BytesIO(data))


def test_a_frame_without_a_length_is_skipped():
    unmarked = b"\r\n--boundarydonotcross\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8unmarked\xff\xd9"
    with pytest.raises(ConnectionError):
        read_part(io.BytesIO(unmarked))
    assert read_part(io.BytesIO(unmarked + part(b"next"))) == b"next"


# The newest frame


def test_only_the_newest_frame_is_kept(serve, watch):
    came_back = threading.Event()

    def second_connection():
        came_back.set()
        yield b""

    video = watch(serve([HEADERS, part(b"1"), part(b"2"), part(b"3")], second_connection()))
    assert came_back.wait(PATIENCE)  # so it has read everything from the first connection
    assert video.take()[1] == b"3"
    assert video.take() is None


def test_no_frame_is_taken_twice(serve, watch):
    frames = [b"frame %d" % i for i in range(500)]
    video = watch(serve([HEADERS, *map(part, frames)]))
    taken = [next_frame(video)]
    while taken[-1][1] != frames[-1]:
        taken.append(next_frame(video))
    numbers = [frames.index(jpeg) for _, jpeg in taken]
    assert numbers == sorted(set(numbers))
    times = [moment for moment, _ in taken]
    assert times == sorted(times)


def test_alive_only_while_frames_keep_coming(serve, watch, monkeypatch):
    clock = 100.0
    monkeypatch.setattr(stream, "now", lambda: clock)
    assert not VideoStream("http://127.0.0.1/").alive()
    video = watch(serve([HEADERS, part(b"only")]))
    assert next_frame(video) == (100.0, b"only")
    clock += 1.5
    assert video.alive()
    clock += 1.0
    assert not video.alive()


# Interruptions


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param([], id="no answer"),
        pytest.param([b"HTTP/1.0 503 Service Unavailable\r\n\r\n"], id="camera not ready"),
        pytest.param([HEADERS, part(b"half a frame")[:-6]], id="cut off in a frame"),
        pytest.param([HEADERS, part(b"nonsense", length=0)], id="bad length"),
        pytest.param([b"HTTP/1."], id="cut off in the first line"),
        pytest.param([b"not a web server\r\n"], id="nonsense"),
    ],
)
def test_video_returns_after_a_failed_connection(serve, watch, reply):
    video = watch(serve(reply, [HEADERS, part(b"back")]))
    assert next_frame(video)[1] == b"back"


def test_video_returns_after_photonvision_restarts(watch, port):
    def wait_for_video(camera):
        deadline = time.monotonic() + PATIENCE
        while not (frame := video.take()) or decode(frame[1]).shape != camera.shape:
            assert time.monotonic() < deadline
            camera.show(100)  # a frame is only sent to those already connected
            time.sleep(0.01)

    camera = PhotonVideo(port, 64, 48)
    video = watch(f"http://127.0.0.1:{port}/stream.mjpg")
    wait_for_video(camera)
    del camera
    wait_for_video(PhotonVideo(port, 96, 80))
