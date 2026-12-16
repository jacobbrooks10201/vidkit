"""Narration mastering: noise removal, tone and dynamics, loudness.

    python -m vidkit.audio projects/<name>            # master the active take of every shot
    python -m vidkit.audio projects/<name> --all      # every take
    python -m vidkit.audio projects/<name> --force    # redo even if up to date

Each take keeps its raw recording. Mastering writes a copy to
voice/mastered/<shot>/<take>.wav that is sample-aligned with the raw take, so
trims and timing are unaffected. Settings live in voice/state.json under
"master"; a take is up to date when its mastered copy was made with the current
settings.

Engines, best first:
  deepfilter  DeepFilterNet 3 (neural speech enhancement, local). Needs the
              optional install described in the README (.venv-deepfilter).
  rnnoise     RNNoise via ffmpeg's arnndn filter (small neural model, fetched
              once into ~/.cache/vidkit).
  filters     no neural network: FFT denoise with a noise profile learned from
              the take's quietest moment, plus a soft expander.
After denoising, every engine gets the same chain: rumble filter, voice EQ,
de-esser, gentle compression, then gain to the loudness target with a
true-peak limiter.

Voice profile ("tune to my voice", on by default): learned once from the
project's takes and stored under master.profile. The rumble filter is set
just below the lowest pitch of your voice. The EQ moves your mic's tonal balance
halfway toward the long-term average speech spectrum, capped at -4/+3 dB per
third-octave band, so the mic's character stays but its excesses (a condenser's
proximity boom, a bright capsule's presence peak) are tamed. Every take gets the
same profile, so all shots sound alike. Re-learn it after changing the mic,
its placement or the room:
    python -m vidkit.audio projects/<name> --learn
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave

import numpy as np

from .voicestate import VoiceState

CHAIN_VERSION = 2
SR = 48000
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RNNOISE_URL = 'https://raw.githubusercontent.com/GregorR/rnnoise-models/master/somnolent-hogwash-2018-09-01/sh.rnnn'
DEFAULTS = {'enabled': False, 'engine': 'auto', 'strength': 'gentle', 'target': -16.0, 'voice_match': True}
DYNAMICS = 'deesser=i=0.35,acompressor=threshold=-26dB:ratio=2.5:attack=8:release=120:makeup=2'
# Long-term average speech spectrum (Byrne et al. 1994), third-octave band levels in dB
LTASS = {63: 38.6, 80: 43.5, 100: 54.4, 125: 57.7, 160: 56.8, 200: 60.2, 250: 60.3, 315: 59.0, 400: 62.1,
         500: 62.1, 630: 60.5, 800: 56.8, 1000: 53.7, 1250: 53.0, 1600: 52.0, 2000: 48.7, 2500: 48.1,
         3150: 46.8, 4000: 45.6, 5000: 44.5, 6300: 44.3, 8000: 43.7, 10000: 43.4, 12500: 41.3, 16000: 40.7}
MID = (400, 500, 630, 800, 1000)   # bands the comparison is anchored on


# ---------------------------------------------------------------- engines

def deepfilter_bin():
    p = os.environ.get('VIDKIT_DEEPFILTER') or os.path.join(REPO, '.venv-deepfilter', 'bin', 'deepFilter')
    return p if os.path.exists(p) else shutil.which('deepFilter')


def rnnoise_model(fetch=True):
    p = os.path.join(os.path.expanduser('~/.cache/vidkit'), 'sh.rnnn')
    if not os.path.exists(p) and fetch:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        urllib.request.urlretrieve(RNNOISE_URL, p + '.part')
        os.replace(p + '.part', p)
    return p if os.path.exists(p) else None


def engines():
    """[(name, label, available)] for the studio."""
    return [('deepfilter', 'DeepFilterNet (best, neural)', bool(deepfilter_bin())),
            ('rnnoise', 'RNNoise (small neural model)', True),
            ('filters', 'Filters only (no neural network)', True)]


def resolve(engine):
    if engine in (None, 'auto'):
        return 'deepfilter' if deepfilter_bin() else 'rnnoise'
    if engine == 'deepfilter' and not deepfilter_bin():
        return 'rnnoise'
    return engine


def settings(st):
    m = dict(DEFAULTS)
    m.update(st.get('master') or {})
    return m


def settings_key(m):
    """Fingerprint of everything that changes a mastered take."""
    k = {'engine': resolve(m['engine']), 'strength': m['strength'], 'target': round(float(m['target']), 2),
         'chain': CHAIN_VERSION}
    if m.get('voice_match') and m.get('profile'):
        k['profile'] = {'hp': m['profile']['hp'], 'eq': m['profile']['eq']}
    return hashlib.sha1(json.dumps(k, sort_keys=True).encode()).hexdigest()[:10]


# ---------------------------------------------------------------- audio helpers

def load(path):
    with wave.open(path) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float64) / 32768
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels()).mean(1)
        return x, w.getframerate()


def save(path, x, sr=SR):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path + '.part', 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
    os.replace(path + '.part', path)


def ff(*args):
    r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-800:])


def loudness(path, start=None, end=None):
    """Integrated loudness (LUFS) of a file, optionally of one stretch."""
    af = 'ebur128'
    if start is not None:
        af = f'atrim={start:.3f}:{end:.3f},asetpts=PTS-STARTPTS,' + af
    r = subprocess.run(['ffmpeg', '-hide_banner', '-i', path, '-af', af, '-f', 'null', '-'],
                       capture_output=True, text=True)
    vals = [l for l in r.stderr.splitlines() if l.strip().startswith('I:')]
    return float(vals[-1].split()[1]) if vals else None


def align(y, ref, max_lag=4800):
    """Shift y so it lines up with ref (some denoisers add a fixed delay)."""
    n = min(len(ref), len(y))
    a = ref[:n] - ref[:n].mean()
    b = y[:n] - y[:n].mean()
    m = 1 << int(np.ceil(np.log2(2 * n)))
    c = np.fft.irfft(np.fft.rfft(b, m) * np.conj(np.fft.rfft(a, m)), m)
    c = np.concatenate([c[-max_lag:], c[:max_lag + 1]])
    lag = int(np.argmax(c)) - max_lag
    if lag > 0:
        y = np.concatenate([y[lag:], np.zeros(lag)])
    elif lag < 0:
        y = np.concatenate([np.zeros(-lag), y[:lag]])
    out = np.zeros(len(ref))
    out[:min(len(ref), len(y))] = y[:len(ref)]
    return out, lag


def quietest(x, sr, win=0.4):
    n = int(sr * win)
    hop = int(sr * 0.05)
    if len(x) <= n:
        return 0.0, len(x) / sr
    i = min(range(0, len(x) - n, hop), key=lambda k: float(np.mean(x[k:k + n] ** 2)))
    return i / sr, (i + n) / sr


# ---------------------------------------------------------------- the chain

def denoise(engine, strength, jobs, tmp):
    """jobs: [(raw_path, out_path)]. Writes denoised 48 kHz mono files."""
    if engine == 'deepfilter':
        b = deepfilter_bin()
        py = os.path.join(os.path.dirname(b), 'python')
        # run the entry script with its venv's python, so a moved venv (stale shebang) still works
        cmd = ([py, b] if os.path.exists(py) else [b]) + ['-o', tmp]
        if strength == 'gentle':
            cmd += ['--atten-lim', '15']
        # one call for the whole batch: the model loads once
        links = []
        for k, (raw, _) in enumerate(jobs):
            p = os.path.join(tmp, f'in{k:04d}.wav')
            ff('-i', raw, '-ac', '1', '-ar', str(SR), p)
            links.append(p)
        r = subprocess.run(cmd + links, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError('DeepFilterNet failed: ' + r.stderr[-800:])
        for k, (_, out) in enumerate(jobs):
            ff('-i', os.path.join(tmp, f'in{k:04d}_DeepFilterNet3.wav'), '-ac', '1', '-ar', str(SR), out)
    elif engine == 'rnnoise':
        model = rnnoise_model()
        mix = 0.85 if strength == 'full' else 0.6
        for raw, out in jobs:
            ff('-i', raw, '-af', f'arnndn=m={model}:mix={mix}', '-ac', '1', '-ar', str(SR), out)
    else:
        nr = 24 if strength == 'full' else 14
        for raw, out in jobs:
            x, sr = load(raw)
            a, b = quietest(x, sr)
            ff('-i', raw, '-af', f"asendcmd=c='{a:.2f} afftdn@n sn start; {b:.2f} afftdn@n sn stop',"
               f"afftdn@n=nr={nr}:nf=-60:tn=1,agate=threshold=0.012:ratio=2:range=0.18:attack=5:release=180:knee=4",
               '-ac', '1', '-ar', str(SR), out)


def tone_chain(profile=None):
    """The ffmpeg filter chain after denoising. Without a profile: a fixed 75 Hz rumble filter."""
    if not profile:
        return 'highpass=f=75:poles=2,' + DYNAMICS
    hp = profile['hp']
    f = [f'highpass=f={hp}:poles=2', f'highpass=f={hp}:poles=2']   # 24 dB/octave below the voice
    if any(abs(v) >= 0.25 for v in profile['eq'].values()):
        # entries are interpolated on a log-frequency axis, flat at both ends
        full = sorted({**{int(k): float(v) for k, v in profile['eq'].items()}, 20: 0.0, 23000: 0.0}.items())
        f.append("firequalizer=gain='cubic_interpolate(f)':scale=linlog:zero_phase=on:gain_entry='"
                 + ';'.join(f'entry({k},{v:.2f})' for k, v in full) + "'")
    return ','.join(f + [DYNAMICS])


def finish(denoised, raw, out, target, span=None, profile=None):
    """Tone and dynamics, then gain to the loudness target (measured on the
    used part of the take) behind a limiter. Output is aligned to the raw take."""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = denoised + '.tone.wav'   # intermediates stay in the temp folder
    ff('-i', denoised, '-af', tone_chain(profile), tmp)
    lu = loudness(tmp, *(span or (None, None)))
    gain = 0.0 if lu is None or lu < -70 else target - lu
    ff('-i', tmp, '-af', f'volume={gain:.2f}dB,alimiter=limit=0.79:level=false:latency=1', '-ac', '1',
       '-ar', str(SR), tmp + '.lim.wav')
    y, _ = load(tmp + '.lim.wav')
    x, _ = load(raw)
    y, lag = align(y, x)
    save(out, y)
    for p in (tmp, tmp + '.lim.wav'):
        os.remove(p)
    return gain, lag


# ---------------------------------------------------------------- voice profile

def voice_frames(x, sr, win=0.03):
    """Frames of x that are speech (the louder half of the take)."""
    n = int(sr * win)
    fr = x[:len(x) // n * n].reshape(-1, n)
    e = 10 * np.log10((fr ** 2).mean(1) + 1e-15)
    return fr, e


def learn_profile(clips, sr=SR):
    """clips: [mono float arrays] of narration. Returns the voice profile, or None
    if there isn't enough speech to learn from (under 8 s)."""
    from scipy.signal import welch
    speech, quiet, f0 = [], [], []
    for x in clips:
        fr, e = voice_frames(x, sr)
        if len(fr) < 10:
            continue
        v = fr[e > np.percentile(e, 50)]
        speech.append(v)
        quiet.append(np.percentile(e, 10))
        lo, hi = int(sr / 400), int(sr / 55)
        for seg in v:
            seg = seg - seg.mean()
            ac = np.correlate(seg, seg, 'full')[len(seg) - 1:]
            k = lo + int(np.argmax(ac[lo:hi]))
            if ac[0] > 0 and ac[k] > 0.5 * ac[0]:
                f0.append(sr / k)
    if not speech:
        return None
    v = np.concatenate(speech)
    secs = 2 * len(v) * v.shape[1] / sr          # speech frames are about half of the narration
    if secs < 8 or len(f0) < 20:
        return None
    f, p = welch(v.ravel(), sr, nperseg=8192)
    band = {}
    for fc in LTASS:
        m = (f >= fc / 2 ** (1 / 6)) & (f < fc * 2 ** (1 / 6))
        band[fc] = 10 * np.log10(p[m].sum() + 1e-30)
    off = np.mean([band[c] for c in MID]) - np.mean([LTASS[c] for c in MID])
    dev = {fc: band[fc] - off - LTASS[fc] for fc in LTASS}
    # lowest pitches of the voice, so the rumble filter stays below them
    f0lo, f0mid = float(np.percentile(f0, 5)), float(np.percentile(f0, 50))
    hp = int(round(min(110, max(55, 0.8 * f0lo)) / 5) * 5)
    keys = list(LTASS)
    eq = {}
    for i, fc in enumerate(keys):
        nbrs = [dev[keys[j]] for j in (i - 1, i + 1) if 0 <= j < len(keys)]
        d = 0.5 * dev[fc] + 0.5 * float(np.mean(nbrs))   # smooth over neighbouring bands
        g = float(np.clip(-0.5 * d, -4.0, 3.0))           # halfway toward average speech
        if fc < hp * 1.25:
            g = 0.0          # the rumble filter handles this region
        elif fc < 1.6 * f0mid:
            g = max(g, -2.0)  # the voice's own fundamental: low voices sit above average here
        if fc >= 12500:
            g = min(g, 1.5)  # never chase air with big boosts
        eq[str(fc)] = round(g, 1)
    speech_db = float(np.mean([10 * np.log10(np.mean(s ** 2) + 1e-15) for s in speech]))
    return {'hp': hp, 'eq': eq, 'f0': [round(float(np.percentile(f0, q))) for q in (5, 50, 95)],
            'dev': {str(k): round(float(v), 1) for k, v in dev.items()},
            'snr': round(speech_db - float(np.mean(quiet)), 1), 'level': round(speech_db, 1),
            'peak': round(float(20 * np.log10(max(np.abs(x).max() for x in clips) + 1e-12)), 1),
            'secs': round(sum(len(x) for x in clips) / sr, 1), 'takes': len(clips), 'learned': time.time()}


def describe_profile(pr):
    """One line for people: what the profile does."""
    if not pr:
        return 'not learned yet'
    hz = lambda k: f'{k / 1000:g} kHz' if k >= 1000 else f'{k} Hz'
    parts = [f'rumble filter {pr["hp"]} Hz (voice down to ~{pr["f0"][0]} Hz)']
    # contiguous runs of bands moved by 1 dB or more, in one direction
    run = []
    for k, v in list(sorted(((int(k), v) for k, v in pr['eq'].items()))) + [(None, 0)]:
        if run and (k is None or abs(v) < 1 or (v > 0) != (run[0][1] > 0)):
            peak = max(run, key=lambda t: abs(t[1]))[1]
            span = hz(run[0][0]) if len(run) == 1 else f'{hz(run[0][0])}–{hz(run[-1][0])}'
            parts.append(f'{peak:+.1f} dB {span}')
            run = []
        if k is not None and abs(v) >= 1:
            run.append((k, v))
    return ', '.join(parts) + f' · from {pr["takes"]} take{"s" * (pr["takes"] != 1)}, {pr["secs"]:.0f} s'


def project_clips(proj, st, limit=40):
    """The used part of each shot's active take, for learning."""
    out = []
    for sid, sh in st['shots'].items():
        tk = next((t for t in sh.get('takes', []) if t['id'] == sh.get('active')), None)
        path = tk and os.path.join(proj, 'voice', 'takes', sid, tk['file'])
        if not tk or not os.path.exists(path):
            continue
        x, sr = load(path)
        if tk.get('trim'):
            x = x[int(tk['trim'][0] * sr):int(tk['trim'][1] * sr)]
        out.append(x)
    return out[:limit]


def learn_project(proj, log=print):
    """(Re)learn the voice profile from the project's active takes and store it."""
    vs = VoiceState(proj)
    pr = learn_profile(project_clips(proj, vs.read()))
    if pr:
        with vs.edit() as st:
            st.setdefault('master', {}).update(settings(st), profile=pr)
        log('voice profile: ' + describe_profile(pr))
    else:
        log('voice profile: not enough narration yet (needs about 8 s of speech)')
    return pr


# ---------------------------------------------------------------- projects

def mastered_path(proj, sid, take):
    return os.path.join(proj, 'voice', 'mastered', sid, take['id'] + '.wav')


def is_fresh(proj, sid, take, key):
    # loudness is measured on the trimmed part, so a changed trim needs a re-master
    return (take.get('mastered') == key and take.get('mastered_trim') == take.get('trim')
            and os.path.exists(mastered_path(proj, sid, take)))


def pending(proj, all_takes=False, force=False):
    """[(sid, take)] that need (re)mastering."""
    vs = VoiceState(proj)
    st = vs.read()
    key = settings_key(settings(st))
    out = []
    for sid, sh in st['shots'].items():
        for tk in sh.get('takes', []):
            if not all_takes and tk['id'] != sh.get('active'):
                continue
            if force or not is_fresh(proj, sid, tk, key):
                out.append((sid, tk))
    return out


def master_project(proj, all_takes=False, force=False, log=print):
    proj = os.path.abspath(proj)
    vs = VoiceState(proj)
    m = settings(vs.read())
    if m.get('voice_match') and not m.get('profile') and learn_project(proj, log):
        m = settings(vs.read())
    profile = m.get('profile') if m.get('voice_match') else None
    key, engine = settings_key(m), resolve(m['engine'])
    todo = pending(proj, all_takes, force)
    log(f'mastering {len(todo)} takes with {engine} ({m["strength"]}, {m["target"]} LUFS)')
    if not todo:
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        jobs = [(os.path.join(proj, 'voice', 'takes', sid, tk['file']), os.path.join(tmp, f'dn{k:04d}.wav'))
                for k, (sid, tk) in enumerate(todo)]
        log(f'removing noise from {len(jobs)} takes ({engine})…')
        denoise(engine, m['strength'], jobs, tmp)
        log('leveling…')
        for (sid, tk), (raw, dn) in zip(todo, jobs):
            out = mastered_path(proj, sid, tk)
            gain, lag = finish(dn, raw, out, float(m['target']), tk.get('trim'), profile)
            with vs.edit() as st:
                for t in st['shots'].get(sid, {}).get('takes', []):
                    if t['id'] == tk['id']:
                        t['mastered'] = key
                        t['mastered_trim'] = tk.get('trim')
            log(f'  {sid}/{tk["id"]}: gain {gain:+.1f} dB, aligned {lag:+d} samples')
    log('mastering done')
    return len(todo)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('video')
    ap.add_argument('--all', action='store_true', help='every take, not just the active ones')
    ap.add_argument('--force', action='store_true', help='redo takes that are already up to date')
    ap.add_argument('--learn', action='store_true', help='re-learn the voice profile from the active takes first')
    a = ap.parse_args()
    if a.learn:
        learn_project(os.path.abspath(a.video), log=lambda s: print(s, flush=True))
    master_project(a.video, a.all, a.force, log=lambda s: print(s, flush=True))


if __name__ == '__main__':
    sys.exit(main())
