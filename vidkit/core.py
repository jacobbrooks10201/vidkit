"""Core drawing + animation helpers shared by every scene."""
import math
import random
import cairo

W, H = 1920, 1080
FPS = 30

BLACK = (0, 0, 0)


def hexcol(s, a=1.0):
    s = s.lstrip('#')
    return tuple(int(s[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (a,)




# ---------------------------------------------------------------- easing

def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def lerp(a, b, t):
    return a + (b - a) * t


def prog(t, a, b):
    """0..1 progress of t through the window [a, b]."""
    if b <= a:
        return 1.0 if t >= b else 0.0
    return clamp((t - a) / (b - a))


def ease(x):
    x = clamp(x)
    return x * x * (3 - 2 * x)


def ease_out(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def ease_in_out(x):
    x = clamp(x)
    return 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def fade_window(t, a, b, fin=0.5, fout=0.5):
    """Opacity that fades in at a and out at b."""
    if t < a or t > b:
        return 0.0
    return ease(prog(t, a, a + fin)) * (1 - ease(prog(t, b - fout, b)))


def mix(c1, c2, t):
    return tuple(lerp(x, y, t) for x, y in zip(c1, c2))


def with_alpha(col, a):
    return col[:3] + (col[3] * a if len(col) > 3 else a,)


def src(c, col, a=1.0):
    if len(col) == 4:
        c.set_source_rgba(col[0], col[1], col[2], col[3] * a)
    else:
        c.set_source_rgba(col[0], col[1], col[2], a)


# ---------------------------------------------------------------- shapes / text

def frame(c, x, y, w, h, alpha=1.0, col=(0.82, 0.82, 0.8)):
    if alpha <= 0:
        return
    src(c, col, 0.9 * alpha)
    c.set_line_width(1.5)
    c.rectangle(x + 0.5, y + 0.5, w, h)
    c.stroke()


def frame_centered(c, w, h, alpha=1.0, cx=W / 2, cy=H / 2):
    frame(c, cx - w / 2, cy - h / 2, w, h, alpha)


FONT_SANS = 'Inter Light'
FONT_SERIF = 'C059'
FONT_SYM = 'DejaVu Sans'


def text(c, s, x, y, size=28, col=(0.9, 0.9, 0.88, 1), alpha=1.0, align='center',
         font=FONT_SANS, bold=False, italic=False, spacing=0.0):
    """Draw text with its baseline at y. align: left/center/right."""
    if alpha <= 0 or not s:
        return 0
    c.select_font_face(font, cairo.FONT_SLANT_ITALIC if italic else cairo.FONT_SLANT_NORMAL,
                       cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    c.set_font_size(size)
    if spacing:
        widths = [c.text_extents(ch).x_advance for ch in s]
        tw = sum(widths) + spacing * (len(s) - 1)
    else:
        tw = c.text_extents(s).x_advance
    x0 = x - tw / 2 if align == 'center' else x - tw if align == 'right' else x
    src(c, col, alpha)
    if spacing:
        xx = x0
        for ch, w_ in zip(s, widths):
            c.move_to(xx, y)
            c.show_text(ch)
            xx += w_ + spacing
    else:
        c.move_to(x0, y)
        c.show_text(s)
    return tw


def text_width(c, s, size, font=FONT_SANS, bold=False):
    c.select_font_face(font, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    c.set_font_size(size)
    return c.text_extents(s).x_advance


def typed(s, p):
    """Prefix of s revealed at progress p."""
    n = int(round(len(s) * clamp(p)))
    return s[:n]


def dashed(c, on=6, off=6):
    c.set_dash([on, off])


def undash(c):
    c.set_dash([])


def starfield(c, t, seed=7, n=900, alpha=1.0, drift=4.0):
    rnd = random.Random(seed)
    for _ in range(n):
        x = rnd.random() * W
        y = rnd.random() * H
        r = rnd.random() ** 3 * 1.6 + 0.35
        tw = 0.55 + 0.45 * math.sin(t * (0.5 + rnd.random()) + rnd.random() * 6.28)
        b = (0.25 + rnd.random() * 0.75) * tw * alpha
        c.set_source_rgba(0.92, 0.92, 0.95, b)
        c.arc((x + t * drift * r) % W, y, r, 0, 2 * math.pi)
        c.fill()


# ---------------------------------------------------------------- shots

class Shot:
    """One continuous piece of picture.

    Subclasses implement draw(c, t). `clicks` holds (time, gain) pairs that the
    renderer turns into the separate click track.
    Clicks are (time, gain, pitch).
    """
    fade_in = 0.6
    fade_out = 0.6

    def __init__(self, sid, dur):
        self.sid = sid
        self.dur = dur
        self.clicks = []

    def click(self, t, gain=1.0, pitch=1.0):
        if 0 <= t <= self.dur:
            self.clicks.append((t, gain, pitch))

    def draw(self, c, t):
        raise NotImplementedError

    def render_frame(self, c, t):
        c.set_source_rgb(0, 0, 0)
        c.paint()
        c.save()
        self.draw(c, t)
        c.restore()
        a = 1.0
        if self.fade_in:
            a = min(a, ease(t / self.fade_in))
        if self.fade_out:
            a = min(a, ease((self.dur - t) / self.fade_out))
        if a < 1:
            c.set_source_rgba(0, 0, 0, 1 - a)
            c.paint()


class FnShot(Shot):
    def __init__(self, sid, dur, fn, setup=None):
        super().__init__(sid, dur)
        self.fn = fn
        if setup:
            setup(self)

    def draw(self, c, t):
        self.fn(self, c, t)
