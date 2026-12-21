"""Q1: how well a photo suits the e-paper, measured on the frame the badge would really get.

Every feature is computed from `frame.render_steps()`: the same crop, tone (`prepare()`) and dither the frame
uses, for the style in the config and the panel the badge asks for. Each is cheap (Pillow, no numpy) and has
its own test (tests/test_quality.py).

  spread       how far the tones reach after prepare(): 5th to 95th percentile of brightness, 0 to 1
  ink_sd       how far the dithered frame itself goes from light to dark: the standard deviation of the local
               ink density (~12 px blocks), 0 to 0.5. Dull and mostly-gray frames are low
  texture      the share of the frame that ends up as fine dither (a mix of ink and paper), and mid_gray the
               share in the middle of that (30 to 70 % ink): what reads as flat "gray" on the panel
  solid_ink    the share that's solid ink (black or red), and solid_white the share that's bare paper; dark is
               how far solid ink goes past 40 % of the frame (0 to 1): a photo that's mostly black
  sharpness    log10 of the variance of the Laplacian of the cropped photo (before prepare() sharpens it)
  structure    how well the dither keeps the photo's shapes: the correlation of the blurred dither with the
               blurred original, at a quarter of the size
  faces        how many faces Immich found; face_area their share of the frame; face_kept how much of their
               area the crop kept (1 with no faces)
  red          the share of red ink; red_solid the share of the frame in solid red areas (usable red, not
               a sprinkle of red dots)
"""
import hashlib, math
from pathlib import Path

from PIL import Image, ImageFilter, ImageStat

from . import frame

FEATURE_REV = 2                         # bump when a feature changes: every photo is scored again
INK_LO, INK_HI = 0.12, 0.88             # local ink density between these reads as dither texture,
GRAY_LO, GRAY_HI = 0.3, 0.7             # and between these as flat mid gray
DARK_FROM = 0.4                         # solid ink past this share of the frame counts as too dark
RED_SOLID = 0.6                         # local red density from here on is a red area
REDUCE = 4                              # the features look at 4x4 blocks (240x168): one block is ~1 mm on the panel

# Brightness of each pixel kind as the panel shows it (white, black, red, gray), for `structure`
_LUM = bytes([255, 0, 76, 150] + [0] * 252)
_INK = bytes([0, 255, 255, 255] + [0] * 252)            # anything but paper
_RED = bytes([0, 0, 255, 255] + [0] * 252)              # the red bit (red, and B1 gray)


def version(cfg, panel="84"):
    """Scores are kept per version: this changes with FEATURE_REV, the render code and the frame's settings."""
    src = Path(frame.__file__).read_bytes()
    style = cfg.get("style", "guide")
    knobs = (FEATURE_REV, style, panel) + ((cfg.get("red", 0.5), cfg.get("gray_level", 150)) if style == "bridge" else ())
    return f"q{FEATURE_REV}-" + hashlib.sha256(src + repr(knobs).encode()).hexdigest()[:8]


def kinds_image(kinds, lut):
    """Pixel kinds -> an L image through a byte table (for example 255 where there is ink)."""
    return Image.frombytes("L", (frame.W, frame.H), bytes(kinds).translate(lut))


def density(kinds, lut):
    """Local density (0-255) of the pixels `lut` marks, over 4x4 blocks, smoothed a block further (~12 px)."""
    return kinds_image(kinds, lut).reduce(REDUCE).filter(ImageFilter.BoxBlur(1))


def _share(img, lo=0, hi=255):
    """The share of pixels in an L image with lo <= v <= hi."""
    hist = img.histogram()
    n = sum(hist)
    return sum(hist[lo:hi + 1]) / n if n else 0.0


def percentile(hist, q):
    n, acc = sum(hist), 0
    for v, c in enumerate(hist):
        acc += c
        if acc >= q * n:
            return v
    return 255


def tonal_spread(img):
    """5th to 95th percentile of brightness, 0 to 1."""
    h = img.convert("L").histogram()
    return (percentile(h, 0.95) - percentile(h, 0.05)) / 255


def ink_cover(kinds):
    """(texture, solid_ink, solid_white): how the frame divides into dither texture, solid ink and bare paper."""
    return ink_features(kinds)[:3]


def ink_features(kinds):
    """(texture, solid_ink, solid_white, mid_gray, ink_sd) from the local ink density."""
    d = density(kinds, _INK)
    white = _share(d, 0, round(INK_LO * 255))
    ink = _share(d, round(INK_HI * 255), 255)
    mid = _share(d, math.ceil(GRAY_LO * 255), math.floor(GRAY_HI * 255))
    return 1 - white - ink, ink, white, mid, ImageStat.Stat(d).stddev[0] / 255


def dark(solid_ink):
    """0 up to DARK_FROM of the frame in solid ink, then up to 1 for all of it."""
    return max(0.0, solid_ink - DARK_FROM) / (1 - DARK_FROM)


def sharpness(img):
    """log10(1 + variance of the Laplacian) of the photo's brightness. Blurry photos are ~1, crisp ones 2.5+."""
    lap = img.convert("L").filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128))
    return math.log10(1 + ImageStat.Stat(lap).var[0])


def correlation(a, b):
    """Pearson correlation of two same-size L images (0 when either is flat)."""
    xa, xb = a.tobytes(), b.tobytes()
    n = len(xa)
    ma, mb = sum(xa) / n, sum(xb) / n
    sab = saa = sbb = 0.0
    for u, v in zip(xa, xb):
        du, dv = u - ma, v - mb
        sab += du * dv
        saa += du * du
        sbb += dv * dv
    return sab / math.sqrt(saa * sbb) if saa and sbb else 0.0


def structure(kinds, prepared):
    """How well the dither keeps the photo's shapes: both blurred to the size the eye merges the dots at
    (a 4x4 block, then a 2-block Gaussian) and correlated. 1 is perfect; low means the shapes dissolved."""
    shown = kinds_image(kinds, _LUM).reduce(REDUCE).filter(ImageFilter.GaussianBlur(2))
    photo = prepared.convert("L").reduce(REDUCE).filter(ImageFilter.GaussianBlur(2))
    return correlation(shown, photo)


def face_cover(framed):
    """(faces, face_area, face_kept) from face boxes in frame coordinates. face_kept is the share of the boxes'
    area left inside the frame by the crop (1 with no faces)."""
    full = kept = 0.0
    for x1, y1, x2, y2 in framed:
        full += max(0.0, x2 - x1) * max(0.0, y2 - y1)
        kept += max(0.0, min(x2, frame.W) - max(x1, 0)) * max(0.0, min(y2, frame.H) - max(y1, 0))
    n = len(framed)
    return n, kept / (frame.W * frame.H), (kept / full if full else 1.0)


def red_cover(kinds):
    """(red, red_solid): the share of red ink, and the share of the frame in solid red areas."""
    k = bytes(kinds)
    red = (k.count(frame.RED) + k.count(frame.GRAY)) / len(k)
    return red, _share(density(kinds, _RED), round(RED_SOLID * 255), 255)


def features(steps):
    """All the features for one rendered photo (a frame.Steps)."""
    texture, solid_ink, solid_white, mid_gray, ink_sd = ink_features(steps.kinds)
    faces, face_area, face_kept = face_cover(steps.framed)
    red, red_solid = red_cover(steps.kinds)
    return {
        "spread": round(tonal_spread(steps.prepared), 4),
        "ink_sd": round(ink_sd, 4),
        "texture": round(texture, 4),
        "mid_gray": round(mid_gray, 4),
        "solid_ink": round(solid_ink, 4),
        "solid_white": round(solid_white, 4),
        "dark": round(dark(solid_ink), 4),
        "sharpness": round(sharpness(steps.cropped), 4),
        "structure": round(structure(steps.kinds, steps.prepared), 4),
        "faces": faces,
        "face_area": round(face_area, 4),
        "face_kept": round(face_kept, 4),
        "red": round(red, 4),
        "red_solid": round(red_solid, 4),
    }


def analyse(jpeg, faces, cfg, panel="84"):
    """Render a photo the way the frame does (no names label) and measure it."""
    style = cfg.get("style", "guide")
    steps = frame.render_steps(jpeg, faces, panel, cfg.get("red", 0.5), int(cfg.get("gray_level", 150)), style)
    return features(steps)
