"""Write the player's generated audio and subtitle test fixtures.

Audio is synthetic tone encoded with FFmpeg and laid out as Blu-ray M2TS: 192-byte packets, one
audio frame per PES with stream ID 0xFD and a stream ID extension, as libbluray delivers a disc's
audio PIDs. Subtitles are drawn shapes written as a PGS .sup stream. Run
``uv run python scripts/create_player_test_fixtures.py`` to rewrite them; it needs FFmpeg.
"""

import argparse
import struct
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPOSITORY_ROOT / "macos/BDToAVPPlayerTests/Fixtures"

TS_PACKET_SIZE = 188
TS_PAYLOAD_SIZE = 184
ATS_TICKS_PER_PTS_TICK = 300
SAMPLE_RATE = 48_000
PTS_TICKS_PER_SECOND = 90_000

DTS_CORE = 0x71
HD_SUBSTREAM = 0x72
AC3_CORE = 0x76

DTS_SYNC = b"\x7f\xfe\x80\x01"
DTS_EXTENSION_SUBSTREAM_SYNC = b"\x64\x58\x20\x25"
AC3_SYNC = b"\x0b\x77"
AC3_BITRATES_KBPS = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)

DTS_SAMPLES_PER_FRAME = 512
AC3_SAMPLES_PER_FRAME = 1536
TRUEHD_SAMPLES_PER_UNIT = 40

STEREO_TONES = "sin(2*PI*440*t)|sin(2*PI*660*t)"
SURROUND_TONES = "|".join(f"0.5*sin(2*PI*{hz}*t)" for hz in (440, 554, 659, 110, 330, 392))


@dataclass(frozen=True)
class AudioFrame:
    pts: int
    stream_id_extension: int
    payload: bytes


def encode(tones: str, layout: str, codec: list[str], container: str, seconds: float) -> bytes:
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / f"audio.{container}"
        source = f"aevalsrc={tones}:s={SAMPLE_RATE}:c={layout}:d={seconds}"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, *codec, "-f", container, str(output)],
            check=True,
        )
        return output.read_bytes()


def split_frames(stream: bytes, frame_size: Callable[[bytes], int]) -> list[bytes]:
    frames = []
    offset = 0
    while offset < len(stream):
        size = frame_size(stream[offset:])
        end = offset + size
        frames.append(stream[offset:end])
        offset += size
    return frames


def dts_frame_size(frame: bytes) -> int:
    if not frame.startswith(DTS_SYNC):
        raise ValueError("expected a DTS core frame")
    return (int.from_bytes(frame[5:8]) >> 4 & 0x3FFF) + 1


def ac3_frame_size(frame: bytes) -> int:
    if not frame.startswith(AC3_SYNC) or frame[4] >> 6 != 0:
        raise ValueError("expected a 48 kHz AC-3 frame")
    return AC3_BITRATES_KBPS[(frame[4] & 0x3F) >> 1] * 4


def truehd_unit_size(unit: bytes) -> int:
    return ((unit[0] & 0x0F) << 8 | unit[1]) * 2


def ticks(samples: int) -> int:
    return samples * PTS_TICKS_PER_SECOND // SAMPLE_RATE


def timed(frames: Iterable[bytes], start_pts: int, samples_per_frame: int, extension: int) -> list[AudioFrame]:
    return [
        AudioFrame(start_pts + ticks(index * samples_per_frame), extension, frame) for index, frame in enumerate(frames)
    ]


def placeholder_hd_substream() -> bytes:
    return DTS_EXTENSION_SUBSTREAM_SYNC + bytes(84)


def pts_field(pts: int) -> bytes:
    return bytes(
        [
            0x21 | (pts >> 29 & 0x0E),
            pts >> 22 & 0xFF,
            0x01 | (pts >> 14 & 0xFE),
            pts >> 7 & 0xFF,
            0x01 | (pts << 1 & 0xFE),
        ]
    )


def pes(frame: AudioFrame) -> bytes:
    header = pts_field(frame.pts) + bytes([0x0F, 0x81, frame.stream_id_extension])
    body = bytes([0x84, 0x81, len(header)]) + header + frame.payload
    return b"\x00\x00\x01\xfd" + len(body).to_bytes(2) + body


def ts_packets(pid: int, data: bytes, continuity: Iterator[int]) -> Iterator[bytes]:
    for offset in range(0, len(data), TS_PAYLOAD_SIZE):
        end = offset + TS_PAYLOAD_SIZE
        chunk = data[offset:end]
        start = 0x40 if offset == 0 else 0
        header = bytes([0x47, start | 0x20 | pid >> 8, pid & 0xFF])
        if len(chunk) == TS_PAYLOAD_SIZE:
            yield header + bytes([0x10 | next(continuity)]) + chunk
            continue
        stuffing = TS_PAYLOAD_SIZE - len(chunk) - 1
        adaptation = bytes([stuffing]) + (bytes([0x00]) + b"\xff" * (stuffing - 1) if stuffing else b"")
        yield header + bytes([0x30 | next(continuity)]) + adaptation + chunk


def continuity_counter() -> Iterator[int]:
    count = 0
    while True:
        yield count
        count = (count + 1) & 0x0F


def m2ts(tracks: dict[int, list[AudioFrame]]) -> bytes:
    counters = {pid: continuity_counter() for pid in tracks}
    ordered = sorted(
        ((frame.pts, pid, index, frame) for pid, frames in tracks.items() for index, frame in enumerate(frames)),
        key=lambda item: item[:3],
    )
    output = bytearray()
    for packet_index, (pts, pid, _, frame) in enumerate(ordered):
        for packet in ts_packets(pid, pes(frame), counters[pid]):
            arrival = (pts * ATS_TICKS_PER_PTS_TICK + packet_index) & 0x3FFFFFFF
            output += arrival.to_bytes(4) + packet
    return bytes(output)


def dts_stereo() -> bytes:
    stream = encode(STEREO_TONES, "stereo", ["-c:a", "dca", "-strict", "-2", "-b:a", "768k"], "dts", 0.26)
    frames = split_frames(stream, dts_frame_size)[:24]
    return m2ts({0x1100: timed(frames, 1_048_560, DTS_SAMPLES_PER_FRAME, DTS_CORE)})


def dts_hd_two_tracks() -> bytes:
    stream = encode(SURROUND_TONES, "5.1", ["-c:a", "dca", "-strict", "-2", "-b:a", "1509k"], "dts", 0.26)
    cores = timed(split_frames(stream, dts_frame_size)[:24], 48_754, DTS_SAMPLES_PER_FRAME, DTS_CORE)
    track = [
        frame for core in cores for frame in (core, AudioFrame(core.pts, HD_SUBSTREAM, placeholder_hd_substream()))
    ]
    return m2ts({0x1100: track, 0x1101: track})


def truehd_with_ac3_core() -> bytes:
    seconds = 0.26
    ac3 = encode(SURROUND_TONES, "5.1", ["-c:a", "ac3", "-b:a", "448k"], "ac3", seconds)
    truehd = encode(SURROUND_TONES, "5.1", ["-c:a", "truehd", "-strict", "-2"], "truehd", seconds)
    cores = timed(split_frames(ac3, ac3_frame_size)[:8], 134_953_950, AC3_SAMPLES_PER_FRAME, AC3_CORE)
    span = 8 * AC3_SAMPLES_PER_FRAME // TRUEHD_SAMPLES_PER_UNIT
    units = timed(split_frames(truehd, truehd_unit_size)[:span], 134_953_950, TRUEHD_SAMPLES_PER_UNIT, HD_SUBSTREAM)
    return m2ts({0x1100: cores + units})


@dataclass(frozen=True)
class Picture:
    width: int
    height: int
    pixels: list[list[int]]

    def visible_pixel_count(self) -> int:
        return sum(1 for row in self.pixels for index in row if index != 0)


def caption_shape(width: int, height: int) -> Picture:
    rows = []
    for y in range(height):
        row = []
        for x in range(width):
            in_bar = 8 <= y < height - 8 and (x // 23) % 2 == 0 and x < width - 9
            on_edge = in_bar and (y in (8, height - 9) or x % 23 in (0, 22))
            row.append(2 if on_edge else 1 if in_bar else 0)
        rows.append(row)
    rows[height // 2][width - 3] = 3
    return Picture(width, height, rows)


def run_length(picture: Picture) -> bytes:
    encoded = bytearray()
    for row in picture.pixels:
        x = 0
        while x < len(row):
            color = row[x]
            length = 1
            while x + length < len(row) and row[x + length] == color and length < 0x3FFF:
                length += 1
            encoded += encode_run(color, length)
            x += length
        encoded += b"\x00\x00"
    return bytes(encoded)


def encode_run(color: int, length: int) -> bytes:
    if color != 0 and length == 1:
        return bytes([color])
    long_run = length >= 64
    flags = (0x40 if long_run else 0) | (0x80 if color != 0 else 0)
    size = bytes([flags | length >> 8, length & 0xFF]) if long_run else bytes([flags | length])
    return b"\x00" + size + (bytes([color]) if color != 0 else b"")


def pgs_segment(segment_type: int, pts: int, payload: bytes) -> bytes:
    return b"PG" + struct.pack(">IIBH", pts, 0, segment_type, len(payload)) + payload


def pgs_display_set(pts: int, number: int, picture: Picture | None) -> bytes:
    x, y = 727, 870
    objects = struct.pack(">HBBHH", 0, 0, 0, x, y) if picture else b""
    state = 0x80 if picture else 0x00
    composition = struct.pack(">HHBHBBBB", 1920, 1080, 0x10, number, state, 0, 0, 1 if picture else 0) + objects
    width, height = (picture.width, picture.height) if picture else (469, 63)
    segments = [
        pgs_segment(0x16, pts, composition),
        pgs_segment(0x17, pts, bytes([1, 0]) + struct.pack(">HHHH", x, y, width, height)),
    ]
    if picture:
        palette = bytes([0, 0, 0, 16, 128, 128, 0, 1, 235, 128, 128, 255, 2, 16, 128, 128, 255, 3, 128, 128, 128, 128])
        data = struct.pack(">HH", picture.width, picture.height) + run_length(picture)
        header = struct.pack(">HBB", 0, 0, 0xC0) + len(data).to_bytes(3)
        segments += [pgs_segment(0x14, pts, palette), pgs_segment(0x15, pts, header + data)]
    return b"".join([*segments, pgs_segment(0x80, pts, b"")])


def pgs_two_display_sets() -> tuple[bytes, int]:
    picture = caption_shape(469, 63)
    stream = pgs_display_set(173_790, 0, picture) + pgs_display_set(357_750, 1, None)
    return stream, picture.visible_pixel_count()


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    (FIXTURES / "generated-dts-stereo.m2ts").write_bytes(dts_stereo())
    (FIXTURES / "generated-dts-hd-two-tracks.m2ts").write_bytes(dts_hd_two_tracks())
    (FIXTURES / "generated-truehd-ac3.m2ts").write_bytes(truehd_with_ac3_core())
    subtitles, visible = pgs_two_display_sets()
    (FIXTURES / "generated-pgs-two-display-sets.sup").write_bytes(subtitles)
    print(f"PGS caption visible pixels: {visible}")


if __name__ == "__main__":
    main()
