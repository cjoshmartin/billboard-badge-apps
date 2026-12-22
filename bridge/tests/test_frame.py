import io, random

import pytest
from PIL import Image

from badge_bridge import frame
from badge_bridge.env import who_is_in
from badge_bridge.frame import BLACK, GRAY, H, RED, W, WHITE


# ----- plane packing -------------------------------------------------------------------------------------
def blank():
    return bytearray(W * H)


def test_sizes():
    assert (frame.ROW_BYTES, frame.PLANE_BYTES, frame.FRAME_BYTES) == (120, 80640, 161280)
    assert len(frame.pack(blank())) == 161280


def test_bit_order_msb_is_leftmost_and_rows_are_120_bytes():
    k = blank()
    k[0] = BLACK                    # (0, 0)
    k[7] = BLACK                    # (7, 0)
    k[8] = BLACK                    # (8, 0)
    k[W + 1] = BLACK                # (1, 1)
    k[2 * W + 3] = RED              # (3, 2)
    k[W * H - 1] = RED              # (959, 671)
    p = frame.pack(k)
    black, red = p[:80640], p[80640:]
    assert black[0] == 0x81         # pixels 0 and 7
    assert black[1] == 0x80         # pixel 8
    assert black[120] == 0x40       # row 1, pixel 1
    assert red[240] == 0x10         # row 2, pixel 3
    assert red[80639] == 0x01       # last pixel, least significant bit
    assert black[240] == 0 and red[0] == 0
    assert sum(1 for b in black if b) == 3 and sum(1 for b in red if b) == 2


def test_white_is_no_ink_and_gray_is_both_bits():
    k = blank()
    k[5] = GRAY
    p = frame.pack(k)
    assert p[0] == 0x04 and p[80640] == 0x04
    assert not any(p[1:80640]) and not any(p[80641:])


def test_unpack_round_trip():
    rnd = random.Random(1)
    k = bytearray(rnd.choice((WHITE, BLACK, RED, GRAY)) for _ in range(W * H))
    assert frame.unpack(frame.pack(k)) == k


def test_pack_matches_photo_upload_js():
    """photo_upload.html: buf[(v === 2 ? plane : 0) + (i >> 3)] |= 0x80 >> (i & 7), for 1 black and 2 red."""
    rnd = random.Random(2)
    k = bytearray(rnd.choice((WHITE, BLACK, RED)) for _ in range(W * H))
    js = bytearray(161280)
    for i, v in enumerate(k):
        if v:
            js[(80640 if v == 2 else 0) + (i >> 3)] |= 0x80 >> (i & 7)
    assert frame.pack(k) == bytes(js)


# ----- cropping ------------------------------------------------------------------------------------------
def marked(size, box):
    im = Image.new("RGB", size, (255, 255, 255))
    im.paste((0, 0, 0), box)
    return im


def test_crop_fills_the_frame_and_centres_without_faces():
    im = marked((3000, 1000), (1450, 450, 1550, 550))       # a black square in the centre
    out, framed = frame.crop_to_fill(im)
    assert out.size == (W, H) and framed == []
    assert out.getpixel((W // 2, H // 2)) == (0, 0, 0)
    assert out.getpixel((5, 5)) == (255, 255, 255)


def test_portrait_crop_centres_on_faces():
    face = (400, 100, 600, 300)                             # near the top of a tall photo
    im = marked((1000, 3000), face)
    out, framed = frame.crop_to_fill(im, [face])
    (x1, y1, x2, y2), = framed
    assert 0 <= x1 < x2 <= W and 0 <= y1 < y2 <= H          # the face is in the frame
    assert out.getpixel((int((x1 + x2) / 2), int((y1 + y2) / 2))) == (0, 0, 0)
    # The centre crop would have missed it entirely
    centre, _ = frame.crop_to_fill(im)
    assert all(centre.getpixel((x, y)) == (255, 255, 255) for x in range(0, W, 40) for y in range(0, H, 40))


def test_face_boxes_scale_from_the_detection_image():
    faces = [{"imageWidth": 720, "imageHeight": 540, "boundingBoxX1": 100, "boundingBoxY1": 50,
              "boundingBoxX2": 200, "boundingBoxY2": 150}, {"imageWidth": 0, "imageHeight": 0}]
    assert frame.face_boxes(faces, (1440, 1080)) == [(200, 100, 400, 300)]


def test_exif_rotation_is_applied():
    im = Image.new("RGB", (1200, 600), (255, 255, 255))
    im.paste((0, 0, 0), (0, 0, 600, 600))                   # left half black
    exif = Image.Exif()
    exif[0x0112] = 6                                        # "rotate 90 CW to view"
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    fr = frame.render(buf.getvalue(), panel="84", red=0)
    # Upright, the photo is portrait with the black half on top; cropping to fill keeps its middle
    top = fr.kinds[10 * W: 11 * W]
    bottom = fr.kinds[(H - 10) * W: (H - 9) * W]
    assert top.count(BLACK) > 0.9 * W and bottom.count(WHITE) > 0.9 * W


# ----- dithering -----------------------------------------------------------------------------------------
def solid(color):
    return Image.new("RGB", (W, H), color)


def share(kinds, k):
    return kinds.count(k) / len(kinds)


def test_84_panel_never_gets_gray():
    k = frame.dither(solid((150, 150, 150)), "84", 0.5)
    assert GRAY not in k and 0.3 < share(k, BLACK) < 0.7


def test_b1_gray_uses_the_gray_ink():
    assert share(frame.dither(solid((150, 150, 150)), "b1", 0.5, gray_level=150), GRAY) > 0.95


def test_red_and_its_setting():
    red = solid((210, 25, 25))
    assert share(frame.dither(red, "84", 0.5), RED) > 0.9
    assert RED not in frame.dither(red, "84", 0)            # 0 = no red ink at all


def test_red_setting_scales_warm_tones():
    warm = solid((200, 110, 90))                            # a warm, not very red colour
    low, high = (share(frame.dither(warm, "b1", r), RED) for r in (0.3, 0.9))
    assert low < 0.05 and high > 0.3


def test_skin_and_neutral_tones_stay_out_of_red():
    for c in ((225, 180, 150), (128, 128, 128), (40, 40, 40), (250, 250, 250)):
        assert share(frame.dither(solid(c), "b1", 0.5), RED) < 0.01, c


def test_dither_keeps_brightness():
    for v in (40, 100, 200):
        k = frame.dither(solid((v, v, v)), "84", 0.5)
        assert abs((1 - share(k, BLACK)) * 255 - v) < 12


def test_bad_panel():
    with pytest.raises(ValueError):
        frame.dither(solid((0, 0, 0)), "b2")


# ----- names label ---------------------------------------------------------------------------------------
def test_who_is_in_is_saver_pys():
    def f(x, name):
        return {"boundingBoxX1": x, "person": {"name": name} if name is not None else None}
    assert who_is_in([f(5, "Ben"), f(1, "Ana"), f(9, None)]) == "Ana, Ben and 1 other"
    assert who_is_in([f(1, "Ana")]) == "Ana"
    assert who_is_in([f(1, None)]) == "1 person, no name yet"
    assert who_is_in([]) == ""


def test_label_goes_to_the_corner_with_fewest_faces():
    face_bottom_left = [(20, H - 80, 120, H - 10)]
    assert frame.pick_corner(200, 36, face_bottom_left)[0] == "bottom right"
    assert frame.pick_corner(200, 36, [])[0] == "bottom left"
    everywhere = [(0, 0, W, H)]                             # every corner covers one face: then the default
    assert frame.pick_corner(200, 36, everywhere)[0] == "bottom left"


def test_label_is_black_on_white():
    k = bytearray([RED]) * (W * H)
    where = frame.draw_label(k, "Ana and Ben", [])
    assert where == "bottom left"
    box = [k[y * W + x] for y in range(H - 40, H - 14) for x in range(14, 120)]
    assert BLACK in box and WHITE in box and RED not in box
    assert k[(H // 2) * W + W // 2] == RED                  # the rest is untouched


def test_long_labels_fit():
    k = bytearray(W * H)
    frame.draw_label(k, ", ".join(["Bartholomew Montgomery"] * 6) + " and 3 others", [])
    rows = [y for y in range(H) if BLACK in k[y * W:(y + 1) * W]]
    cols = {i % W for i, v in enumerate(k) if v == BLACK}
    assert max(cols) < W * 0.6 + 30 and len(rows) < 60


def test_no_label_without_names():
    k = bytearray(W * H)
    assert frame.draw_label(k, "", []) is None and not any(k)


# ----- the badge's status label corner (S1) ---------------------------------------------------------------
SW, SH, M = frame.STATUS_W, frame.STATUS_H, frame.MARGIN


def test_status_corner_defaults_to_top_right():
    assert frame.pick_status_corner([]) == "tr"
    everywhere = [(0, 0, W, H)]                             # every corner covers one face: the default
    assert frame.pick_status_corner(everywhere) == "tr"


def test_status_corner_avoids_faces():
    top_right_face = [(W - 200, 20, W - 100, 120)]
    assert frame.pick_status_corner(top_right_face) == "tl"
    both_top = [(W - 200, 20, W - 100, 120), (100, 20, 200, 120)]
    assert frame.pick_status_corner(both_top) == "br"
    three = both_top + [(W - 150, H - 40, W - 60, H - 5)]
    assert frame.pick_status_corner(three) == "bl"
    # fewest faces first, then the least face area
    small_tr, big_tl = [(W - 50, 30, W - 40, 40)], [(30, 30, 300, 50)]
    assert frame.pick_status_corner(small_tr + big_tl + [(W - 100, H - 30, W - 20, H - 15), (20, H - 30, 90, H - 15)]) \
        == "tr"


def test_status_corner_never_covers_the_names_label():
    # the names label at the top right (faces elsewhere sent it there): status goes to the top left
    names = (W - M - 300, M, 300, 36)
    assert frame.pick_status_corner([], names) == "tl"
    # a long names label along the bottom left reaches under the bottom right spot
    long_names = (M, H - M - 36, W - 2 * M - 100, 36)
    faces_top = [(W - 200, 20, W - 100, 120), (100, 20, 200, 120)]
    assert frame.pick_status_corner(faces_top, long_names) == "tr"   # a face rather than the names
    assert frame.pick_status_corner(faces_top, (M, H - M - 36, 200, 36)) == "br"


def test_render_picks_a_status_corner_clear_of_names_and_faces():
    img = Image.new("RGB", (W, H), (120, 120, 120))
    faces = [{"imageWidth": W, "imageHeight": H, "boundingBoxX1": W - 260, "boundingBoxY1": 20,
              "boundingBoxX2": W - 120, "boundingBoxY2": 200}]
    fr = frame.render(jpeg_of(img), faces, label="Ana")
    assert fr.status_corner == "tl"                         # the face is top right, "Ana" went bottom left
    placed = frame.draw_label_box(bytearray(W * H), "Ana", fr.face_boxes)
    assert placed[0] == "bottom left"
    assert frame.render(jpeg_of(img)).status_corner == "tr"


# ----- the upstream README's style ("guide", the default) ------------------------------------------------
def jpeg_of(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


@pytest.mark.parametrize("color,kind", [((255, 255, 255), WHITE), ((0, 0, 0), BLACK), ((255, 0, 0), RED)])
def test_guide_maps_palette_colours_to_themselves(color, kind):
    kinds = frame.dither_guide(solid(color))
    assert len(kinds) == W * H and set(kinds) == {kind}


def test_guide_uses_only_three_inks_even_on_b1():
    img = Image.linear_gradient("L").resize((W, H)).convert("RGB")
    fr = frame.render(jpeg_of(img), panel="b1")
    assert set(fr.kinds) <= {WHITE, BLACK, RED} and not fr.mixed


def test_guide_dithers_mid_gray_to_a_mix():
    kinds = frame.dither_guide(solid((128, 128, 128)))
    dark = kinds.count(BLACK) / len(kinds)
    assert 0.3 < dark < 0.7 and kinds.count(WHITE) > 0


def test_render_defaults_to_guide_and_checks_style():
    img = solid((200, 40, 40))
    assert frame.render(jpeg_of(img)).kinds == frame.render(jpeg_of(img), style="guide").kinds
    with pytest.raises(ValueError):
        frame.render(jpeg_of(img), style="nope")


def test_crop_survives_float_rounding():
    """Q1's scorer found photos the frame couldn't render: for some sizes (201x1440, 1440x2061, ...) the crop
    window came out a hair wider than the photo, and Pillow refused the negative offset."""
    bad = []
    for long_side in (1440, 2160):
        for short in range(200, 3000, 7):
            for size in ((long_side, short), (short, long_side)):
                s = max(frame.W / size[0], frame.H / size[1])
                if size[0] - frame.W / s < 0 or size[1] - frame.H / s < 0:
                    bad.append(size)
    assert bad                                       # the sizes that used to fail exist
    for size in bad[:40]:
        out, framed = frame.crop_to_fill(Image.new("RGB", size, (90, 90, 90)), [(0, 0, 10, 10)])
        assert out.size == (frame.W, frame.H)
