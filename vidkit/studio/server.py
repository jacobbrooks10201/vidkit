"""Voiceover studio (the app's Voice tab): record narration per shot in the
browser, set each shot's voice and clip-audio levels, re-time the video to fit,
and preview it. Mounted by vidkit.app at /voice/.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import wave
from urllib.parse import urlparse, parse_qs

from .script import parse_script, write_script
from ..httpbase import BaseHandler
from ..voicestate import VoiceState
from .. import audio
from ..core import FPS
from ..projects import PROJECTS, project_dir

import importlib
_audio_mtime = os.path.getmtime(audio.__file__)


def fresh_audio():
    """Mastering jobs run vidkit.audio from disk in a subprocess; reload our copy when
    that file changes, so both sides agree on which takes are up to date."""
    global audio, _audio_mtime
    t = os.path.getmtime(audio.__file__)
    if t != _audio_mtime:
        audio = importlib.reload(audio)
        _audio_mtime = t
    return audio

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = PROJECTS  # where the folder browser starts

# one render at a time per project
LOCK = threading.Lock()


# ---------------------------------------------------------------- projects

def is_project(d):
    return os.path.isfile(os.path.join(d, 'src', 'scenes.py'))


def browse(path):
    path = os.path.abspath(path or ROOT)
    entries = []
    try:
        names = sorted(os.listdir(path), key=str.lower)
    except OSError:
        names = []
    for n in names:
        p = os.path.join(path, n)
        if n.startswith('.') or not os.path.isdir(p) or n in ('build', '__pycache__', 'voice', 'node_modules'):
            continue
        entries.append({'name': n, 'path': p, 'is_project': is_project(p)})
    parent = os.path.dirname(path)
    return {'path': path, 'parent': parent if parent != path else None,
            'is_project': is_project(path), 'entries': entries}


def voice_dir(proj):
    return os.path.join(proj, 'voice')


def load_state(proj):
    return VoiceState(proj).read()


def run_plan(proj):
    """Shot list and default gaps, from the project's own scenes."""
    out = subprocess.run([sys.executable, '-m', 'vidkit.render', proj, '--plan'], cwd=REPO,
                         capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(out.stderr[-2000:])
    return json.loads(out.stdout.strip().splitlines()[-1])


def read_timeline(proj):
    p = os.path.join(proj, 'build', 'timeline.csv')
    tl = {}
    if os.path.exists(p):
        for line in open(p).read().splitlines()[1:]:
            sid, start, end, dur = line.split(',')
            tl[sid] = {'start': float(start), 'dur': float(dur)}
    return tl


def project_info(proj):
    plan = run_plan(proj)
    script = parse_script(os.path.join(proj, 'SCRIPT.md'))
    tl = read_timeline(proj)
    st = load_state(proj)
    fresh_audio()
    m = audio.settings(st)
    key = audio.settings_key(m)
    video = os.path.join(proj, 'build', 'with_clicks.mp4')
    final = os.path.join(proj, 'build', 'final_mix.mp4')
    shots = []
    for p in plan:
        sid = p['sid']
        s = st['shots'].get(sid, {})
        sc = script.get(sid, {})
        shots.append({
            'sid': sid,
            'section': sc.get('section', ''),
            'cue': sc.get('cue', ''),
            'text': sc.get('text', ''),
            'planned': p['dur'],
            'scripted': p.get('scripted', p['dur']),
            'length': s.get('length'),
            'render': tl.get(sid),
            'gap': s.get('gap', p['gap']),
            'default_gap': p['gap'],
            'active': s.get('active'),
            'gain_db': float(s.get('gain_db') or 0),
            'clip': bool(p.get('clip')),
            'clip_db': float(s.get('clip_db') or 0),
            'clip_file': (lambda f: os.path.exists(f) and {'path': os.path.relpath(f, proj), 'mtime': os.path.getmtime(f)})(
                os.path.join(proj, 'build', 'clip', sid + '.wav')),
            'takes': [dict(tk, master=('fresh' if audio.is_fresh(proj, sid, tk, key) else
                                       'stale' if tk.get('mastered') else 'none'),
                           mfile=os.path.relpath(audio.mastered_path(proj, sid, tk), proj))
                      for tk in s.get('takes', [])],
        })
    return {
        'dir': proj,
        'name': os.path.basename(proj),
        'fps': FPS,
        'shots': shots,
        'video': os.path.exists(video) and {'path': video, 'mtime': os.path.getmtime(video)},
        'final': os.path.exists(final) and {'path': final, 'mtime': os.path.getmtime(final)},
        'render': job_status(proj, 'render'),
        'mastering': dict(m, engine_used=audio.resolve(m['engine']), profile_text=audio.describe_profile(m.get('profile')),
                          engines=[{'id': e, 'label': l, 'available': ok} for e, l, ok in audio.engines()]),
        'master_job': job_status(proj, 'master'),
    }


# ---------------------------------------------------------------- takes

def wav_seconds(path):
    with wave.open(path) as w:
        return w.getnframes() / w.getframerate()


def suggest_trim(path, pre=0.2, post=0.6):
    """In/out points around the speech in a take, or None. The threshold is
    relative to this take's own voice and room noise (not a fixed level), and
    the padding is generous at the end so fading word endings are kept."""
    import numpy as np
    with wave.open(path) as w:
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float64) / 32768
    n = int(sr * 0.02)
    if len(x) < n * 10:
        return None
    db = 20 * np.log10(np.sqrt((x[:len(x) // n * n].reshape(-1, n) ** 2).mean(1)) + 1e-9)
    noise, voice = np.percentile(db, 10), np.percentile(db, 90)
    if voice - noise < 10:
        return None                      # no clear speech: leave the take whole
    thr = max(noise + 6, voice - 35)
    on = np.flatnonzero(db > thr)
    if not len(on):
        return None
    dur = len(x) / sr
    a = max(0.0, on[0] * n / sr - pre)
    b = min(dur, (on[-1] + 1) * n / sr + post)
    if a < 0.05 and b > dur - 0.05:
        return None
    return [round(a, 3), round(b, 3)]


def save_take(proj, sid, data, trim=True):
    """Save a recording. The whole recording is always kept; with trim on, a
    suggested trim is set as ordinary in/out points (drag or reset them)."""
    d = os.path.join(voice_dir(proj), 'takes', sid)
    os.makedirs(d, exist_ok=True)
    tid = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:4]
    # lossless float WAV from the studio (or Opus/WebM from a browser without AudioWorklet)
    raw = os.path.join(d, tid + ('.f32.wav' if data[:4] == b'RIFF' else '.webm'))
    with open(raw, 'wb') as f:
        f.write(data)
    out = os.path.join(d, tid + '.wav')
    # takes are 16-bit for every reader; triangular dither keeps the quiet tails clean
    r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', raw, '-ac', '1',
                        '-af', 'aresample=48000:dither_method=triangular', '-c:a', 'pcm_s16le', out],
                       capture_output=True, text=True)
    if r.returncode or not os.path.exists(out):
        raise RuntimeError('ffmpeg could not decode the recording: ' + r.stderr[-500:])
    os.remove(raw)
    dur = wav_seconds(out)
    span = suggest_trim(out) if trim else None
    with VoiceState(proj).edit() as st:
        sh = st['shots'].setdefault(sid, {'takes': []})
        take = {'id': tid, 'file': tid + '.wav', 'dur': round(dur, 3), 'created': time.time()}
        if span:
            take['trim'] = span
        sh['takes'].append(take)
        sh['active'] = tid
        auto = audio.settings(st)['enabled']
    if auto:
        start_master(proj)
    return take


def update_shot(proj, sid, body):
    with VoiceState(proj).edit() as st:
        sh = st['shots'].setdefault(sid, {'takes': []})
        if 'gain' in body:
            # per-shot level, applied on top of mastering
            sh['gain_db'] = round(max(-12.0, min(12.0, float(body['gain']))), 1)
        if 'clip_gain' in body:
            # per-shot level of the shot's own clip audio (trailer, game sound...); -60 = muted
            sh['clip_db'] = round(max(-60.0, min(12.0, float(body['clip_gain']))), 1)
        if 'gap' in body:
            sh['gap'] = max(0.0, min(10.0, float(body['gap'])))
        if 'active' in body:
            sh['active'] = body['active']
        if 'length' in body:
            # a fixed shot length (seconds), or null to go back to take + gap
            sh['length'] = None if body['length'] in (None, '') else max(0.5, float(body['length']))
        if 'trim' in body:
            # {take, start, end} in seconds; non-destructive
            t = body['trim']
            for tk in sh['takes']:
                if tk['id'] == t['take']:
                    if t.get('start') is None:
                        tk.pop('trim', None)
                    else:
                        a = max(0.0, min(float(t['start']), tk['dur']))
                        b = max(a + 0.1, min(float(t['end']), tk['dur']))
                        tk['trim'] = [round(a, 3), round(b, 3)]
        if 'delete' in body:
            tid = body['delete']
            for tk in list(sh['takes']):
                if tk['id'] == tid:
                    sh['takes'].remove(tk)
                    for p in (os.path.join(voice_dir(proj), 'takes', sid, tk['file']),
                              audio.mastered_path(proj, sid, tk)):
                        if os.path.exists(p):
                            os.remove(p)
            if sh.get('active') == tid:
                sh['active'] = sh['takes'][-1]['id'] if sh['takes'] else None
    if 'active' in body and audio.settings(load_state(proj))['enabled']:
        start_master(proj)
    return sh


def update_master(proj, body):
    """Project-wide mastering settings."""
    with VoiceState(proj).edit() as st:
        m = audio.settings(st)
        for k in ('enabled', 'engine', 'strength', 'target', 'voice_match'):
            if k in body:
                m[k] = body[k]
        m['target'] = max(-24.0, min(-10.0, float(m['target'])))
        st['master'] = m
    if body.get('learn'):
        if not audio.learn_project(proj, log=lambda s: None):
            raise ValueError('Not enough narration to learn from yet: record about 8 s of speech first.')
    return m


def take_peaks(proj, sid, tid, bins=1200):
    """Peak envelope of a take for the trim editor."""
    import numpy as np
    st = load_state(proj)
    tk = next(t for t in st['shots'][sid]['takes'] if t['id'] == tid)
    m = audio.settings(st)
    path = os.path.join(voice_dir(proj), 'takes', sid, tk['file'])
    if m['enabled'] and audio.is_fresh(proj, sid, tk, audio.settings_key(m)):
        path = audio.mastered_path(proj, sid, tk)
    with wave.open(path) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    n = max(1, len(x) // bins)
    pk = np.abs(x[:n * (len(x) // n)]).reshape(-1, n).max(1)
    return {'dur': tk['dur'], 'peaks': [round(float(v), 3) for v in pk]}


# ---------------------------------------------------------------- rendering

JOBS = {}  # (project, kind) -> job


def job_status(proj, kind):
    r = JOBS.get((proj, kind))
    if not r:
        return {'running': False}
    return {k: r[k] for k in ('running', 'done', 'total', 'log', 'ok', 'started', 'finished')}


def render_status(proj):
    return job_status(proj, 'render')


def start_job(proj, kind, args, total_re, step_re, after=None):
    with LOCK:
        old = JOBS.get((proj, kind))
        if old and old['running']:
            old['again'] = True      # run once more when this one finishes
            return False
        r = {'running': True, 'done': 0, 'total': None, 'log': [], 'ok': None,
             'started': time.time(), 'finished': None, 'again': False}
        JOBS[(proj, kind)] = r

    def work():
        while True:
            p = subprocess.Popen(args, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                line = line.rstrip()
                r['log'] = (r['log'] + [line])[-200:]
                m = re.match(total_re, line)
                if m:
                    r['total'], r['done'] = int(m.group(1)), 0
                if re.match(step_re, line):
                    r['done'] += 1
            p.wait()
            with LOCK:
                if r['again'] and p.returncode == 0:
                    r['again'] = False
                    continue
                r['ok'] = p.returncode == 0
                r['running'] = False
                r['finished'] = time.time()
            break

    threading.Thread(target=work, daemon=True).start()
    return True


def start_render(proj, full=False):
    return start_job(proj, 'render', [sys.executable, '-u', '-m', 'vidkit.render', proj, '--voice'],
                     r'rendering (\d+) shots', r'\s+S\S+: \d+ frames')


def start_mix(proj):
    """Audio only: clip stems, narration, final mix (after level changes)."""
    return start_job(proj, 'render', [sys.executable, '-u', '-m', 'vidkit.render', proj, '--mix'],
                     r'(?!x)x', r'(?!x)x')


def start_master(proj, all_takes=False, force=False):
    args = [sys.executable, '-u', '-m', 'vidkit.audio', proj] + (['--all'] if all_takes else []) + (['--force'] if force else [])
    return start_job(proj, 'master', args, r'mastering (\d+) takes', r'\s+S\S+/\S+: gain')


# ---------------------------------------------------------------- http

class Handler(BaseHandler):
    def project(self, q):
        return project_dir(q.get('dir', [''])[0])

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ('/', '/index.html'):
                return self.send_file(os.path.join(STATIC, 'index.html'))
            if u.path.startswith('/static/'):
                return self.send_file(os.path.join(STATIC, os.path.basename(u.path)))
            if u.path == '/api/browse':
                return self.send_json(browse(q.get('path', [None])[0]))
            if u.path == '/api/project':
                return self.send_json(project_info(self.project(q)))
            if u.path == '/api/render':
                return self.send_json(render_status(self.project(q)))
            if u.path == '/api/master':
                return self.send_json(job_status(self.project(q), 'master'))
            if u.path == '/api/peaks':
                return self.send_json(take_peaks(self.project(q), q['sid'][0], q['take'][0]))
            if u.path == '/media':
                proj = self.project(q)
                rel = q.get('path', [''])[0]
                full = os.path.abspath(os.path.join(proj, rel))
                if not full.startswith(proj + os.sep):
                    return self.send_error(403)
                return self.send_file(full)
            self.send_error(404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            proj = self.project(q)
            if u.path == '/api/take':
                sid = q['sid'][0]
                trim = q.get('trim', ['1'])[0] == '1'
                return self.send_json(save_take(proj, sid, self.body(), trim))
            if u.path == '/api/shot':
                return self.send_json(update_shot(proj, q['sid'][0], json.loads(self.body() or b'{}')))
            if u.path == '/api/render':
                return self.send_json({'started': start_render(proj)})
            if u.path == '/api/mix':
                return self.send_json({'started': start_mix(proj)})
            if u.path == '/api/master/settings':
                return self.send_json(update_master(proj, json.loads(self.body() or b'{}')))
            if u.path == '/api/master':
                b = json.loads(self.body() or b'{}')
                return self.send_json({'started': start_master(proj, b.get('all', False), b.get('force', False))})
            if u.path == '/api/script':
                b = json.loads(self.body() or b'{}')
                with LOCK:
                    write_script(os.path.join(proj, 'SCRIPT.md'), q['sid'][0], b.get('text'), b.get('cue'))
                return self.send_json({'ok': True})
            self.send_error(404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)
