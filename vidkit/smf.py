"""Minimal Standard MIDI File writer (format 0), no dependencies.

Events are (seconds, bytes) with raw channel-message bytes, e.g.
(1.25, bytes([0x90, 60, 100])). The file uses a fixed tempo, so ticks map
linearly to seconds: time in the file equals the times you pass in.
"""
import struct

PPQ = 960
TEMPO = 500000  # microseconds per quarter note (120 bpm): 1 s = 1920 ticks


def _vlq(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _meta(kind, data):
    return bytes([0xFF, kind]) + _vlq(len(data)) + data


def write(path, events, end=None, name=None, markers=()):
    """events: [(seconds, bytes)]; end: seconds of the end-of-track (defaults
    to the last event); markers: [(seconds, text)]."""
    tps = PPQ * 1_000_000 / TEMPO
    items = [(0.0, 0, _meta(0x51, TEMPO.to_bytes(3, 'big')))]
    if name:
        items.append((0.0, 0, _meta(0x03, name.encode('utf-8'))))
    for t, text in markers:
        items.append((max(0.0, t), 1, _meta(0x06, text.encode('utf-8'))))
    for t, msg in events:
        items.append((max(0.0, t), 2, bytes(msg)))
    items.sort(key=lambda e: (e[0], e[1]))
    last = items[-1][0] if items else 0.0
    end = max(last, end or 0.0)
    track = bytearray()
    tick = 0
    for t, _, data in items:
        tt = int(round(t * tps))
        track += _vlq(max(0, tt - tick)) + data
        tick = max(tick, tt)
    track += _vlq(max(0, int(round(end * tps)) - tick)) + _meta(0x2F, b'')
    with open(path, 'wb') as f:
        f.write(b'MThd' + struct.pack('>IHHH', 6, 0, 1, PPQ))
        f.write(b'MTrk' + struct.pack('>I', len(track)) + track)


def read_times(path):
    """(seconds, bytes) of the channel messages in a file written by write()
    (fixed tempo, format 0). For checks and tests."""
    data = open(path, 'rb').read()
    ppq = struct.unpack('>H', data[12:14])[0]
    i = data.index(b'MTrk') + 8
    tick, tempo, out, status = 0, TEMPO, [], 0
    while i < len(data):
        d = 0
        while True:
            b = data[i]
            i += 1
            d = (d << 7) | (b & 0x7F)
            if not b & 0x80:
                break
        tick += d
        b = data[i]
        if b == 0xFF:
            kind, ln = data[i + 1], data[i + 2]
            if kind == 0x51:
                tempo = int.from_bytes(data[i + 3:i + 6], 'big')
            i += 3 + ln
            continue
        if b & 0x80:
            status = b
            i += 1
        n = 1 if status & 0xF0 in (0xC0, 0xD0) else 2
        out.append((tick * tempo / 1_000_000 / ppq, bytes([status]) + data[i:i + n]))
        i += n
    return out
