"""Turn a photo into the badge's native frame.

The wire format (plan D-14) is the one upstream's photo_upload app uses, and what `lib/epd.py` keeps in its
framebuffers: two 1-bit planes, black then red, each 960x672 MONO_HLSB (120 bytes per row, the most
significant bit is the leftmost pixel), bit 1 = ink. With mixed mode on a B1 panel, a pixel with both bits
set is gray (firmware/README.md, "Optional B1 gray support").
"""
import io
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

W, H = 960, 672
ROW_BYTES = W // 8                      # 120
PLANE_BYTES = ROW_BYTES * H             # 80 640
FRAME_BYTES = PLANE_BYTES * 2           # 161 280
WHITE, BLACK, RED, GRAY = 0, 1, 2, 3    # pixel kinds; (black bit, red bit) = (0,0) (1,0) (0,1) (1,1)
PANELS = ("b1", "84")

# How the inks look, for the error diffusion and for previews
RED_INK = (205, 30, 25)                 # photo_upload's estimate of the panel's red
RED_LUM = 82                            # its brightness
RED_REACH = 200                         # how far "redness" reaches in the dither's second dimension


@dataclass
class Frame:
    kinds: bytearray                    # W*H pixel kinds, row by row
    gray_level: int = 150
    face_boxes: list = field(default_factory=list)
    label: str = ""
    status_corner: str = "tr"           # where the badge should draw its battery / next-refresh label

    @property
    def mixed(self):
        """True when the frame has gray in it, so the badge must refresh it in mixed mode."""
        return GRAY in self.kinds

    def planes(self):
        return pack(self.kinds)

    def png(self):
        pal = [255, 255, 255, 0, 0, 0, *RED_INK, *(self.gray_level,) * 3]
        im = Image.frombytes("P", (W, H), bytes(self.kinds))
        im.putpalette(pal + [0] * (768 - len(pal)))
        out = io.BytesIO()
        im.save(out, "PNG", optimize=True)
        return out.getvalue()


# ----- packing -------------------------------------------------------------------------------------------
def pack(kinds):
    """Pixel kinds -> black plane + red plane, MONO_HLSB, MSB = leftmost pixel, 1 = ink."""
    if len(kinds) != W * H:
        raise ValueError(f"expected {W * H} pixels, got {len(kinds)}")
    k = bytes(kinds)
    # Pillow's mode "1" packs MSB-first, rows padded to whole bytes (960 is already a multiple of 8)
    black = Image.frombytes("L", (W, H), k.translate(_BLACK_BIT)).convert("1", dither=Image.Dither.NONE)
    red = Image.frombytes("L", (W, H), k.translate(_RED_BIT)).convert("1", dither=Image.Dither.NONE)
    out = black.tobytes() + red.tobytes()
    assert len(out) == FRAME_BYTES
    return out


_BLACK_BIT = bytes(255 if i in (BLACK, GRAY) else 0 for i in range(256))
_RED_BIT = bytes(255 if i in (RED, GRAY) else 0 for i in range(256))


def unpack(planes):
    """The inverse of pack(), for tests and previews of received frames."""
    if len(planes) != FRAME_BYTES:
        raise ValueError(f"expected {FRAME_BYTES} bytes, got {len(planes)}")
    out = bytearray(W * H)
    for plane, bit in ((planes[:PLANE_BYTES], 1), (planes[PLANE_BYTES:], 2)):
        for i, byte in enumerate(plane):
            if byte:
                base = i * 8
                for b in range(8):
                    if byte & (0x80 >> b):
                        out[base + b] |= bit
    # bits (black, red): 01 -> BLACK(1), 10 -> RED(2), 11 -> GRAY(3); matches the constants
    return out


# ----- cropping ------------------------------------------------------------------------------------------
def face_boxes(faces, size):
    """Immich's face boxes, scaled from the image it detected them on to this one: [(x1, y1, x2, y2)]."""
    iw, ih = size
    out = []
    for f in faces or []:
        fw, fh = f.get("imageWidth") or 0, f.get("imageHeight") or 0
        if not fw or not fh:
            continue
        sx, sy = iw / fw, ih / fh
        out.append((f["boundingBoxX1"] * sx, f["boundingBoxY1"] * sy, f["boundingBoxX2"] * sx, f["boundingBoxY2"] * sy))
    return out


def crop_to_fill(img, boxes=()):
    """Scale to cover 960x672 and crop, centred on the faces' bounding box if there are faces, else the centre
    (plan D-21). Returns the cropped image and the face boxes in frame coordinates."""
    iw, ih = img.size
    s = max(W / iw, H / ih)
    cw, ch = min(W / s, iw), min(H / s, ih)         # the window, in source pixels (min: float rounding)
    if boxes:
        cx = (min(b[0] for b in boxes) + max(b[2] for b in boxes)) / 2
        cy = (min(b[1] for b in boxes) + max(b[3] for b in boxes)) / 2
    else:
        cx, cy = iw / 2, ih / 2
    # max(0, ...) last: for some sizes iw - cw is -3e-14, which Pillow refuses as a box (found by Q1's scorer)
    x0 = max(0.0, min(cx - cw / 2, iw - cw))
    y0 = max(0.0, min(cy - ch / 2, ih - ch))
    out = img.resize((W, H), Image.Resampling.LANCZOS, box=(x0, y0, x0 + cw, y0 + ch))
    framed = [((b[0] - x0) * s, (b[1] - y0) * s, (b[2] - x0) * s, (b[3] - y0) * s) for b in boxes]
    return out, framed


# ----- dithering -----------------------------------------------------------------------------------------
def prepare(img):
    """Tone the photo for e-paper: stretch the contrast a little and sharpen, since dithering softens."""
    img = img.convert("RGB")
    img = ImageOps.autocontrast(img, cutoff=(0.5, 0.5), preserve_tone=True)
    return img.filter(ImageFilter.UnsharpMask(radius=1.6, percent=70, threshold=2))


def dither(img, panel="b1", red=0.5, gray_level=150):
    """Floyd-Steinberg to white/black/red, plus gray on a B1 panel. Returns W*H pixel kinds.

    Each pixel is a point (brightness, redness). Redness starts once red minus the larger of green and blue
    passes a bar that `red` lowers (the bar photo_upload's slider sets: 150 - 120*red), and ramps up from there
    (squared, so brown and orange tones just past the bar get few red dots while strong reds stay solid).
    The inks are points too, and the error is spread in both dimensions, so a warm area gets red dots in
    proportion to how red it is rather than a flat red blob, and neutral areas never turn red.
    """
    if panel not in PANELS:
        raise ValueError(f"panel must be one of {PANELS}")
    img = img.convert("RGB")
    if img.size != (W, H):
        raise ValueError(f"expected a {W}x{H} image")
    r_, g_, b_ = (c.tobytes() for c in img.split())
    lum = list(img.convert("L").tobytes())          # Pillow's ITU-R 601-2 luma, the same weights photo_upload uses

    bar = None if red <= 0 else 150 - 120 * min(red, 1)
    ramp = 50.0
    if bar is None:
        tz = [0.0] * (W * H)
    else:
        tz = [0.0] * (W * H)
        for i in range(W * H):
            r = r_[i]
            if r > 70:
                d = r - (g_[i] if g_[i] > b_[i] else b_[i]) - bar
                if d > 0:
                    f = d / ramp if d < ramp else 1.0
                    tz[i] = RED_REACH * f * f        # squared: a hint of red gets few red dots

    levels = [(0.0, BLACK), (255.0, WHITE)]
    if panel == "b1":
        levels.insert(1, (float(gray_level), GRAY))
    use_red = bar is not None
    out = bytearray(W * H)
    L, T = [float(v) for v in lum], tz

    for y in range(H):
        row = y * W
        last = y == H - 1
        # Serpentine: left to right on even rows, right to left on odd ones
        if y & 1:
            xs, step = range(W - 1, -1, -1), -1
        else:
            xs, step = range(W), 1
        for x in xs:
            i = row + x
            lv, tv = L[i], T[i]
            # nearest neutral ink
            best_k, best_v, best_d = BLACK, 0.0, None
            for v, k in levels:
                d = (lv - v) * (lv - v)
                if best_d is None or d < best_d:
                    best_d, best_v, best_k = d, v, k
            best_t = 0.0
            if use_red and tv > 1.0:
                best_d += tv * tv
                d = (lv - RED_LUM) * (lv - RED_LUM) + (tv - RED_REACH) * (tv - RED_REACH)
                if d < best_d:
                    best_k, best_v, best_t = RED, float(RED_LUM), float(RED_REACH)
            out[i] = best_k
            el, et = lv - best_v, tv - best_t
            if el == 0 and et == 0:
                continue
            nx = x + step
            inside = 0 <= nx < W
            if inside:
                L[i + step] += el * 0.4375
                T[i + step] += et * 0.4375
            if not last:
                j = i + W
                px = x - step
                if 0 <= px < W:
                    L[j - step] += el * 0.1875
                    T[j - step] += et * 0.1875
                L[j] += el * 0.3125
                T[j] += et * 0.3125
                if inside:
                    L[j + step] += el * 0.0625
                    T[j + step] += et * 0.0625
    return out


# ----- names label ---------------------------------------------------------------------------------------
_FONTS = ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
          "/Library/Fonts/Arial Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")
MARGIN, PAD = 12, 7


def font(size):
    for path in _FONTS:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size, index=1 if path.endswith(".ttc") else 0)   # Helvetica Bold
            except OSError:
                continue
    return ImageFont.load_default(size)


def corners(w, h):
    """Where a w x h label can go, in the order to prefer on a tie: bottom left (as on the PC) first."""
    return {"bottom left": (MARGIN, H - MARGIN - h), "bottom right": (W - MARGIN - w, H - MARGIN - h),
            "top left": (MARGIN, MARGIN), "top right": (W - MARGIN - w, MARGIN)}


def pick_corner(w, h, boxes):
    """The corner whose label would cover the fewest faces (then the least face area)."""
    def cost(xy):
        x, y = xy
        n, area = 0, 0.0
        for b in boxes:
            ox = min(x + w, b[2]) - max(x, b[0])
            oy = min(y + h, b[3]) - max(y, b[1])
            if ox > 0 and oy > 0:
                n += 1
                area += ox * oy
        return n, area
    spots = corners(w, h)
    name = min(spots, key=lambda k: cost(spots[k]))         # min() keeps the first of equals
    return name, spots[name]


def draw_label(kinds, text, boxes, size=22):
    """A small black-on-white label in the corner with the fewest faces. Changes `kinds` in place.
    Returns the corner's name, or None without a label."""
    placed = draw_label_box(kinds, text, boxes, size)
    return placed and placed[0]


def draw_label_box(kinds, text, boxes, size=22):
    """draw_label(), returning (corner name, (x, y, w, h)) or None."""
    if not text:
        return None
    f = font(size)
    probe = ImageDraw.Draw(Image.new("1", (1, 1)))
    while True:
        l, t, r, b = probe.textbbox((0, 0), text, font=f)
        if r - l <= W * 0.6 or size <= 14:
            break
        size -= 2
        f = font(size)
    if r - l > W * 0.6:
        while text and probe.textbbox((0, 0), text + "…", font=f)[2] > W * 0.6:
            text = text[:-1]
        text += "…"
        l, t, r, b = probe.textbbox((0, 0), text, font=f)
    w, h = r - l + 2 * PAD, b - t + 2 * PAD
    name, (x, y) = pick_corner(w, h, boxes)
    mask = Image.new("1", (w, h), 0)
    d = ImageDraw.Draw(mask)
    d.fontmode = "1"                                # crisp, no anti-aliasing to dither
    d.text((PAD - l, PAD - t), text, font=f, fill=1)
    ink = mask.tobytes("raw", "1")                  # MSB first, rows padded to bytes
    stride = (w + 7) // 8
    for yy in range(h):
        row = (y + yy) * W + x
        for xx in range(w):
            on = ink[yy * stride + (xx >> 3)] & (0x80 >> (xx & 7))
            kinds[row + xx] = BLACK if on else WHITE
    return name, (x, y, w, h)


# ----- where the badge's status label goes ---------------------------------------------------------------
# The badge draws "87% · next 3:05 PM" itself (my_apps/photos, S1), 12 px from the edges like the names label.
# Its widest text ("100% · next 12:44 PM") is 361 x 37 px; this is a little more, so the choice holds.
STATUS_W, STATUS_H = 400, 44
STATUS_CORNERS = {"top right": "tr", "top left": "tl", "bottom right": "br", "bottom left": "bl"}


def pick_status_corner(boxes, names=None, w=STATUS_W, h=STATUS_H):
    """The corner for the badge's status label: never over the names label (`names`, its (x, y, w, h)), then
    the fewest faces, then the least face area; on a tie top right (the badge's default), top left, bottom
    right, bottom left. Returns "tr", "tl", "br" or "bl"."""
    spots = corners(w, h)

    def cost(name):
        x, y = spots[name]
        hits_names = 0
        if names:
            nx, ny, nw, nh = names
            hits_names = int(min(x + w, nx + nw) > max(x, nx) and min(y + h, ny + nh) > max(y, ny))
        n, area = 0, 0.0
        for b in boxes:
            ox = min(x + w, b[2]) - max(x, b[0])
            oy = min(y + h, b[3]) - max(y, b[1])
            if ox > 0 and oy > 0:
                n += 1
                area += ox * oy
        return hits_names, n, area
    return STATUS_CORNERS[min(STATUS_CORNERS, key=cost)]   # min() keeps the first of equals


# ----- the whole thing -----------------------------------------------------------------------------------
# The upstream README's method ("Displaying Images"): remap to firmware/scripts/palette.gif (white, pure red,
# black) with Floyd-Steinberg, as `magick in.png -remap scripts/palette.gif out.png` does.
GUIDE_PALETTE = ((255, 255, 255), (255, 0, 0), (0, 0, 0))
STYLES = ("guide", "bridge")


def _guide_palette():
    swatch = Image.new("RGB", (len(GUIDE_PALETTE), 1))
    swatch.putdata(list(GUIDE_PALETTE))
    pal = swatch.quantize(colors=len(GUIDE_PALETTE))
    rgb = pal.getpalette()[:3 * len(GUIDE_PALETTE)]
    kind_of = {(255, 255, 255): WHITE, (255, 0, 0): RED, (0, 0, 0): BLACK}
    lut = bytes(kind_of[tuple(rgb[3 * i:3 * i + 3])] for i in range(len(GUIDE_PALETTE)))
    return pal, lut + bytes(256 - len(lut))


def dither_guide(img):
    """The README's remap: nearest of white, red and black with Floyd-Steinberg. Returns W*H pixel kinds."""
    pal, lut = _guide_palette()
    q = img.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG)
    return bytearray(q.tobytes().translate(lut))


@dataclass
class Steps:
    """What render() makes on the way, for the quality score (Q1): the same crop, tone and dither."""
    cropped: Image.Image                # 960x672 RGB, before prepare()
    prepared: Image.Image               # after prepare(): what is dithered
    kinds: bytearray                    # the dithered pixel kinds, without any label
    framed: list                        # face boxes in frame coordinates


def render_steps(jpeg, faces=(), panel="b1", red=0.5, gray_level=150, style="guide"):
    """Crop, tone and dither a photo, keeping each step. render() is this plus the names label."""
    if style not in STYLES:
        raise ValueError(f"style must be one of {STYLES}")
    img = Image.open(io.BytesIO(jpeg))
    img = ImageOps.exif_transpose(img)
    boxes = face_boxes(faces, img.size)
    img, framed = crop_to_fill(img.convert("RGB"), boxes)
    prepared = prepare(img)
    kinds = dither_guide(prepared) if style == "guide" else dither(prepared, panel, red, gray_level)
    return Steps(img, prepared, kinds, framed)


def render(jpeg, faces=(), panel="b1", red=0.5, gray_level=150, label="", style="guide"):
    """Crop, tone and dither a photo into a frame. style "guide" (the default, Josh's pick on 2026-12-20) is the
    upstream README's remap after prepare(); "bridge" is the two-axis dither below, with `red` and B1 gray."""
    s = render_steps(jpeg, faces, panel, red, gray_level, style)
    kinds, framed = s.kinds, s.framed
    placed = draw_label_box(kinds, label, framed)
    status = pick_status_corner(framed, placed and placed[1])
    return Frame(kinds, gray_level, framed, label, status)
