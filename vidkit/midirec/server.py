"""MIDI recorder: play a render and record your keyboard against it.

The app's Record MIDI tab (mounted by vidkit.app at /record/). Each take is a
full pass from 0:00 and is saved as <project>/midi/raw/<project>_<date-time>.mid,
where MIDI time 0:00 is exactly video time 0:00, plus a .json sidecar describing
the take. The Clean MIDI tab picks takes up from there.

How the alignment works: the keyboard is read on the server (ALSA, through
aseqdump), and every event is stamped with the server's monotonic clock. The
browser plays the video and reports, for every frame, its media time and the
moment it is shown on screen, converted to the server's clock with a
round-trip sync. At the end of the take the server fits media time against its
clock (a straight line, so slow drift over a long video is absorbed) and
converts each MIDI event to video time.
"""
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import urlparse, parse_qs

from ..httpbase import BaseHandler
from .. import smf
from ..projects import PROJECTS, list_renders, project_of, project_dir, inside

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = PROJECTS


# ---------------------------------------------------------------- devices

def list_ports():
    """ALSA MIDI input ports: [{'port': '24:0', 'client': ..., 'name': ...}]."""
    r = subprocess.run(['aseqdump', '-l'], capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines()[1:]:
        m = re.match(r'\s*(\d+:\d+)\s{2,}(.+?)\s{2,}(.+?)\s*$', line)
        if m and m.group(2) != 'System':      # ALSA's own timer/announce ports aren't instruments
            out.append({'port': m.group(1), 'client': m.group(2), 'name': m.group(3),
                        'virtual': 'Through' in m.group(2)})
    return out


CH = r'(\d+)'
PATTERNS = [
    (re.compile(r'Note on\s+' + CH + r', note (\d+), velocity (\d+)'), lambda c, n, v: (0x90, n, v)),
    (re.compile(r'Note off\s+' + CH + r', note (\d+)(?:, velocity (\d+))?'), lambda c, n, v: (0x80, n, v or 0)),
    (re.compile(r'Control change\s+' + CH + r', controller (\d+), value (\d+)'), lambda c, n, v: (0xB0, n, v)),
    (re.compile(r'Program change\s+' + CH + r', program (\d+)'), lambda c, n, v=None: (0xC0, n)),
    (re.compile(r'Channel aftertouch\s+' + CH + r', value (\d+)'), lambda c, n, v=None: (0xD0, n)),
    (re.compile(r'Polyphonic aftertouch\s+' + CH + r', note (\d+), value (\d+)'), lambda c, n, v: (0xA0, n, v)),
    (re.compile(r'Pitch bend\s+' + CH + r', value (-?\d+)'), None),
]


def parse(line):
    """One aseqdump line -> raw MIDI bytes, or None for anything else."""
    for rx, mk in PATTERNS:
        m = rx.search(line)
        if not m:
            continue
        ch = int(m.group(1)) & 0x0F
        if mk is None:  # pitch bend: aseqdump prints -8192..8191
            v = int(m.group(2)) + 8192
            return bytes([0xE0 | ch, v & 0x7F, (v >> 7) & 0x7F])
        g = [int(x) if x is not None else None for x in m.groups()[1:]]
        b = mk(ch, *g) if len(g) > 1 else mk(ch, g[0])
        return bytes([b[0] | ch] + [x & 0x7F for x in b[1:]])
    return None


class Monitor:
    """Reads one ALSA port continuously; keeps live state for the indicator and,
    while a take is running, every event with its server timestamp."""

    def __init__(self):
        self.lock = threading.Lock()
        self.port = None
        self.proc = None
        self.connected = False
        self.last_event = None      # monotonic time of the last channel message
        self.last_any = None        # ... of anything (including active sensing)
        self.held = set()
        self.sustain = 0
        self.count = 0
        self.recent = []            # [(seq, note, velocity)] for flashing keys
        self.seq = 0
        self.rec = None             # list of (t, bytes) while recording
        self.dropouts = []          # (t_lost, t_back) while recording
        threading.Thread(target=self._watch, daemon=True).start()

    def select(self, port):
        with self.lock:
            self.port = port
            self._stop()
            self.held.clear()
        self._start()

    def _stop(self):
        if self.proc:
            try:
                self.proc.kill()
            except Exception:
                pass
            self.proc = None
        self.connected = False

    def _start(self):
        port = self.port
        if not port:
            return
        p = subprocess.Popen(['stdbuf', '-oL', 'aseqdump', '-p', port], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        with self.lock:
            if port != self.port:
                p.kill()
                return
            self.proc = p
        threading.Thread(target=self._read, args=(p,), daemon=True).start()

    def _read(self, p):
        for line in p.stdout:
            t = time.monotonic()
            if 'Waiting for data' in line:
                with self.lock:
                    self.connected = True
                continue
            if 'Source' in line and 'Event' in line:
                continue
            msg = parse(line)
            with self.lock:
                self.last_any = t
                if msg is None:
                    continue
                self.last_event = t
                self.count += 1
                kind = msg[0] & 0xF0
                if kind == 0x90 and msg[2] > 0:
                    self.held.add(msg[1])
                    self.seq += 1
                    self.recent = (self.recent + [(self.seq, msg[1], msg[2])])[-64:]
                elif kind == 0x80 or (kind == 0x90 and msg[2] == 0):
                    self.held.discard(msg[1])
                elif kind == 0xB0 and msg[1] == 64:
                    self.sustain = msg[2]
                if self.rec is not None:
                    self.rec.append((t, msg))
        with self.lock:
            if self.proc is p:
                self.connected = False

    def _watch(self):
        """Every 2 s: is the port still there? Reconnect if it came back."""
        while True:
            time.sleep(2)
            port = self.port
            if not port:
                continue
            present = any(x['port'] == port for x in list_ports())
            alive = self.proc is not None and self.proc.poll() is None
            if present and not (alive and self.connected):
                with self.lock:
                    self._stop()
                self._start()
            elif not present:
                with self.lock:
                    if self.connected and self.rec is not None:
                        self.dropouts.append([time.monotonic(), None])
                    self._stop()
            if present and self.dropouts and self.dropouts[-1][1] is None and self.connected:
                self.dropouts[-1][1] = time.monotonic()

    def status(self, since=0):
        now = time.monotonic()
        with self.lock:
            return {
                'port': self.port, 'connected': self.connected,
                'last_event_ago': None if self.last_event is None else now - self.last_event,
                'last_any_ago': None if self.last_any is None else now - self.last_any,
                'held': sorted(self.held), 'sustain': self.sustain, 'count': self.count,
                'recent': [r for r in self.recent if r[0] > since], 'seq': self.seq,
                'recording': self.rec is not None, 'rec_events': len(self.rec) if self.rec is not None else 0,
                'dropouts': len(self.dropouts),
            }


MON = Monitor()


# ---------------------------------------------------------------- takes

class Take:
    def __init__(self, video, duration):
        self.video = video
        self.duration = duration
        self.frames = []            # (media_time, server_time_shown)
        self.started = time.time()


TAKE = None


def fit(frames):
    """media = a * server + b, least squares with outliers (pauses, stalls,
    the odd late frame) dropped. Returns (a, b, rms residual in ms, n used)."""
    import numpy as np
    if len(frames) < 10:
        raise ValueError('not enough video frames were reported to align the take')
    f = np.array(frames, dtype=float)
    m, s = f[:, 0], f[:, 1]
    keep = np.ones(len(m), bool)
    for _ in range(4):
        A = np.vstack([s[keep], np.ones(keep.sum())]).T
        a, b = np.linalg.lstsq(A, m[keep], rcond=None)[0]
        r = m - (a * s + b)
        keep = np.abs(r) < max(0.015, 3 * np.std(r[keep]))
    rms = float(np.sqrt(np.mean(r[keep] ** 2)) * 1000)
    return float(a), float(b), rms, int(keep.sum())


def finish_take(take, events, dropouts, latency_ms, complete, port):
    a, b, rms, n = fit(take.frames)
    lat = latency_ms / 1000.0
    out = []
    for t, msg in events:
        v = a * t + b - lat
        out.append((max(0.0, v), msg))
    proj = project_of(take.video)
    d = os.path.join(proj, 'midi', 'raw')
    os.makedirs(d, exist_ok=True)
    stamp = time.strftime('%Y-%m-%d_%H%M%S', time.localtime(take.started))
    path = os.path.join(d, f'{os.path.basename(proj)}_{stamp}.mid')
    end = take.duration if complete else max([e[0] for e in out] + [0.0])
    notes = [e for e in out if e[1][0] & 0xF0 == 0x90 and e[1][2] > 0]
    smf.write(path, out, end=end, name=f'{os.path.basename(proj)} soundtrack {stamp}')
    info = {
        'midi': os.path.basename(path),
        'video': os.path.relpath(take.video, proj),
        'video_duration': take.duration,
        'time_zero': 'MIDI 0:00 is video 0:00',
        'recorded_at': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(take.started)),
        'device': port,
        'complete': complete,
        'events': len(out),
        'notes': len(notes),
        'first_note': round(notes[0][0], 4) if notes else None,
        'last_event': round(max(e[0] for e in out), 4) if out else None,
        'latency_compensation_ms': latency_ms,
        'alignment': {'frames_used': n, 'frames_reported': len(take.frames), 'rms_ms': round(rms, 2),
                      'clock_rate': round(a, 8)},
        'disconnections': [[round(a * x + b, 2), None if y is None else round(a * y + b, 2)] for x, y in dropouts],
    }
    with open(path[:-4] + '.json', 'w') as f:
        json.dump(info, f, indent=1)
    return info


def list_videos(proj=None):
    return list_renders(ROOT, only=proj)


def list_takes(video):
    d = os.path.join(project_of(video), 'midi', 'raw')
    out = []
    if os.path.isdir(d):
        for f in sorted(os.listdir(d), reverse=True):
            if f.endswith('.json'):
                try:
                    out.append(json.load(open(os.path.join(d, f))))
                except Exception:
                    pass
    return out


# ---------------------------------------------------------------- http

class Handler(BaseHandler):
    def video_path(self, q):
        p = os.path.abspath(q.get('video', [''])[0])
        if not (inside(p, ROOT) and p.endswith('.mp4') and os.path.isfile(p)):
            raise ValueError('unknown video')
        return p

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ('/', '/index.html'):
                return self.send_file(os.path.join(STATIC, 'index.html'))
            if u.path == '/api/clock':
                return self.send_json({'t': time.monotonic()})
            if u.path == '/api/devices':
                return self.send_json({'ports': list_ports(), 'selected': MON.port})
            if u.path == '/api/status':
                return self.send_json(MON.status(int(q.get('since', ['0'])[0])))
            if u.path == '/api/videos':
                d = q.get('dir', [''])[0]
                return self.send_json(list_videos(project_dir(d) if d else None))
            if u.path == '/api/takes':
                return self.send_json(list_takes(self.video_path(q)))
            if u.path == '/video':
                return self.send_file(self.video_path(q))
            self.send_error(404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)

    def do_POST(self):
        global TAKE
        u = urlparse(self.path)
        try:
            body = json.loads(self.body() or b'{}')
            if u.path == '/api/device':
                MON.select(body.get('port') or None)
                return self.send_json({'ok': True})
            if u.path == '/api/record/start':
                video = os.path.abspath(body['video'])
                if not inside(video, ROOT):
                    raise ValueError('unknown video')
                with MON.lock:
                    MON.rec = []
                    MON.dropouts = []
                TAKE = Take(video, float(body['duration']))
                return self.send_json({'ok': True, 't': time.monotonic()})
            if u.path == '/api/record/frames':
                if TAKE is not None:
                    TAKE.frames.extend(body.get('frames', []))
                return self.send_json({'ok': True})
            if u.path == '/api/record/stop':
                with MON.lock:
                    events, MON.rec = MON.rec or [], None
                    drops = list(MON.dropouts)
                take, TAKE = TAKE, None
                if take is None:
                    raise ValueError('no take is running')
                if body.get('discard'):
                    return self.send_json({'discarded': True})
                take.frames.extend(body.get('frames', []))
                return self.send_json(finish_take(take, events, drops, float(body.get('latency_ms', 0)),
                                                  bool(body.get('complete')), MON.port))
            self.send_error(404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)
