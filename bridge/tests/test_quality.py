"""Q1's e-paper features: each on images with a known answer."""
import random

import pytest
from PIL import Image, ImageDraw, ImageFilter

from badge_bridge import frame, quality
from fake_immich import jpeg

W, H = frame.W, frame.H


def kinds_of(fill):
    """W*H pixel kinds from fill(x, y)."""
    return bytearray(fill(x, y) for y in range(H) for x in range(W))


def gradient():
    return Image.linear_gradient("L").resize((W, H)).convert("RGB")


# ----- tones ---------------------------------------------------------------------------------------------
def test_tonal_spread():
    assert quality.tonal_spread(Image.new("RGB", (W, H), (90, 90, 90))) == 0
    assert quality.tonal_spread(gradient()) == pytest.approx(0.9, abs=0.02)
    half = Image.new("L", (W, H), 100)
    ImageDraw.Draw(half).rectangle((0, 0, W // 2, H), fill=200)
    assert quality.tonal_spread(half) == pytest.approx(100 / 255, abs=0.01)


def test_percentile():
    h = [0] * 256
    h[10], h[200] = 50, 50
    assert quality.percentile(h, 0.25) == 10 and quality.percentile(h, 0.75) == 200


# ----- dither texture ------------------------------------------------------------------------------------
def test_ink_cover_solid_areas():
    texture, ink, white = quality.ink_cover(bytearray(W * H))                  # bare paper
    assert (texture, ink, white) == (0, 0, 1)
    texture, ink, white = quality.ink_cover(bytearray([frame.BLACK]) * (W * H))
    assert ink == 1 and white == 0 and texture == 0
    texture, ink, white = quality.ink_cover(bytearray([frame.RED]) * (W * H))  # solid red is solid ink too
    assert ink == 1


def test_ink_cover_checkerboard_is_texture():
    checker = kinds_of(lambda x, y: frame.BLACK if (x + y) & 1 else frame.WHITE)
    texture, ink, white = quality.ink_cover(checker)
    assert texture == pytest.approx(1) and ink == 0 and white == 0


def test_ink_cover_half_and_half():
    half = kinds_of(lambda x, y: frame.BLACK if x < W // 2 else frame.WHITE)
    texture, ink, white = quality.ink_cover(half)
    assert ink == pytest.approx(0.5, abs=0.03) and white == pytest.approx(0.5, abs=0.03) and texture < 0.03


def test_gray_photo_dithers_to_texture():
    """A mid-gray photo is all fine dither on this panel: the "gray" Josh doesn't like."""
    k = frame.dither_guide(Image.new("RGB", (W, H), (128, 128, 128)))
    texture, ink, white = quality.ink_cover(k)
    assert texture > 0.95


def test_mid_gray_and_ink_sd():
    """A flat gray frame is all mid gray with no contrast; half black, half white is the most contrast there is."""
    k = frame.dither_guide(Image.new("RGB", (W, H), (128, 128, 128)))
    texture, ink, white, mid, sd = quality.ink_features(k)
    assert mid > 0.95 and sd < 0.03
    half = kinds_of(lambda x, y: frame.BLACK if x < W // 2 else frame.WHITE)
    texture, ink, white, mid, sd = quality.ink_features(half)
    assert mid < 0.03 and sd == pytest.approx(0.5, abs=0.02)
    light = frame.dither_guide(Image.new("RGB", (W, H), (225, 225, 225)))   # sparse dots: texture, not mid gray
    texture, ink, white, mid, sd = quality.ink_features(light)
    assert mid < 0.05


def test_dark():
    assert quality.dark(0.2) == 0 and quality.dark(quality.DARK_FROM) == 0
    assert quality.dark(1.0) == 1 and quality.dark(0.7) == pytest.approx(0.5)


# ----- sharpness -----------------------------------------------------------------------------------------
def test_sharpness_drops_with_blur():
    rnd = random.Random(1)
    sharp = Image.new("L", (W, H), 128)
    d = ImageDraw.Draw(sharp)
    for _ in range(300):
        x, y = rnd.randrange(W), rnd.randrange(H)
        d.rectangle((x, y, x + rnd.randrange(5, 60), y + rnd.randrange(5, 60)), fill=rnd.choice((0, 255)))
    blurred = sharp.filter(ImageFilter.GaussianBlur(4))
    assert quality.sharpness(sharp) > quality.sharpness(blurred) + 0.7
    assert quality.sharpness(Image.new("L", (W, H), 128)) == 0


# ----- structure -----------------------------------------------------------------------------------------
def test_structure_of_a_dithered_gradient_is_high():
    g = gradient()
    assert quality.structure(frame.dither_guide(g), g) > 0.95


def test_structure_of_noise_is_low():
    rnd = random.Random(2)
    noise = bytearray(rnd.choice((frame.WHITE, frame.BLACK)) for _ in range(W * H))
    assert abs(quality.structure(noise, gradient())) < 0.25         # chance level, far below a real dither


def test_correlation():
    a = Image.linear_gradient("L").resize((64, 64))
    assert quality.correlation(a, a) == pytest.approx(1)
    assert quality.correlation(a, a.point(lambda v: 255 - v)) == pytest.approx(-1)
    assert quality.correlation(a, Image.new("L", (64, 64), 7)) == 0


# ----- faces ---------------------------------------------------------------------------------------------
def test_face_cover():
    assert quality.face_cover([]) == (0, 0.0, 1.0)
    n, area, kept = quality.face_cover([(100, 100, 196, 196)])
    assert n == 1 and area == pytest.approx(96 * 96 / (W * H)) and kept == 1
    n, area, kept = quality.face_cover([(-50, 100, 50, 200)])                # half cut off on the left
    assert kept == pytest.approx(0.5) and area == pytest.approx(50 * 100 / (W * H))


# ----- red -----------------------------------------------------------------------------------------------
def test_red_cover_solid_and_sprinkled():
    block = kinds_of(lambda x, y: frame.RED if x < 240 and y < 168 else frame.WHITE)
    red, solid = quality.red_cover(block)
    assert red == pytest.approx(240 * 168 / (W * H)) and solid == pytest.approx(red, abs=0.01)
    sprinkle = kinds_of(lambda x, y: frame.RED if x % 5 == 0 and y % 5 == 0 else frame.WHITE)
    red, solid = quality.red_cover(sprinkle)
    assert red == pytest.approx(1 / 25, abs=0.002) and solid == 0                # red dots aren't usable red


# ----- the whole thing -----------------------------------------------------------------------------------
def test_render_steps_is_what_render_shows():
    j = jpeg()
    steps = frame.render_steps(j, [], "84", style="guide")
    assert steps.kinds == frame.render(j, [], "84", style="guide").kinds        # no label: identical
    assert steps.cropped.size == steps.prepared.size == (W, H)


def test_analyse():
    f = quality.analyse(jpeg(), [], {"style": "guide"})
    assert set(f) == {"spread", "ink_sd", "texture", "mid_gray", "solid_ink", "solid_white", "dark", "sharpness",
                      "structure", "faces", "face_area", "face_kept", "red", "red_solid"}
    assert 0 <= f["texture"] <= 1 and f["red"] > 0 and f["faces"] == 0 and f["face_kept"] == 1
    faces = [{"imageWidth": 720, "imageHeight": 540, "boundingBoxX1": 300, "boundingBoxY1": 200,
              "boundingBoxX2": 360, "boundingBoxY2": 260}]
    f = quality.analyse(jpeg(), faces, {"style": "guide"})
    assert f["faces"] == 1 and f["face_area"] > 0


def test_version_follows_the_render_settings():
    v = quality.version({"style": "guide"})
    assert v.startswith(f"q{quality.FEATURE_REV}-") and v == quality.version({"style": "guide", "red": 0.9})
    assert v != quality.version({"style": "bridge"}) and v != quality.version({"style": "guide"}, panel="b1")
    assert quality.version({"style": "bridge", "red": 0.2}) != quality.version({"style": "bridge", "red": 0.9})
