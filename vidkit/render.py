#!/usr/bin/env python3
"""Render a video project.

  python -m vidkit.render projects/<name>                 # render every shot, then assemble
  python -m vidkit.render projects/<name> S5c S6d         # re-render only these shots, then assemble
  python -m vidkit.render projects/<name> --changed       # only shots whose timing changed
  python -m vidkit.render projects/<name> --stills        # two stills per shot -> build/stills/
  python -m vidkit.render projects/<name> --assemble      # only re-join shots and rebuild the audio
  python -m vidkit.render projects/<name> --mix           # only rebuild the audio (clip stems, narration, mix)
  python -m vidkit.render projects/<name> --voice         # what the studio runs: fit takes, render changes, mix

A video project is a folder with `src/scenes.py` (providing `build()`, which
returns the list of shots) and writes everything to its own `build/`:
  shots/<id>.mp4      one file per shot (silent), plus <id>.json (its timing signature)
  video_silent.mp4    all shots joined
  clicks.wav          sound-event (click) track, 48 kHz, aligned to video_silent.mp4
  with_clicks.mp4     video + click track
  clip/<id>.wav       the sound of a shot's source clips (shots that list `clip_audio`)
  narration.wav       recorded takes placed at their shots (when there are takes)
  clip_audio.wav      the clip stems at the studio's per-shot clip levels
  final_mix.mp4       video + narration + clicks + clip audio
  timeline.csv        start/end of every shot

Shots that play their source footage's sound list it as `clip_audio`:
(shot time, clip path relative to the project, clip time, clip seconds[, gain dB[, speed]]).
"""
import argparse
import importlib
import json
import csv
import os
import subprocess
import sys
import wave
from multiprocessing import Pool

import numpy as np
import cairo

from .core import W, H, FPS
from . import clicks

SR = 48000
VIDEO = None   # the project folder
BUILD = None   # its build/ folder
scenes = None  # its scenes module
SCRIPTED = {}  # scripted shot lengths (for --plan)


def load_video(video_dir):
    """Point the renderer at a project folder and import its scenes."""
    global VIDEO, BUILD, scenes
    VIDEO = os.path.abspath(video_dir)
    BUILD = os.path.join(VIDEO, 'build')
    src = os.path.join(VIDEO, 'src')
    if src not in sys.path:
        sys.path.insert(0, src)
    scenes = importlib.import_module('scenes')
    return scenes


JOB_MB = 1200  # one worker: its x264 encoder plus a footage decoder or two


def default_jobs():
    """One worker per core, but no more than the free memory holds, so a full
    render can't push the machine into swap or the OOM killer."""
    n = os.cpu_count() or 1
    try:
        with open('/proc/meminfo') as f:
            avail = next(int(l.split()[1]) for l in f if l.startswith('MemAvailable:')) // 1024
    except (OSError, StopIteration):
        return n
    return max(1, min(n, avail // JOB_MB))


def shot_by_id(sid):
    for s in scenes.build():
        if s.sid == sid:
            return s
    raise KeyError(sid)


def render_shot(sid):
    shot = shot_by_id(sid)
    os.makedirs(os.path.join(BUILD, 'shots'), exist_ok=True)
    out = os.path.join(BUILD, 'shots', f'{sid}.mp4')
    nframes = int(round(shot.dur * FPS))
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    c = cairo.Context(surf)
    cmd = ['ffmpeg', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgra',
           '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-', '-c:v', 'libx264', '-preset', 'medium',
           '-crf', '16', '-pix_fmt', 'yuv420p', '-tune', 'animation', out]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for f in range(nframes):
        t = f / FPS
        c.identity_matrix()
        c.set_dash([])
        shot.render_frame(c, t)
        surf.flush()
        p.stdin.write(bytes(surf.get_data()))
    p.stdin.close()
    p.wait()
    with open(os.path.join(BUILD, 'shots', f'{sid}.json'), 'w') as f:
        json.dump(signature(shot), f)
    return sid, nframes


def signature(shot):
    """What a rendered shot depends on: its frame count, plus any timing that
    changes its content (linked game slices, the 'perfect' moment in S1e)."""
    return [int(round(shot.dur * FPS)), getattr(shot, 'sig', None)]


def changed(shots):
    out = []
    for s in shots:
        mp4 = os.path.join(BUILD, 'shots', f'{s.sid}.mp4')
        meta = os.path.join(BUILD, 'shots', f'{s.sid}.json')
        if not (os.path.exists(mp4) and os.path.exists(meta)):
            out.append(s.sid)
            continue
        try:
            old = json.load(open(meta))
        except Exception:
            old = None
        if old != json.loads(json.dumps(signature(s))):
            out.append(s.sid)
    return out


def stills():
    d = os.path.join(BUILD, 'stills')
    os.makedirs(d, exist_ok=True)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    c = cairo.Context(surf)
    paths = []
    for s in scenes.build():
        for frac in (0.5, 0.85):
            c.identity_matrix()
            c.set_dash([])
            s.render_frame(c, s.dur * frac)
            p = os.path.join(d, f'{s.sid}_{int(frac * 100)}.png')
            surf.write_to_png(p)
            paths.append(p)
    print('wrote', len(paths), 'stills to', d)


# ---------------------------------------------------------------- audio

# Which click to use: any key of clicks.OPTIONS. A project can override it by
# setting CLICK_STYLE in its scenes module.
CLICK_STYLE = 'G_muted_click'


def click_sample(rng, pitch=1.0):
    return clicks.OPTIONS[getattr(scenes, 'CLICK_STYLE', CLICK_STYLE)](pitch, rng)


def build_clicks(shots, total):
    rng = np.random.default_rng(7)
    out = np.zeros(int(SR * (total + 1)))
    base = 0.0
    last = -1.0
    level = 10 ** (-16 / 20)
    for s in shots:
        for ck in sorted(s.clicks):
            t, g = ck[0], ck[1]
            pitch = ck[2] if len(ck) > 2 else 1.0
            at = base + t
            if at - last < 0.03:
                continue
            last = at
            smp = click_sample(rng, pitch) * level * g
            i = int(at * SR)
            out[i:i + len(smp)] += smp[:max(0, len(out) - i)]
        base += round(s.dur * FPS) / FPS
    out = np.clip(out, -1, 1)
    path = os.path.join(BUILD, 'clicks.wav')
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((out * 32767).astype(np.int16).tobytes())
    return path


def clip_entries(s):
    """A shot's clip_audio as (shot time, absolute clip path, clip time, length, gain dB, speed,
    fade). An entry may give its own fade in/out length as a 7th field (a cut placed in a gap
    in speech wants a short one); without it the fade is min(0.8 s, a quarter of the length)."""
    out = []
    for e in getattr(s, 'clip_audio', None) or []:
        t0, clip, ct, length = e[:4]
        gain = e[4] if len(e) > 4 and e[4] is not None else 0.0
        speed = e[5] if len(e) > 5 else 1.0
        fade = float(e[6]) if len(e) > 6 and e[6] is not None else None
        clip = clip if os.path.isabs(clip) else os.path.join(VIDEO, clip)
        out.append((float(t0), clip, float(ct), float(length), float(gain), float(speed), fade))
    return out


def build_clip_stems(shots):
    """build/clip/<sid>.wav for every shot that plays the sound of its source
    clips (shots list them in `clip_audio`): 48 kHz stereo, exactly the shot's
    length, at the gains the shot asks for. The studio's per-shot clip level is
    applied later, in the mix and the preview, so it never needs a re-render."""
    d = os.path.join(BUILD, 'clip')
    os.makedirs(d, exist_ok=True)
    made = 0
    for s in shots:
        ents = clip_entries(s)
        wav, meta = os.path.join(d, f'{s.sid}.wav'), os.path.join(d, f'{s.sid}.json')
        if not ents:
            for f in (wav, meta):
                if os.path.exists(f):
                    os.remove(f)
            continue
        dur = round(s.dur * FPS) / FPS
        sig = [dur, [list(e) + [os.path.getmtime(e[1]) if os.path.exists(e[1]) else 0] for e in ents]]
        if os.path.exists(wav) and os.path.exists(meta):
            try:
                if json.load(open(meta)) == json.loads(json.dumps(sig)):
                    continue
            except Exception:
                pass
        inputs, filters = [], []
        for k, (t0, clip, ct, length, gain, speed, fade) in enumerate(ents):
            out_len = max(0.05, min(length / speed, dur - t0))
            fade = min(fade, out_len / 2) if fade is not None else min(0.8, out_len / 4)
            tempo = ''
            sp = speed
            while abs(sp - 1) > 1e-3:              # atempo takes 0.5..2 per stage
                st = min(2.0, max(0.5, sp))
                tempo += f'atempo={st:.4f},'
                sp /= st
            inputs += ['-ss', f'{ct:.3f}', '-t', f'{length:.3f}', '-i', clip]
            ms = int(t0 * 1000)
            filters.append(f'[{k}:a]aresample={SR},aformat=channel_layouts=stereo,{tempo}'
                           f'volume={gain}dB,atrim=0:{out_len:.3f},'
                           f'afade=t=in:d={fade:.3f},afade=t=out:st={out_len - fade:.3f}:d={fade:.3f},'
                           f'adelay={ms}|{ms}[a{k}]')
        n = len(filters)
        graph = ';'.join(filters) + ';' + ''.join(f'[a{k}]' for k in range(n)) + \
            f'amix=inputs={n}:normalize=0,apad=whole_dur={dur:.3f}[out]'
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', *inputs, '-filter_complex', graph,
                        '-map', '[out]', '-t', f'{dur:.3f}', '-ar', str(SR), '-ac', '2', wav], check=True)
        json.dump(sig, open(meta, 'w'))
        made += 1
    if made:
        print(f'clip audio: {made} shot stem(s) rebuilt', flush=True)


def read_wav(path):
    """(float array [n, channels], sample rate)."""
    with wave.open(path) as w:
        ch, sr = w.getnchannels(), w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float64) / 32768
    return x.reshape(-1, ch), sr


def write_wav(path, x):
    """Write float audio ([n] mono or [n, 2] stereo) as 16-bit at SR."""
    x = np.clip(x, -1, 1)
    with wave.open(path, 'wb') as w:
        w.setnchannels(1 if x.ndim == 1 else x.shape[1])
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype(np.int16).tobytes())


def assemble(shots):
    lst = os.path.join(BUILD, 'shots.txt')
    with open(lst, 'w') as f:
        for s in shots:
            f.write(f"file 'shots/{s.sid}.mp4'\n")
    silent = os.path.join(BUILD, 'video_silent.mp4')
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lst,
                    '-c', 'copy', silent], check=True)
    total = sum(round(s.dur * FPS) / FPS for s in shots)
    clicks = build_clicks(shots, total)
    build_clip_stems(shots)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', silent, '-i', clicks, '-c:v', 'copy',
                    '-c:a', 'aac', '-b:a', '192k', '-shortest', os.path.join(BUILD, 'with_clicks.mp4')], check=True)
    with open(os.path.join(BUILD, 'timeline.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['shot', 'start', 'end', 'duration'])
        base = 0.0
        for s in shots:
            d = round(s.dur * FPS) / FPS
            w.writerow([s.sid, f'{base:.2f}', f'{base + d:.2f}', f'{d:.2f}'])
            base += d
    m, sec = divmod(total, 60)
    print(f'assembled {len(shots)} shots, {int(m)}:{sec:04.1f}')


# ---------------------------------------------------------------- voiceover

def voice_dir():
    return os.path.join(VIDEO, 'voice')


def voice_state():
    from .voicestate import VoiceState
    return VoiceState(VIDEO).read()


def take_span(tk):
    """(start, end) of the part of a take that's used, in seconds. Takes are
    never cut: a trim is just these two points."""
    st, en = tk.get('trim') or (0.0, tk['dur'])
    return max(0.0, st), min(tk['dur'], en)


def active_take(sid, st=None):
    """A shot's chosen take as a dict (path, start, end, seconds used, gap,
    fixed length or None), or None if it has no take."""
    from . import audio
    st = st or voice_state()
    sh = st['shots'].get(sid) or {}
    tid = sh.get('active')
    m = audio.settings(st)
    for tk in sh.get('takes', []):
        if tk['id'] == tid:
            a, b = take_span(tk)
            path = os.path.join(voice_dir(), 'takes', sid, tk['file'])
            mastered = m['enabled'] and audio.is_fresh(VIDEO, sid, tk, audio.settings_key(m))
            if mastered:
                path = audio.mastered_path(VIDEO, sid, tk)
            return {'path': path, 'mastered': mastered, 'start': a, 'end': b, 'dur': b - a,
                    'gap': sh.get('gap', default_gap(sid)), 'length': sh.get('length'),
                    'gain_db': float(sh.get('gain_db') or 0)}
    return None


def default_gap(sid):
    return getattr(scenes, 'VOICE_GAP_DEFAULTS', {}).get(sid, getattr(scenes, 'VOICE_GAP', 1.0))


def apply_voice():
    """Write timings.json from the studio's state. A shot with a fixed length
    uses it (it may be shorter than its take: the narration then runs on over
    the next shot). Otherwise a shot with a take lasts take + gap, and one with
    neither keeps its scripted length. A project can add extra keys through
    scenes.voice_timing_extras(sid, take_seconds, gap)."""
    st = voice_state()
    timings = {'_note': 'written by the voiceover studio from voice/state.json'}
    hook = getattr(scenes, 'voice_timing_extras', None)
    for sid, sh in st['shots'].items():
        tk = active_take(sid, st)
        if sh.get('length'):
            timings[sid] = round(float(sh['length']), 3)
        elif tk:
            timings[sid] = round(tk['dur'] + tk['gap'], 3)
        if tk and hook:
            timings.update(hook(sid, tk['dur'], tk['gap']) or {})
    with open(os.path.join(VIDEO, 'timings.json'), 'w') as f:
        json.dump(timings, f, indent=1)
    importlib.reload(scenes)
    return timings


def clip_db(sid, st):
    """The studio's per-shot level for a shot's clip audio (dB; -60 or below is muted)."""
    v = (st['shots'].get(sid) or {}).get('clip_db')
    return 0.0 if v is None else float(v)


def mixdown(shots):
    """The audio stems and the mix:
    build/narration.wav   each take at its shot's start, at the shot's voice level
    build/clip_audio.wav  each shot's clip stem at the shot's clip level
    build/final_mix.mp4   video + narration + clicks + clip audio (always written,
                          so the editor and recorder have the latest sound)"""
    st = voice_state()
    total = sum(round(s.dur * FPS) / FPS for s in shots)
    n_s = int(SR * (total + 1))
    narr = np.zeros(n_s)
    clip = np.zeros((n_s, 2))
    base, n, nc = 0.0, 0, 0
    for s in shots:
        tk = active_take(s.sid, st)
        if tk and os.path.exists(tk['path']):
            x, sr = read_wav(tk['path'])
            x = x.mean(1)[int(tk['start'] * sr):int(tk['end'] * sr)] * 10 ** (tk['gain_db'] / 20)
            # short fades so trimmed edges never click
            f = min(len(x) // 2, int(0.008 * SR))
            if f:
                x[:f] *= np.linspace(0, 1, f)
                x[-f:] *= np.linspace(1, 0, f)
            i = int(base * SR)
            narr[i:i + len(x)] += x[:max(0, n_s - i)]
            n += 1
        cw = os.path.join(BUILD, 'clip', f'{s.sid}.wav')
        g = clip_db(s.sid, st)
        if os.path.exists(cw) and g > -60:
            x, _ = read_wav(cw)
            if x.shape[1] == 1:
                x = np.repeat(x, 2, 1)
            i = int(base * SR)
            clip[i:i + len(x)] += x[:max(0, n_s - i)] * 10 ** (g / 20)
            nc += 1
        base += round(s.dur * FPS) / FPS
    npath, cpath = os.path.join(BUILD, 'narration.wav'), os.path.join(BUILD, 'clip_audio.wav')
    for p, has, x in ((npath, n, narr), (cpath, nc, clip)):
        if has:
            write_wav(p, x)
        elif os.path.exists(p):
            os.remove(p)                   # don't leave a stale stem behind
    ck, _ = read_wav(os.path.join(BUILD, 'clicks.wav'))
    mix = clip + narr[:, None]
    m = min(len(mix), len(ck))
    mix[:m] += ck[:m, :1]
    mpath = os.path.join(BUILD, 'mix.wav')
    write_wav(mpath, mix)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', os.path.join(BUILD, 'video_silent.mp4'),
                    '-i', mpath, '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '256k',
                    '-shortest', os.path.join(BUILD, 'final_mix.mp4')], check=True)
    os.remove(mpath)
    mm = sum(1 for s in shots if (active_take(s.sid, st) or {}).get('mastered'))
    print(f'mixed narration from {n} takes ({mm} mastered) and clip audio from {nc} shots into final_mix.mp4', flush=True)


def plan(shots):
    """Shot list as JSON, for the studio."""
    print(json.dumps([{'sid': s.sid, 'dur': round(s.dur, 3), 'gap': default_gap(s.sid),
                       'scripted': round(SCRIPTED.get(s.sid, s.dur), 3),
                       'clip': bool(getattr(s, 'clip_audio', None))} for s in shots]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video', help='project folder, e.g. projects/hex')
    ap.add_argument('shots', nargs='*')
    ap.add_argument('--stills', action='store_true')
    ap.add_argument('--assemble', action='store_true')
    ap.add_argument('--changed', action='store_true', help='only shots whose timing changed since they were rendered')
    ap.add_argument('--voice', action='store_true', help='set shot lengths from recorded takes, render what changed, mix narration')
    ap.add_argument('--plan', action='store_true', help='print the shot list and lengths as JSON')
    ap.add_argument('--mix', action='store_true', help='only rebuild the audio (clip stems, narration, final mix)')
    ap.add_argument('-j', '--jobs', type=int, default=None,
                    help='parallel workers (default: one per core, capped by free memory)')
    a = ap.parse_args()
    load_video(a.video)
    os.makedirs(BUILD, exist_ok=True)
    if a.stills:
        stills()
        return
    if a.voice:
        from . import audio
        if audio.settings(voice_state())['enabled']:
            audio.master_project(VIDEO, log=lambda s: print(s, flush=True))
        apply_voice()
        a.changed = True
    if a.plan:
        # lengths the script alone would give, ignoring recorded takes. Projects
        # skip timings.json in durations() while VIDKIT_SCRIPT_ONLY is set.
        global SCRIPTED
        os.environ['VIDKIT_SCRIPT_ONLY'] = '1'
        try:
            SCRIPTED = {s.sid: s.dur for s in scenes.build()}
        finally:
            del os.environ['VIDKIT_SCRIPT_ONLY']
    shots = scenes.build()
    if a.plan:
        plan(shots)
        return
    if a.mix:
        build_clip_stems(shots)
        mixdown(shots)
        print('done', flush=True)
        return
    if not a.assemble:
        todo = a.shots or (changed(shots) if a.changed else [s.sid for s in shots])
        jobs = a.jobs or default_jobs()
        print(f'rendering {len(todo)} shots: {" ".join(todo)} ({jobs} workers)', flush=True)
        # longest first keeps the workers busy
        durs = {s.sid: s.dur for s in shots}
        todo.sort(key=lambda sid: -durs[sid])
        # a fresh worker per shot: footage decoders (project Clip objects) are
        # never closed, and a long-lived worker piles them up until memory runs out
        with Pool(jobs, initializer=load_video, initargs=(VIDEO,), maxtasksperchild=1) as pool:
            for sid, n in pool.imap_unordered(render_shot, todo):
                print(f'  {sid}: {n} frames', flush=True)
    missing = [s.sid for s in shots if not os.path.exists(os.path.join(BUILD, 'shots', f'{s.sid}.mp4'))]
    if missing:
        print('not rendered yet:', ' '.join(missing))
        return
    assemble(shots)
    mixdown(shots)
    print('done', flush=True)


if __name__ == '__main__':
    main()
