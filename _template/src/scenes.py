"""A minimal vidkit project: two shots.

`build()` returns the shots in order. Each shot gets its length from the
narration in SCRIPT.md (or from timings.json, which the studio writes once you
have recorded takes), and draws itself at any time t with Cairo.
"""
import json
import math
import os

from vidkit.core import W, H, FnShot, ease, prog, text, hexcol
from vidkit.studio.script import parse_script

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WPM = 140                 # reading speed used to estimate shot lengths
VOICE_GAP = 1.0           # default pause after each recorded take
INK = hexcol('eeeae0')


def durations():
    """Shot lengths: estimated from the script, overridden by timings.json."""
    d = {sid: max(3.0, len(v['text'].split()) / WPM * 60 + 1.5)
         for sid, v in parse_script(os.path.join(ROOT, 'SCRIPT.md')).items()}
    p = os.path.join(ROOT, 'timings.json')
    if os.path.exists(p) and not os.environ.get('VIDKIT_SCRIPT_ONLY'):
        d.update({k: float(v) for k, v in json.load(open(p)).items() if not k.startswith('_')})
    return d


def title(dur):
    def draw(sh, c, t):
        text(c, 'A new video', W / 2, H / 2, 64, INK, ease(prog(t, 0.3, 1.5)))
    return FnShot('S1a', dur, draw)


def dot(dur):
    def draw(sh, c, t):
        x = 200 + (W - 400) * ease(prog(t, 0.5, dur - 0.5))
        c.arc(x, H / 2, 14, 0, 2 * math.pi)
        c.set_source_rgba(*INK)
        c.fill()
    sh = FnShot('S1b', dur, draw)
    for k in range(8):
        sh.click(0.5 + k * (dur - 1) / 7)   # (time, gain, pitch)
    return sh


def build():
    d = durations()
    return [title(d['S1a']), dot(d['S1b'])]
