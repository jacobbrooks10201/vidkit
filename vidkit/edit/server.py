"""The app's Edit & Mix tab (mounted by vidkit.app at /edit/): a small editor
for the final video.

The timeline is <project>/edit.json:

    video:    the picture, as segments played one after another
              [{src, in, out, gain_db, mute}]  (src: a render or any video in the
              project; in/out: seconds in that file). Each segment's own sound
              comes along with it at its gain.
    clips:    audio placed on the output timeline
              [{file, start, trim_in, trim_out, gain_db, fade_in, fade_out, mute}]
    loudnorm: {enabled, target}

Export writes <project>/build/export/<name>_<date-time>.mp4. If the video track
is a single untouched render, the picture is copied bit for bit; otherwise the
cut is re-encoded (x264, CRF 16). Audio is AAC 384 kbps, 48 kHz stereo,
optionally loudness-normalised (two-pass), with fast-start.
"""
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import urlparse, parse_qs

import numpy as np

from ..httpbase import BaseHandler
from ..projects import RENDERS, VIDEO_EXT, AUDIO_EXT, project_dir, files_under, inside
from ..core import W, H, FPS

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
VIDEO_DIRS = ('build', 'sources', 'audio')
AUDIO_DIRS = ('audio', 'midi', 'build', 'sources')
BUILD_AUDIO = ('narration.wav', 'clip_audio.wav', 'clicks.wav')   # render stems worth mixing by hand
JOBS = {}
LOCK = threading.Lock()
_PROBE = {}


# ---------------------------------------------------------------- media info

def probe(path):
    key = (path, os.path.getmtime(path))
    if key in _PROBE:
        return _PROBE[key]
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,channels,width,height',
                        '-of', 'json', path], capture_output=True, text=True)
    d = json.loads(r.stdout or '{}')
    st = d.get('streams', [])
    v = next((s for s in st if s.get('codec_type') == 'video'), None)
    out = {'duration': float(d.get('format', {}).get('duration', 0) or 0),
           'audio': any(s.get('codec_type') == 'audio' for s in st),
           'video': bool(v), 'width': v and v.get('width'), 'height': v and v.get('height'),
           'channels': max([s.get('channels', 0) for s in st if s.get('codec_type') == 'audio'] or [0])}
    _PROBE[key] = out
    return out


def peaks(proj, path, per_sec=50):
    """Waveform envelope (peak per 1/per_sec s), cached in build/.peaks/."""
    key = hashlib.sha1(f'{path}|{os.path.getmtime(path)}|{per_sec}'.encode()).hexdigest()[:16]
    cache = os.path.join(proj, 'build', '.peaks', key + '.json')
    if os.path.exists(cache):
        return json.load(open(cache))
    sr = 8000
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-vn', '-ac', '1', '-ar', str(sr), '-f', 's16le', '-'],
                       capture_output=True)
    x = np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768
    n = sr // per_sec
    m = len(x) // n
    pk = np.abs(x[:m * n]).reshape(m, n).max(1) if m else np.zeros(0)
    out = {'per_sec': per_sec, 'peaks': [round(float(v), 3) for v in pk]}
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    json.dump(out, open(cache, 'w'))
    return out


# ---------------------------------------------------------------- project files

def list_files(proj):
    vids, auds = [], []
    for rel in files_under(proj, VIDEO_DIRS, VIDEO_EXT):
        if rel.startswith('build' + os.sep) and not (os.path.basename(rel) in RENDERS or 'export' in rel.split(os.sep)):
            continue
        info = probe(os.path.join(proj, rel))
        if info['video']:
            vids.append({'path': rel, 'duration': info['duration'], 'audio': info['audio'],
                         'mtime': os.path.getmtime(os.path.join(proj, rel))})
    for rel in files_under(proj, AUDIO_DIRS, AUDIO_EXT):
        if rel.startswith('build' + os.sep) and os.path.basename(rel) not in BUILD_AUDIO:
            continue
        p = os.path.join(proj, rel)
        info = probe(p)
        auds.append({'path': rel, 'duration': info['duration'], 'channels': info['channels'], 'mtime': os.path.getmtime(p)})
    # cleaned MIDI that hasn't been rendered to a WAV yet (the editor can't play MIDI)
    clean = files_under(proj, ('midi',), ('.clean.mid',))
    pending = [c for c in clean if not any(a['path'].startswith(os.path.dirname(c) + os.sep) for a in auds)]
    return {'video': vids, 'audio': auds, 'midi_without_wav': pending}


def default_render(proj):
    for r in RENDERS:
        if os.path.isfile(os.path.join(proj, 'build', r)):
            return os.path.join('build', r)
    return None


def edit_path(proj):
    return os.path.join(proj, 'edit.json')


def load_edit(proj):
    p = edit_path(proj)
    e = json.load(open(p)) if os.path.exists(p) else {}
    if not e.get('video'):
        src = default_render(proj)
        e['video'] = [{'src': src, 'in': 0.0, 'out': probe(os.path.join(proj, src))['duration'],
                       'gain_db': 0.0, 'mute': False}] if src else []
    if 'clips' not in e:
        old = os.path.join(proj, 'mix.json')          # the old mixer's clips carry over
        e['clips'] = json.load(open(old)).get('clips', []) if os.path.exists(old) else []
    e.setdefault('loudnorm', {'enabled': True, 'target': -14.0})
    return e


def save_edit(proj, e):
    tmp = edit_path(proj) + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(e, f, indent=1)
    os.replace(tmp, edit_path(proj))


# ---------------------------------------------------------------- export

def untouched(proj, segs):
    """One segment covering a whole render: the picture can be copied as is."""
    if len(segs) != 1:
        return False
    s = segs[0]
    d = probe(os.path.join(proj, s['src']))['duration']
    return s['in'] <= 0.02 and s['out'] >= d - 0.05


def build_graph(proj, e, with_video):
    """(ffmpeg input args, filter graph, output duration). Labels: [vout] (when
    with_video) and [mix]."""
    segs = [s for s in e['video'] if s['out'] - s['in'] > 0.01]
    if not segs:
        raise ValueError('the video track is empty')
    srcs, inputs = [], []
    for s in segs:
        if s['src'] not in srcs:
            srcs.append(s['src'])
            inputs += ['-i', os.path.join(proj, s['src'])]
    total = sum(s['out'] - s['in'] for s in segs)
    parts, vl, al = [], [], []
    for k, s in enumerate(segs):
        i = srcs.index(s['src'])
        info = probe(os.path.join(proj, s['src']))
        a, b = float(s['in']), float(s['out'])
        if with_video:
            parts.append(f'[{i}:v]trim=start={a:.4f}:end={b:.4f},setpts=PTS-STARTPTS,'
                         f'scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,'
                         f'fps={FPS},format=yuv420p,setsar=1[v{k}]')
            vl.append(f'[v{k}]')
        g = -120 if s.get('mute') else float(s.get('gain_db', 0))
        if info['audio']:
            parts.append(f'[{i}:a]atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS,'
                         f'aformat=sample_rates=48000:channel_layouts=stereo,volume={g}dB,'
                         f'apad,atrim=duration={b - a:.4f}[a{k}]')
        else:
            parts.append(f'anullsrc=r=48000:cl=stereo,atrim=duration={b - a:.4f}[a{k}]')
        al.append(f'[a{k}]')
    if with_video:
        parts.append(''.join(vl) + f'concat=n={len(vl)}:v=1:a=0[vout]')
    parts.append(''.join(al) + f'concat=n={len(al)}:v=0:a=1[base]')
    labels = ['[base]']
    n_in = len(srcs)
    for c in e['clips']:
        if c.get('mute'):
            continue
        p = os.path.join(proj, c['file'])
        if not os.path.exists(p):
            continue
        dur = probe(p)['duration']
        tin = max(0.0, float(c.get('trim_in', 0)))
        tout = float(c.get('trim_out') or dur)
        ln = tout - tin
        start = float(c.get('start', 0))
        if start < 0:                       # a clip that starts before 0:00 loses its head
            tin, ln, start = tin - start, ln + start, 0.0
        if ln <= 0.01 or start >= total:
            continue
        inputs += ['-i', p]
        f = [f'atrim=start={tin:.4f}:duration={ln:.4f}', 'asetpts=PTS-STARTPTS',
             'aformat=sample_rates=48000:channel_layouts=stereo', f'volume={float(c.get("gain_db", 0)):.2f}dB']
        fi, fo = float(c.get('fade_in', 0)), float(c.get('fade_out', 0))
        if fi > 0:
            f.append(f'afade=t=in:st=0:d={min(fi, ln):.3f}')
        if fo > 0:
            f.append(f'afade=t=out:st={max(0, ln - fo):.3f}:d={min(fo, ln):.3f}')
        f.append(f'adelay=delays={int(round(start * 1000))}:all=1')
        parts.append(f'[{n_in}:a]' + ','.join(f) + f'[c{n_in}]')
        labels.append(f'[c{n_in}]')
        n_in += 1
    parts.append(''.join(labels) + f'amix=inputs={len(labels)}:normalize=0:duration=first,'
                 f'apad,atrim=duration={total:.4f}[mix]')
    return inputs, ';'.join(parts), total


def export_job(proj, e, job):
    copy = untouched(proj, e['video'])
    inputs, graph, total = build_graph(proj, e, with_video=not copy)
    ln = e.get('loudnorm', {})
    out_label = '[mix]'
    if ln.get('enabled'):
        job['stage'] = 'measuring loudness'
        a_inputs, a_graph, _ = build_graph(proj, e, with_video=False)
        tgt = float(ln.get('target', -14))
        r = subprocess.run(['ffmpeg', '-hide_banner', '-nostats'] + a_inputs +
                           ['-filter_complex', a_graph + f';[mix]loudnorm=I={tgt}:TP=-1.0:LRA=11:print_format=json[o]',
                            '-map', '[o]', '-f', 'null', '-'], capture_output=True, text=True)
        j = json.loads(r.stderr[r.stderr.rindex('{'):r.stderr.rindex('}') + 1])
        graph += (f';[mix]loudnorm=I={tgt}:TP=-1.0:LRA=11:measured_I={j["input_i"]}:measured_TP={j["input_tp"]}'
                  f':measured_LRA={j["input_lra"]}:measured_thresh={j["input_thresh"]}:offset={j["target_offset"]}'
                  f':linear=true,aresample=48000[norm]')
        out_label = '[norm]'
        job['measured'] = {'input_lufs': float(j['input_i']), 'input_true_peak': float(j['input_tp'])}
    stamp = time.strftime('%Y-%m-%d_%H%M%S')
    outdir = os.path.join(proj, 'build', 'export')
    os.makedirs(outdir, exist_ok=True)
    out = os.path.join(outdir, f'{os.path.basename(proj)}_{stamp}.mp4')
    job['stage'] = 'writing (picture copied)' if copy else 'writing (re-encoding the cut)'
    vmap = ['-map', '0:v', '-c:v', 'copy'] if copy else \
        ['-map', '[vout]', '-c:v', 'libx264', '-preset', 'medium', '-crf', '16', '-pix_fmt', 'yuv420p']
    cmd = ['ffmpeg', '-hide_banner', '-y', '-nostats', '-progress', 'pipe:1'] + inputs + [
        '-filter_complex', graph] + vmap + ['-map', out_label,
        '-c:a', 'aac', '-b:a', '384k', '-ar', '48000', '-ac', '2', '-t', f'{total:.3f}',
        '-movflags', '+faststart', out + '.part.mp4']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    err = []
    threading.Thread(target=lambda: err.extend(p.stderr), daemon=True).start()
    for line in p.stdout:
        mm = re.match(r'out_time_us=(\d+)', line)
        if mm and total:
            job['progress'] = min(1.0, int(mm.group(1)) / 1e6 / total)
    if p.wait():
        raise RuntimeError(''.join(err)[-1500:])
    os.replace(out + '.part.mp4', out)
    r = subprocess.run(['ffmpeg', '-hide_banner', '-i', out, '-map', '0:a', '-af', 'ebur128=peak=true', '-f', 'null', '-'],
                       capture_output=True, text=True).stderr
    i = re.findall(r'I:\s+(-?[\d.]+) LUFS', r)
    tp = re.findall(r'Peak:\s+(-?[\d.]+) dBFS', r)
    job['result'] = {'file': os.path.relpath(out, proj), 'size_mb': round(os.path.getsize(out) / 1e6, 1),
                     'duration': probe(out)['duration'], 'copied': copy,
                     'lufs': float(i[-1]) if i else None, 'true_peak': float(tp[-1]) if tp else None}


def start_export(proj):
    with LOCK:
        if JOBS.get(proj, {}).get('running'):
            return False
        job = {'running': True, 'stage': 'starting', 'progress': 0.0, 'error': None, 'result': None,
               'started': time.time()}
        JOBS[proj] = job
    e = load_edit(proj)

    def work():
        try:
            export_job(proj, e, job)
        except Exception as ex:
            job['error'] = str(ex)
        job['running'] = False
        job['finished'] = time.time()

    threading.Thread(target=work, daemon=True).start()
    return True


def exports(proj):
    d = os.path.join(proj, 'build', 'export')
    if not os.path.isdir(d):
        return []
    return [{'file': os.path.join('build', 'export', f), 'size_mb': round(os.path.getsize(os.path.join(d, f)) / 1e6, 1),
             'mtime': os.path.getmtime(os.path.join(d, f))}
            for f in sorted(os.listdir(d), reverse=True) if f.endswith('.mp4') and '.part' not in f]


# ---------------------------------------------------------------- http

class Handler(BaseHandler):
    def proj(self, q):
        return project_dir(q.get('dir', [''])[0])

    def file(self, proj, q):
        p = os.path.abspath(os.path.join(proj, q['file'][0]))
        if not inside(p, proj) or not os.path.isfile(p):
            raise ValueError('no such file in the project')
        return p

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ('/', '/index.html'):
                return self.send_file(os.path.join(STATIC, 'index.html'))
            proj = self.proj(q)
            if u.path == '/api/project':
                return self.send_json({'dir': proj, 'name': os.path.basename(proj), 'edit': load_edit(proj),
                                       'files': list_files(proj), 'exports': exports(proj), 'job': JOBS.get(proj),
                                       'size': [W, H], 'fps': FPS})
            if u.path == '/api/peaks':
                return self.send_json(peaks(proj, self.file(proj, q)))
            if u.path == '/api/export':
                return self.send_json(JOBS.get(proj) or {'running': False})
            if u.path == '/media':
                return self.send_file(self.file(proj, q))
            self.send_error(404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            proj = self.proj(q)
            if u.path == '/api/edit':
                save_edit(proj, json.loads(self.body() or b'{}'))
                return self.send_json({'ok': True})
            if u.path == '/api/upload':
                name = os.path.basename(q['name'][0])
                low = name.lower()
                if low.endswith(AUDIO_EXT):
                    d = os.path.join(proj, 'audio')
                elif low.endswith(VIDEO_EXT):
                    d = os.path.join(proj, 'sources', 'video')
                else:
                    raise ValueError('not an audio or video file: ' + name)
                os.makedirs(d, exist_ok=True)
                base, ext = os.path.splitext(name)
                p, k = os.path.join(d, name), 1
                while os.path.exists(p):
                    p, k = os.path.join(d, f'{base}_{k}{ext}'), k + 1
                left = int(self.headers.get('Content-Length') or 0)
                with open(p + '.part', 'wb') as f:       # stream: media files can be hundreds of MB
                    while left > 0:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            break
                        f.write(chunk)
                        left -= len(chunk)
                os.replace(p + '.part', p)
                info = probe(p)
                return self.send_json({'path': os.path.relpath(p, proj), 'duration': info['duration'],
                                       'video': info['video'], 'audio': info['audio'], 'channels': info['channels']})
            if u.path == '/api/export':
                return self.send_json({'started': start_export(proj)})
            self.send_error(404)
        except Exception as e:
            self.send_json({'error': str(e)}, 400)
