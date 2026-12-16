"""Candidate click sounds. Each function returns a mono float array at SR,
normalised to peak 1.0. `pitch` scales the frequencies (one side clicks ~4%
higher than the other); `rng` adds tiny per-click variation."""
import numpy as np

SR = 48000


def _t(dur):
    n = int(SR * dur)
    return np.arange(n) / SR


def _attack(s, ms=0.6):
    n = max(2, int(SR * ms / 1000))
    s[:n] *= np.sin(np.linspace(0, np.pi / 2, n)) ** 2
    return s


def _lowpass(s, cutoff):
    """One-pole low-pass, applied forwards and backwards (no phase shift)."""
    a = np.exp(-2 * np.pi * cutoff / SR)
    for _ in range(2):
        y = np.empty_like(s)
        acc = 0.0
        for i, x in enumerate(s):
            acc = (1 - a) * x + a * acc
            y[i] = acc
        s = y[::-1]
    return s


def _norm(s):
    s = s - np.mean(s)
    return s / (np.max(np.abs(s)) or 1)


def _jit(rng, amt=0.01):
    return rng.uniform(1 - amt, 1 + amt) if rng is not None else 1.0


# ---------------------------------------------------------------- options

def soft_tick(pitch=1.0, rng=None):
    """A single pure tick: one sine, very short, gentle attack."""
    t = _t(0.03)
    f = 2900 * pitch * _jit(rng)
    s = np.sin(2 * np.pi * f * t) * np.exp(-t / 0.0045)
    return _norm(_attack(s, 0.4))


def marble_drop(pitch=1.0, rng=None):
    """Marble landing on a hard board: a clean high tick over a soft low knock."""
    t = _t(0.04)
    f = 3300 * pitch * _jit(rng)
    tick = np.sin(2 * np.pi * f * t) * np.exp(-t / 0.0035)
    knock = 0.35 * np.sin(2 * np.pi * 520 * pitch * t) * np.exp(-t / 0.006)
    return _norm(_attack(tick + knock, 0.3))


def glass_bead(pitch=1.0, rng=None):
    """Two glassy partials an octave-and-a-bit apart, very short."""
    t = _t(0.04)
    f = 2400 * pitch * _jit(rng)
    s = (np.sin(2 * np.pi * f * t) * np.exp(-t / 0.006)
         + 0.25 * np.sin(2 * np.pi * f * 2.0 * t) * np.exp(-t / 0.003))
    return _norm(_attack(s, 0.5))


def wood_tock(pitch=1.0, rng=None):
    """Hollow wooden 'tock', lower and rounder."""
    t = _t(0.05)
    f = 1150 * pitch * _jit(rng)
    s = (np.sin(2 * np.pi * f * t) * np.exp(-t / 0.008)
         + 0.4 * np.sin(2 * np.pi * f * 1.58 * t) * np.exp(-t / 0.005))
    return _norm(_attack(s, 0.8))


def go_stone(pitch=1.0, rng=None):
    """Stone placed on a board: a soft filtered snap with a short body."""
    t = _t(0.04)
    r = rng if rng is not None else np.random.default_rng(0)
    snap = r.normal(0, 1, len(t)) * np.exp(-t / 0.0012)
    snap = _lowpass(snap, 5000)
    body = 0.6 * np.sin(2 * np.pi * 1900 * pitch * _jit(rng) * t) * np.exp(-t / 0.005)
    return _norm(_attack(snap * 2.5 + body, 0.3))


def droplet(pitch=1.0, rng=None):
    """A tiny 'plip': sine with a fast downward pitch glide."""
    t = _t(0.03)
    f0 = 2600 * pitch * _jit(rng)
    f = f0 * (0.62 + 0.38 * np.exp(-t / 0.004))
    ph = 2 * np.pi * np.cumsum(f) / SR
    s = np.sin(ph) * np.exp(-t / 0.006)
    return _norm(_attack(s, 0.5))


def muted_click(pitch=1.0, rng=None):
    """Very short, mostly-transient click, low-passed so it isn't sharp."""
    t = _t(0.02)
    f = 3800 * pitch * _jit(rng)
    s = np.sin(2 * np.pi * f * t) * np.exp(-t / 0.0018)
    s = _lowpass(s, 4500)
    return _norm(_attack(s, 0.2))


def marble_bounce(pitch=1.0, rng=None):
    """marble_drop with one faint, quick second bounce."""
    a = marble_drop(pitch, rng)
    out = np.zeros(int(SR * 0.07))
    out[:len(a)] += a
    d = int(SR * 0.022 * _jit(rng, 0.05))
    b = marble_drop(pitch * 1.01, rng) * 0.18
    out[d:d + len(b)] += b[:len(out) - d]
    return _norm(out)


def current(pitch=1.0, rng=None):
    """The previous version (for comparison)."""
    n = int(SR * 0.09)
    t = np.arange(n) / SR
    r = rng if rng is not None else np.random.default_rng(0)
    f0 = 2450 * pitch * _jit(r, 0.015)

    def tick(t, amp, decay):
        tt = np.clip(t, 0, None)
        on = (t >= 0).astype(float)
        body = (np.sin(2 * np.pi * f0 * tt) * np.exp(-tt / decay)
                + 0.45 * np.sin(2 * np.pi * f0 * 2.76 * tt) * np.exp(-tt / (decay * 0.5))
                + 0.18 * np.sin(2 * np.pi * f0 * 5.40 * tt) * np.exp(-tt / (decay * 0.25)))
        return amp * on * body

    s = tick(t, 1.0, 0.016) + tick(t - 0.034, 0.22, 0.009)
    s += r.normal(0, 1, n) * np.exp(-t / 0.0007) * 0.25
    return _norm(s)


OPTIONS = {
    'A_soft_tick': soft_tick,
    'B_marble_drop': marble_drop,
    'C_glass_bead': glass_bead,
    'D_wood_tock': wood_tock,
    'E_go_stone': go_stone,
    'F_droplet': droplet,
    'G_muted_click': muted_click,
    'H_marble_bounce': marble_bounce,
    'Z_previous': current,
}
