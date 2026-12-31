import json
import os
import cv2
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt

WORKSPACE = r"e:\Sophie Neuenmuller"
TMP_DIR = os.path.join(WORKSPACE, "build_tmp")
OUT_DIR = os.path.join(WORKSPACE, "web_25d", "assets", "layers")
MANIFEST_PATH = os.path.join(WORKSPACE, "web_25d", "assets", "manifest.json")

os.makedirs(OUT_DIR, exist_ok=True)
# Clean any stale layer PNGs first
for old_f in os.listdir(OUT_DIR):
    if old_f.endswith(".png"):
        os.remove(os.path.join(OUT_DIR, old_f))

CROP_X0, CROP_Y0 = 220, 0
FULL_W, FULL_H = 1424, 1424


def place_1024_in_full(arr_rgb: np.ndarray) -> np.ndarray:
    full = np.zeros((FULL_H, FULL_W, 3), dtype=np.uint8)
    full[CROP_Y0 : CROP_Y0 + 1024, CROP_X0 : CROP_X0 + 1024] = arr_rgb
    return full


def fill_transparent_rgb_nearest(rgb: np.ndarray, alpha_f: np.ndarray) -> np.ndarray:
    """Replace garbage RGB under transparent pixels with nearest valid opaque pixel RGB before any inpainting/blur."""
    valid = alpha_f > 0.35
    _, indices = distance_transform_edt(~valid, return_indices=True)
    filled = rgb[indices[0], indices[1]]
    return np.where((alpha_f > 0.35)[:, :, None], rgb, filled)


def match_skin_tone(patch_rgb: np.ndarray, ref_rgb: np.ndarray, skin_mask: np.ndarray) -> np.ndarray:
    out = patch_rgb.astype(np.float32).copy()
    ref_f = ref_rgb.astype(np.float32)
    m = skin_mask > 0.5
    if np.sum(m) < 50:
        return patch_rgb
    for c in range(3):
        p_vals = out[:, :, c][m]
        r_vals = ref_f[:, :, c][m]
        p_mean, p_std = p_vals.mean(), max(p_vals.std(), 1.0)
        r_mean, r_std = r_vals.mean(), max(r_vals.std(), 1.0)
        gain = np.clip(r_std / p_std, 0.85, 1.15)
        out[:, :, c] = (out[:, :, c] - p_mean) * gain + r_mean
    return np.clip(out, 0, 255).astype(np.uint8)


def poly_mask(shape_hw, pts, feather=1.5) -> np.ndarray:
    m = np.zeros(shape_hw, dtype=np.uint8)
    cv2.fillPoly(m, [np.array(pts, dtype=np.int32)], 255)
    mf = m.astype(np.float32) / 255.0
    if feather > 0:
        k = int(max(3, round(feather * 4) | 1))
        mf = cv2.GaussianBlur(mf, (k, k), feather)
    return np.clip(mf, 0.0, 1.0)


def unpremultiply_against_bg(fg_rgb: np.ndarray, bg_rgb: np.ndarray, min_diff=10.0, full_diff=52.0):
    fg_f = fg_rgb.astype(np.float32)
    bg_f = bg_rgb.astype(np.float32)
    diff_vec = fg_f - bg_f
    dist = np.linalg.norm(diff_vec, axis=2)
    darkness = np.maximum(0.0, bg_f.mean(axis=2) - fg_f.mean(axis=2))
    score = 0.65 * dist + 0.55 * darkness
    alpha = np.clip((score - min_diff) / (full_diff - min_diff), 0.0, 1.0)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.45)
    safe_a = np.maximum(alpha[:, :, None], 0.20)
    true_rgb = (fg_f - (1.0 - alpha[:, :, None]) * bg_f) / safe_a
    out_rgb = np.where(alpha[:, :, None] < 0.92, true_rgb, fg_f)
    return np.clip(out_rgb, 0, 255).astype(np.uint8), alpha


def save_trimmed_layer(name: str, rgba: np.ndarray, z_index: int, group: str, pivot=None, extra=None):
    alpha = rgba[:, :, 3]
    ys, xs = np.where(alpha > 2)
    if len(xs) == 0:
        raise RuntimeError(f"Layer {name} is completely empty!")
    pad = 6
    x0 = max(0, int(xs.min()) - pad)
    y0 = max(0, int(ys.min()) - pad)
    x1 = min(FULL_W, int(xs.max()) + 1 + pad)
    y1 = min(FULL_H, int(ys.max()) + 1 + pad)

    cropped = rgba[y0:y1, x0:x1].copy()
    if x0 > 0:
        cropped[:, 0, 3] = 0
    if y0 > 0:
        cropped[0, :, 3] = 0
    if x1 < FULL_W:
        cropped[:, -1, 3] = 0
    if y1 < FULL_H:
        cropped[-1, :, 3] = 0

    fname = f"{name}.png"
    Image.fromarray(cropped).save(os.path.join(OUT_DIR, fname))

    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    px, py = pivot if pivot is not None else (cx, cy)
    meta = {
        "id": name,
        "file": f"assets/layers/{fname}",
        "x": x0,
        "y": y0,
        "w": x1 - x0,
        "h": y1 - y0,
        "zIndex": z_index,
        "group": group,
        "pivotX": round(float(px), 1),
        "pivotY": round(float(py), 1),
    }
    if extra:
        meta.update(extra)
    return meta


def main():
    base_im = Image.open(os.path.join(TMP_DIR, "cleaned_base.png")).convert("RGBA")
    base = np.array(base_im)
    base_a = base[:, :, 3].astype(np.float32) / 255.0
    # Sanitize transparent background RGB so no black/white hidden pixel ever leaks during dilation/inpainting!
    base_rgb = fill_transparent_rgb_nearest(base[:, :, :3], base_a)

    al_blink = place_1024_in_full(np.array(Image.open(os.path.join(TMP_DIR, "aligned_blink.png")).convert("RGB")))
    al_happy = place_1024_in_full(np.array(Image.open(os.path.join(TMP_DIR, "aligned_happy_mouth.png")).convert("RGB")))
    al_occl = place_1024_in_full(np.array(Image.open(os.path.join(TMP_DIR, "aligned_occluded.png")).convert("RGB")))

    cheek_ref_mask = np.zeros((FULL_H, FULL_W), dtype=np.float32)
    cheek_ref_mask[635:700, 595:715] = 1.0
    cheek_ref_mask[625:690, 845:945] = 1.0
    al_blink = match_skin_tone(al_blink, base_rgb, cheek_ref_mask)
    al_happy = match_skin_tone(al_happy, base_rgb, cheek_ref_mask)
    al_occl = match_skin_tone(al_occl, base_rgb, cheek_ref_mask)

    manifest_layers = []
    kernel3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    kernel5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    kernel9 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

    yy, xx = np.mgrid[0:FULL_H, 0:FULL_W]
    r_f = base_rgb[:, :, 0].astype(np.float32)
    g_f = base_rgb[:, :, 1].astype(np.float32)
    b_f = base_rgb[:, :, 2].astype(np.float32)
    wine_score = (r_f - g_f) - 0.65 * np.maximum(0.0, g_f - b_f)

    # Identify beige headscarf region in upper image so back_hair_left doesn't cut into headscarf flap
    scarf_flap_left = poly_mask(
        (FULL_H, FULL_W),
        [(240, 0), (620, 0), (510, 260), (443, 482), (336, 382), (245, 270)],
        feather=1.2,
    )
    is_left_scarf_pixel = (scarf_flap_left > 0.4) & (wine_score < 32.0)

    # =========================================================================
    # 1. BACK HAIR LEFT (左侧飞扬后发束 — clean root tucked behind head hair & headscarf)
    # =========================================================================
    back_hair_poly = [
        (50, 360),
        (338, 378),
        (444, 480),
        (462, 555),
        (468, 635),
        (454, 712),
        (432, 795),
        (50, 795),
    ]
    bh_zone = poly_mask((FULL_H, FULL_W), back_hair_poly, feather=1.2)
    bh_vis_a = bh_zone * (1.0 - is_left_scarf_pixel.astype(np.float32)) * base_a

    # Extend root rightward behind head side-lock (x: 440..505, y: 400..695) using PURE wine-red hair texture
    # (never extending across transparent gaps below y=695!)
    bh_root_ext_poly = poly_mask(
        (FULL_H, FULL_W),
        [(350, 390), (508, 440), (512, 675), (448, 690), (442, 480)],
        feather=6.0,
    )
    # Sample a clean dark wine-red hair color patch to fill root extension smoothly
    bh_root_rgb = base_rgb.copy()
    non_hair_in_root = ((bh_root_ext_poly > 0.1) & (wine_score < 24.0)).astype(np.uint8) * 255
    bh_root_rgb = cv2.inpaint(bh_root_rgb, non_hair_in_root, 12, cv2.INPAINT_TELEA)
    bh_total_a = np.maximum(bh_vis_a, bh_root_ext_poly * 0.98)
    bh_final_rgb = np.where(bh_vis_a[:, :, None] > 0.5, base_rgb, bh_root_rgb)
    bh_rgba = np.dstack([bh_final_rgb, np.clip(bh_total_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(
        save_trimmed_layer("back_hair_left", bh_rgba, z_index=15, group="back_hair", pivot=(454, 485))
    )

    # =========================================================================
    # 2. RIGHT HAIR LOOPS (右侧飘逸细发丝环)
    # =========================================================================
    rh_poly = [
        (1034, 368),
        (1190, 368),
        (1190, 622),
        (1072, 616),
        (1065, 535),
        (1053, 448),
    ]
    rh_zone = poly_mask((FULL_H, FULL_W), rh_poly, feather=1.2)
    rh_vis_a = rh_zone * base_a
    rh_bin = (rh_vis_a > 0.25).astype(np.uint8) * 255
    rh_dil = cv2.dilate(rh_bin, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 19)))
    rh_ext = ((rh_dil > 0) & (rh_bin == 0) & (xx >= 1022) & (xx <= 1068) & (yy >= 375) & (yy <= 605)).astype(np.uint8) * 255
    rh_total_a = np.maximum(rh_vis_a, cv2.GaussianBlur((rh_ext > 0).astype(np.float32), (7, 7), 2.0) * 0.95)
    rh_rgba = np.dstack([base_rgb, np.clip(rh_total_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(
        save_trimmed_layer("right_hair_loops", rh_rgba, z_index=18, group="side_loops", pivot=(1044, 388))
    )

    # =========================================================================
    # 3. HEAD SILHOUETTE (includes Headscarf buttoned to crown + Head Hair + Face!)
    # =========================================================================
    # Note: Keeping the headscarf unified with head_base eliminates 100% of button/crown seams,
    # while WebGL2 vertex mesh weights still give soft flutter to outer headscarf wing corners!
    jaw_poly = [
        (545, 500),
        (555, 650),
        (566, 680),
        (602, 718),
        (648, 754),
        (712, 784),
        (784, 798),
        (852, 778),
        (908, 738),
        (952, 686),
        (980, 630),
        (990, 500),
    ]
    face_jaw_mask = poly_mask((FULL_H, FULL_W), jaw_poly, feather=1.0)

    is_navy_collar = ((b_f > r_f + 4.0) & (yy > 670)) | ((yy > 736) & (xx > 940) & (xx < 985))
    hair_lower_zone = poly_mask(
        (FULL_H, FULL_W),
        [(450, 460), (1135, 460), (1135, 748), (980, 746), (965, 660), (575, 665), (562, 766), (452, 766)],
        feather=1.2,
    )
    is_lower_hair = (hair_lower_zone > 0.3) & (~is_navy_collar) & ((r_f > b_f + 6.0) | (yy < 685))
    upper_head_box = (yy <= 675).astype(np.float32)

    raw_head_mask = np.clip(np.maximum(face_jaw_mask, np.maximum(upper_head_box, is_lower_hair.astype(np.float32))), 0.0, 1.0)
    already_split_hair = np.clip(bh_zone * (1.0 - is_left_scarf_pixel.astype(np.float32)) + rh_zone, 0.0, 1.0)
    head_silhouette_a = np.clip(raw_head_mask - already_split_hair, 0.0, 1.0) * base_a

    hs_bin = (head_silhouette_a > 0.15).astype(np.uint8)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(hs_bin, 8)
    hs_keep = np.zeros_like(hs_bin)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 800:
            hs_keep[lbls == i] = 1
    head_silhouette_a = cv2.GaussianBlur(head_silhouette_a * hs_keep, (3, 3), 0.5) * base_a

    # =========================================================================
    # 4. BODY TORSO & RIGHT HAND (with clean dilated jaw subtraction so 0 jaw ghosting!)
    # =========================================================================
    hand_rough_poly = [
        (162, 1424),
        (172, 1362),
        (258, 1296),
        (348, 1282),
        (385, 1265),
        (445, 1216),
        (454, 1118),
        (482, 1052),
        (508, 992),
        (524, 1005),
        (566, 954),
        (604, 962),
        (595, 1008),
        (615, 1002),
        (642, 1025),
        (660, 1078),
        (686, 1152),
        (634, 1198),
        (595, 1236),
        (535, 1308),
        (476, 1388),
        (490, 1424),
    ]
    hand_zone = poly_mask((FULL_H, FULL_W), hand_rough_poly, feather=0.0)
    is_blue_coat = (b_f > r_f + 12.0) & (r_f < 110.0)
    is_brown_strap = (r_f < 192.0) & (b_f < 145.0) & ((r_f - b_f) > 22.0) & (yy < 1390)
    hand_core = (hand_zone > 0.5) & (base_a > 0.1) & (~is_blue_coat) & (~is_brown_strap)
    hand_core_u8 = cv2.morphologyEx(hand_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel5)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(hand_core_u8, 8)
    hand_clean = np.zeros_like(hand_core_u8)
    if nl > 1:
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        hand_clean[lbls == largest] = 255
    hand_clean = cv2.dilate(hand_clean, kernel3, iterations=1)
    hand_clean = np.where(hand_zone > 0.2, hand_clean, 0).astype(np.uint8)
    hand_a = cv2.GaussianBlur(hand_clean.astype(np.float32) / 255.0, (3, 3), 0.65) * base_a

    # Dilate head silhouette generously across chin/neck (14px) so ZERO white chin highlight or dark jaw ink line remains on body_torso!
    chin_shave_zone = ((xx >= 650) & (xx <= 905) & (yy >= 700) & (yy <= 813)).astype(np.uint8)
    head_excl_tight = cv2.dilate((head_silhouette_a > 0.03).astype(np.uint8) * 255, kernel9, iterations=1)
    head_excl_chin = cv2.dilate((head_silhouette_a > 0.03).astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (27, 27)), iterations=1)
    head_excl_dil = np.where(chin_shave_zone > 0, head_excl_chin, head_excl_tight)
    bh_excl_dil = cv2.dilate((bh_vis_a > 0.05).astype(np.uint8) * 255, kernel5, iterations=1)
    # Also exclude stray hair/collar fringe specks above y=715 outside the actual stand-up collar
    collar_top_limit = poly_mask(
        (FULL_H, FULL_W),
        [(565, 710), (985, 700), (1100, 820), (1424, 900), (1424, 1424), (0, 1424), (0, 900), (460, 820)],
        feather=1.5,
    )
    body_vis_mask = (
        ((yy >= 695).astype(np.float32))
        * (collar_top_limit > 0.3).astype(np.float32)
        * (head_excl_dil == 0).astype(np.float32)
        * (bh_excl_dil == 0).astype(np.float32)
        * base_a
    )
    body_bin = (body_vis_mask > 0.15).astype(np.uint8) * 255
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(body_bin, 8)
    body_main = np.zeros_like(body_bin)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 1500:
            body_main[lbls == i] = 255

    # Sample authentic rose-pink shaded neck skin (from left neck above choker x:678..712, y:765..790 & center chest neck x:745..815, y:835..855)
    body_src_rgb = base_rgb.copy()
    neck_sample = np.concatenate([
        base_rgb[766:788, 680:708].reshape(-1, 3),
        base_rgb[836:856, 745:815].reshape(-1, 3),
    ], axis=0).astype(np.float32)
    neck_mean = np.median(neck_sample, axis=0)  # true rose-pink cast-shadow neck skin ~ [245, 168, 194]
    navy_sample = base_rgb[750:790, 595:645].astype(np.float32)
    navy_mean = np.median(navy_sample.reshape(-1, 3), axis=0)

    rng = np.random.default_rng(42)
    grain = rng.normal(0.0, 3.2, size=(FULL_H, FULL_W, 3)).astype(np.float32)

    # Smooth horizontal transition between left inner collar -> pink neck cylinder (x:682..874) -> right inner collar
    neck_cyl_w = cv2.GaussianBlur(((xx >= 684) & (xx <= 872)).astype(np.float32), (17, 17), 4.5)
    # Subtle natural cast shadow under chin (slightly deeper warm rose higher up under the jaw)
    under_chin_shade = 1.0 - 0.11 * np.clip((796.0 - yy) / 75.0, 0.0, 1.0)
    synth_neck = neck_mean[None, None, :] * under_chin_shade[:, :, None] + grain
    synth_collar = navy_mean[None, None, :] + grain * 0.8
    synth_upper = np.clip(
        synth_neck * neck_cyl_w[:, :, None] + synth_collar * (1.0 - neck_cyl_w[:, :, None]),
        0,
        255,
    ).astype(np.uint8)

    # Replace pixels outside body_main in upper region (y < 825) with clean synth_upper, then smooth only the 5px seam!
    upper_outside = (body_main == 0) & (yy < 825)
    body_src_rgb = np.where(upper_outside[:, :, None], synth_upper, body_src_rgb)
    seam_band = cv2.dilate(upper_outside.astype(np.uint8) * 255, kernel5, iterations=1) & (
        cv2.dilate((body_main > 0).astype(np.uint8) * 255, kernel5, iterations=1)
    )
    seam_band = np.where((yy >= 700) & (yy <= 822), seam_band, 0).astype(np.uint8)

    hand_inp_mask = cv2.dilate(((hand_clean > 0) & (yy >= 950)).astype(np.uint8) * 255, kernel5, iterations=1)
    total_body_inp = np.maximum(seam_band, hand_inp_mask)
    body_rgb_inp = cv2.inpaint(body_src_rgb, total_body_inp, 14, cv2.INPAINT_TELEA)

    chin_occl_poly = poly_mask(
        (FULL_H, FULL_W),
        [(572, 716), (975, 708), (998, 815), (545, 815)],
        feather=5.0,
    )
    body_final_a = np.maximum(
        cv2.GaussianBlur(body_main.astype(np.float32) / 255.0, (3, 3), 0.6) * base_a,
        chin_occl_poly * 0.99,
    )
    char_sil_below = cv2.morphologyEx((base_a > 0.2).astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel9)
    body_final_a = np.where((hand_clean > 0) & (char_sil_below > 0), np.maximum(body_final_a, base_a), body_final_a)

    body_rgba = np.dstack([body_rgb_inp, np.clip(body_final_a * 255.0, 0, 255).astype(np.uint8)])
    manifest_layers.append(
        save_trimmed_layer("body_torso", body_rgba, z_index=20, group="body", pivot=(765, 1180))
    )

    hand_rgba = np.dstack([base_rgb, np.clip(hand_a * 255.0, 0, 255).astype(np.uint8)])
    manifest_layers.append(
        save_trimmed_layer("right_hand", hand_rgba, z_index=25, group="hand", pivot=(380, 1340))
    )

    # =========================================================================
    # 5. HEAD BASE + FOREHEAD OCCLUSION + SCLERA + MOUTHLESS LOWER FACE
    # =========================================================================
    head_rgb = base_rgb.copy()

    # Forehead reveal zone (strictly above upper eyelashes: left lash y~528, right lash y~510)
    forehead_poly = [
        (560, 295),
        (650, 265),
        (765, 260),
        (885, 275),
        (948, 345),
        (964, 445),
        (952, 498),
        (845, 504),
        (780, 530),
        (700, 530),
        (556, 516),
        (546, 430),
    ]
    # Smooth out the faint brow-bone shadow smudge at (805..858, 455..506) in al_occl so bare forehead gap is pure porcelain!
    smudge_mask = np.zeros((FULL_H, FULL_W), dtype=np.uint8)
    cv2.ellipse(smudge_mask, (830, 482), (28, 22), 0, 0, 360, 255, -1)
    al_occl = cv2.inpaint(al_occl, smudge_mask, 10, cv2.INPAINT_TELEA)

    forehead_blend = poly_mask((FULL_H, FULL_W), forehead_poly, feather=9.0)
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - forehead_blend[:, :, None])
        + al_occl.astype(np.float32) * forehead_blend[:, :, None]
    ).astype(np.uint8)

    # Eye socket sclera & clipping masks
    occl_gray = cv2.cvtColor(al_occl, cv2.COLOR_RGB2GRAY).astype(np.float32)
    occl_sat = al_occl.max(axis=2).astype(np.float32) - al_occl.min(axis=2).astype(np.float32)

    def extract_eye_socket(cx, cy, rx, ry):
        ell = (((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2) <= 1.0
        raw = ell & (occl_gray > 202.0) & (occl_sat < 40.0)
        raw_u8 = cv2.morphologyEx(raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel5)
        nl, lbls, stats, centroids = cv2.connectedComponentsWithStats(raw_u8, 8)
        best = np.zeros_like(raw_u8)
        best_score = -1
        for i in range(1, nl):
            area = stats[i, cv2.CC_STAT_AREA]
            dist_c = np.hypot(centroids[i][0] - cx, centroids[i][1] - cy)
            if area > 400 and dist_c < 35 and area > best_score:
                best_score = area
                best = (lbls == i).astype(np.uint8) * 255
        best = cv2.dilate(best, kernel3, iterations=1)
        return cv2.GaussianBlur(best.astype(np.float32) / 255.0, (5, 5), 1.1)

    socket_left = extract_eye_socket(626, 595, 62, 48)
    socket_right = extract_eye_socket(916, 581, 60, 46)
    eye_socket_union = np.clip(socket_left + socket_right, 0.0, 1.0)

    sclera_replace = cv2.GaussianBlur(
        cv2.dilate((eye_socket_union > 0.25).astype(np.uint8) * 255, kernel5, iterations=1).astype(np.float32) / 255.0,
        (7, 7),
        1.8,
    )
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - sclera_replace[:, :, None])
        + al_occl.astype(np.float32) * sclera_replace[:, :, None]
    ).astype(np.uint8)

    # Erase closed mouth line from head_rgb & extract mouth_closed
    mouth_box_mask = poly_mask((FULL_H, FULL_W), [(728, 703), (846, 703), (846, 734), (728, 734)], feather=2.0)
    mouth_dark = ((mouth_box_mask > 0.2) & (base_rgb.min(axis=2) < 228)).astype(np.uint8) * 255
    mouth_dark = cv2.dilate(mouth_dark, kernel5, iterations=1)
    mouthless_head_rgb = cv2.inpaint(head_rgb, mouth_dark, 8, cv2.INPAINT_TELEA)

    mc_rgb, mc_a = unpremultiply_against_bg(base_rgb, mouthless_head_rgb, min_diff=8.0, full_diff=42.0)
    mc_a = mc_a * mouth_box_mask
    head_rgb = mouthless_head_rgb

    head_base_rgba = np.dstack([head_rgb, np.clip(head_silhouette_a * 255.0, 0, 255).astype(np.uint8)])
    manifest_layers.append(
        save_trimmed_layer("head_base", head_base_rgba, z_index=30, group="head", pivot=(775, 760))
    )

    eye_mask_rgba = np.zeros((FULL_H, FULL_W, 4), dtype=np.uint8)
    eye_mask_rgba[:, :, :3] = 255
    eye_mask_rgba[:, :, 3] = np.clip(eye_socket_union * 255.0, 0, 255).astype(np.uint8)
    manifest_layers.append(
        save_trimmed_layer("eye_clip_mask", eye_mask_rgba, z_index=31, group="mask", pivot=(775, 588))
    )

    # =========================================================================
    # 6. IRISES, SPECULAR HIGHLIGHTS & UPPER LASHES
    # =========================================================================
    def extract_iris_and_highlight(cx: float, cy: float, rx: float, ry: float, hx: float, hy: float, hr: float):
        h_dist = np.hypot(xx - hx, yy - hy)
        bright_white = (base_rgb.min(axis=2) > 228) & (h_dist <= hr + 4.0)
        hl_mask = cv2.GaussianBlur(bright_white.astype(np.float32), (3, 3), 0.65)
        hl_rgba = np.dstack([np.full_like(base_rgb, 255), np.clip(hl_mask * 255.0, 0, 255).astype(np.uint8)])

        iris_ell = np.clip(1.18 - np.sqrt(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2), 0.0, 0.22) / 0.22
        hl_inp_mask = cv2.dilate(bright_white.astype(np.uint8) * 255, kernel5, iterations=1)
        iris_filled_rgb = cv2.inpaint(base_rgb, hl_inp_mask, 6, cv2.INPAINT_TELEA)

        ir_rgb, ir_diff_a = unpremultiply_against_bg(iris_filled_rgb, al_occl, min_diff=12.0, full_diff=46.0)
        core_ell = (((xx - cx) / (rx * 0.80)) ** 2 + ((yy - cy) / (ry * 0.80)) ** 2) <= 1.0
        ir_a = np.maximum(ir_diff_a, core_ell.astype(np.float32) * 0.96) * iris_ell
        lash_cut_y = cy - ry * 0.72
        below_top_lash = np.clip((yy - lash_cut_y) / 7.0, 0.0, 1.0)
        ir_a = ir_a * below_top_lash
        ir_rgba = np.dstack([ir_rgb, np.clip(ir_a * 255.0, 0, 255).astype(np.uint8)])
        return ir_rgba, hl_rgba

    iris_l_rgba, hl_l_rgba = extract_iris_and_highlight(627.0, 596.0, 51.0, 45.0, 667.0, 575.0, 14.0)
    iris_r_rgba, hl_r_rgba = extract_iris_and_highlight(918.0, 581.0, 50.0, 44.0, 955.0, 558.0, 14.0)

    manifest_layers.append(save_trimmed_layer("iris_left", iris_l_rgba, z_index=34, group="iris_l", pivot=(627, 596)))
    manifest_layers.append(save_trimmed_layer("iris_right", iris_r_rgba, z_index=35, group="iris_r", pivot=(918, 581)))
    manifest_layers.append(save_trimmed_layer("highlight_left", hl_l_rgba, z_index=36, group="hl_l", pivot=(667, 575)))
    manifest_layers.append(save_trimmed_layer("highlight_right", hl_r_rgba, z_index=37, group="hl_r", pivot=(955, 558)))

    lash_l_zone = poly_mask((FULL_H, FULL_W), [(538, 522), (698, 526), (695, 592), (655, 565), (585, 566), (540, 602)], feather=2.0)
    lash_r_zone = poly_mask((FULL_H, FULL_W), [(832, 508), (998, 506), (996, 580), (955, 552), (882, 552), (836, 582)], feather=2.0)

    def extract_upper_lash(zone):
        dark_score = np.clip((205.0 - base_rgb.min(axis=2).astype(np.float32)) / 58.0, 0.0, 1.0)
        la = cv2.GaussianBlur(dark_score, (3, 3), 0.5) * zone * (1.0 - np.clip((eye_socket_union - 0.55) * 2.5, 0.0, 1.0))
        return np.dstack([base_rgb, np.clip(la * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("upper_lash_left", extract_upper_lash(lash_l_zone), z_index=40, group="lash_l", pivot=(624, 554)))
    manifest_layers.append(save_trimmed_layer("upper_lash_right", extract_upper_lash(lash_r_zone), z_index=41, group="lash_r", pivot=(916, 538)))

    # =========================================================================
    # 7. EXPRESSION EYELIDS (Expanded slightly outward so 100% of open lash is covered!)
    # =========================================================================
    left_lid_poly = [
        (548, 520),
        (615, 510),
        (704, 526),
        (708, 614),
        (682, 650),
        (578, 652),
        (548, 618),
    ]
    right_lid_poly = [
        (828, 504),
        (915, 496),
        (996, 510),
        (998, 600),
        (974, 638),
        (866, 638),
        (830, 602),
    ]
    lid_mask_l = poly_mask((FULL_H, FULL_W), left_lid_poly, feather=6.0) * head_silhouette_a
    lid_mask_r = poly_mask((FULL_H, FULL_W), right_lid_poly, feather=6.0) * head_silhouette_a

    # Remove bangs tips drawn at top of eye lids on al_blink/al_happy (staying strictly inside face skin x:558..975!)
    true_bang_hair = (wine_score > 28.0) & (g_f < 142.0) & (xx >= 558) & (xx <= 972)
    bang_on_lid_l = cv2.dilate((true_bang_hair & (yy < 556) & (xx < 760)).astype(np.uint8) * 255, kernel5, iterations=1)
    bang_on_lid_r = cv2.dilate((true_bang_hair & (yy < 540) & (xx >= 760)).astype(np.uint8) * 255, kernel5, iterations=1)
    bang_on_lid_u8 = np.maximum(bang_on_lid_l, bang_on_lid_r)

    al_blink_clean = cv2.inpaint(al_blink, bang_on_lid_u8, 7, cv2.INPAINT_TELEA)
    al_happy_clean = cv2.inpaint(al_happy, bang_on_lid_u8, 7, cv2.INPAINT_TELEA)

    manifest_layers.append(save_trimmed_layer("blink_left", np.dstack([al_blink_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=45, group="lid_blink_l", pivot=(624, 592)))
    manifest_layers.append(save_trimmed_layer("blink_right", np.dstack([al_blink_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=46, group="lid_blink_r", pivot=(916, 578)))
    manifest_layers.append(save_trimmed_layer("happy_eye_left", np.dstack([al_happy_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=47, group="lid_happy_l", pivot=(624, 588)))
    manifest_layers.append(save_trimmed_layer("happy_eye_right", np.dstack([al_happy_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=48, group="lid_happy_r", pivot=(916, 574)))

    # =========================================================================
    # 8. MOUTH LAYERS
    # =========================================================================
    manifest_layers.append(
        save_trimmed_layer("mouth_closed", np.dstack([mc_rgb, np.clip(mc_a * 255.0, 0, 255).astype(np.uint8)]), z_index=50, group="mouth_closed", pivot=(786, 718))
    )

    open_mouth_zone = poly_mask((FULL_H, FULL_W), [(715, 690), (856, 690), (856, 774), (715, 774)], feather=3.0)
    mo_rgb, mo_a = unpremultiply_against_bg(al_happy, mouthless_head_rgb, min_diff=9.0, full_diff=36.0)
    mo_core = (open_mouth_zone > 0.5) & (((al_happy[:, :, 0].astype(np.float32) - al_happy[:, :, 1].astype(np.float32)) > 16.0) | (al_happy.min(axis=2) < 226))
    mo_core_closed = cv2.morphologyEx(mo_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel9)
    contours, _ = cv2.findContours(mo_core_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    mo_filled = np.zeros_like(mo_core_closed)
    for cnt in contours:
        if cv2.contourArea(cnt) > 250:
            cv2.drawContours(mo_filled, [cnt], -1, 255, thickness=cv2.FILLED)
    mo_filled_f = cv2.GaussianBlur(mo_filled.astype(np.float32) / 255.0, (3, 3), 0.65)
    mo_final_a = np.maximum(mo_a * open_mouth_zone, mo_filled_f) * open_mouth_zone
    mo_final_rgb = np.where(mo_filled[:, :, None] > 128, al_happy, mo_rgb)
    manifest_layers.append(
        save_trimmed_layer("mouth_open", np.dstack([mo_final_rgb, np.clip(mo_final_a * 255.0, 0, 255).astype(np.uint8)]), z_index=52, group="mouth_open", pivot=(785, 706))
    )

    # =========================================================================
    # 9. FRONT BANGS (Pure wine-red hair + tight 2px hair outline, zero forehead shadow or upper lash leak!)
    # =========================================================================
    bangs_crown_poly = [
        (522, 235),
        (585, 188),
        (745, 178),
        (900, 192),
        (966, 245),
        (968, 515),
        (915, 512),
        (845, 534),
        (760, 560),
        (650, 552),
        (550, 524),
        (520, 390),
    ]
    bangs_outer_zone = poly_mask((FULL_H, FULL_W), bangs_crown_poly, feather=3.5)

    # Core wine-red hair mask (above y=335 inside crown keep bright pink hair highlights intact; exclude right eyebrow tick!)
    is_right_brow_tick = (xx > 835) & (xx < 948) & (yy > 414) & (yy < 446) & (wine_score < 38.0)
    raw_bang_hair = (((wine_score > 28.0) & (g_f < 142.0)) | ((yy < 335) & (wine_score > 18.0))) & (~is_right_brow_tick)
    wine_core = cv2.morphologyEx(raw_bang_hair.astype(np.uint8) * 255, cv2.MORPH_OPEN, kernel3)
    wine_in_bangs = (wine_core > 0) & (bangs_outer_zone > 0.05)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(wine_in_bangs.astype(np.uint8), 8)
    bangs_wine_main = np.zeros((FULL_H, FULL_W), dtype=np.uint8)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 600:
            bangs_wine_main[lbls == i] = 255
    # Close small highlight pinholes above y=340
    upper_closed = cv2.morphologyEx(bangs_wine_main, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    bangs_wine_main = np.where(yy < 345, upper_closed, bangs_wine_main)

    # Allow ONLY 2px outward dilation from bangs_wine_main to capture dark hair ink border (never 9px across bare skin!)
    within_2px_of_wine = cv2.dilate(bangs_wine_main, kernel5, iterations=1) > 0
    # Strictly exclude open-eye upper eyelashes so lashes never ride on bangs!
    not_upper_lash = 1.0 - np.clip((lash_l_zone + lash_r_zone) * 1.4 - 0.35, 0.0, 1.0)

    bangs_unp_rgb, bangs_forehead_a = unpremultiply_against_bg(base_rgb, al_occl, min_diff=16.0, full_diff=54.0)
    bangs_core_f = cv2.GaussianBlur((bangs_wine_main > 0).astype(np.float32), (3, 3), 0.6)
    bangs_tip_a = np.maximum(bangs_core_f, bangs_forehead_a * within_2px_of_wine.astype(np.float32)) * not_upper_lash

    crown_solid_zone = poly_mask(
        (FULL_H, FULL_W),
        [(534, 238), (602, 198), (745, 188), (886, 200), (954, 248), (954, 302), (534, 302)],
        feather=14.0,
    )
    bangs_final_a = np.maximum(bangs_tip_a * bangs_outer_zone, crown_solid_zone * (bangs_wine_main > 0).astype(np.float32)) * head_silhouette_a
    bangs_final_rgb = np.where((forehead_blend[:, :, None] > 0.2) & (bangs_final_a[:, :, None] < 0.9), bangs_unp_rgb, base_rgb)
    bangs_rgba = np.dstack([bangs_final_rgb, np.clip(bangs_final_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(
        save_trimmed_layer("front_bangs", bangs_rgba, z_index=60, group="bangs", pivot=(745, 225))
    )

    # =========================================================================
    # Write manifest.json
    # =========================================================================
    manifest = {
        "name": "Sophie Neuenmuller (A17 Classic Half-Body 2.5D)",
        "canvasWidth": FULL_W,
        "canvasHeight": FULL_H,
        "eyeSockets": {
            "left": {"cx": 627.0, "cy": 595.0, "rx": 54.0, "ry": 44.0, "maxGazeX": 12.0, "maxGazeY": 8.0},
            "right": {"cx": 918.0, "cy": 581.0, "rx": 52.0, "ry": 43.0, "maxGazeX": 12.0, "maxGazeY": 8.0},
        },
        "mouth": {"cx": 785.0, "cy": 715.0, "upperLipY": 705.0},
        "headPivot": {"x": 775.0, "y": 758.0},
        "layers": sorted(manifest_layers, key=lambda x: x["zIndex"]),
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"Exported {len(manifest_layers)} clean layers and manifest.json")

    # =========================================================================
    # Re-run QA Contact Sheet (simulating realistic tip-weighted bangs shear!)
    # =========================================================================
    layer_imgs = {m["id"]: (m, Image.open(os.path.join(WORKSPACE, "web_25d", m["file"])).convert("RGBA")) for m in manifest["layers"]}

    def shear_bangs(im_rgba: Image.Image, meta: dict, tip_dx: float) -> Image.Image:
        """Simulate vertex mesh shear where top crown (y<=250) stays anchored at 0 and tips (y=555) sway by tip_dx."""
        if abs(tip_dx) < 0.1:
            return im_rgba
        arr = np.array(im_rgba)
        h, w = arr.shape[:2]
        gy, gx = np.mgrid[0:h, 0:w].astype(np.float32)
        world_y = gy + meta["y"]
        weight = np.clip((world_y - 255.0) / 300.0, 0.0, 1.0) ** 1.6
        map_x = gx - tip_dx * weight
        map_y = gy
        warped = cv2.remap(arr, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
        return Image.fromarray(warped)

    def render_pose(title, head_dx=0, head_dy=0, gaze_dx=0, gaze_dy=0, bangs_dx=0, back_hair_dx=0, blink_l=0.0, blink_r=0.0, happy_l=0.0, happy_r=0.0, mouth_open=0.0):
        canvas = Image.new("RGBA", (FULL_W, FULL_H), (30, 33, 42, 255))

        def paste_layer(lid, dx=0, dy=0, opacity=1.0, scale_y=1.0, clip_to_eyes=False, custom_im=None):
            if opacity <= 0.01:
                return
            meta, lim = layer_imgs[lid]
            if custom_im is not None:
                lim = custom_im
            if scale_y != 1.0:
                nh = max(2, int(round(lim.height * scale_y)))
                lim = lim.resize((lim.width, nh), Image.Resampling.BICUBIC)
            if opacity < 0.999:
                arr = np.array(lim)
                arr[:, :, 3] = (arr[:, :, 3].astype(np.float32) * opacity).astype(np.uint8)
                lim = Image.fromarray(arr)
            px = int(round(meta["x"] + dx))
            py = int(round(meta["y"] + dy))
            temp = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
            temp.paste(lim, (px, py))
            if clip_to_eyes:
                em_meta, em_im = layer_imgs["eye_clip_mask"]
                em_full = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
                em_full.paste(em_im, (int(round(em_meta["x"] + head_dx)), int(round(em_meta["y"] + head_dy))))
                t_arr = np.array(temp)
                e_arr = np.array(em_full)[:, :, 3].astype(np.float32) / 255.0
                t_arr[:, :, 3] = (t_arr[:, :, 3].astype(np.float32) * e_arr).astype(np.uint8)
                temp = Image.fromarray(t_arr)
            canvas.alpha_composite(temp)

        paste_layer("back_hair_left", head_dx * 0.8 + back_hair_dx, head_dy * 0.8)
        paste_layer("right_hair_loops", head_dx * 1.1 + bangs_dx * 0.6, head_dy)
        paste_layer("body_torso", 0, 0)
        paste_layer("right_hand", -head_dx * 0.15, 0)
        paste_layer("head_base", head_dx, head_dy)

        open_vis_l = 1.0 - max(blink_l, happy_l)
        open_vis_r = 1.0 - max(blink_r, happy_r)
        if open_vis_l > 0.02:
            paste_layer("iris_left", head_dx + gaze_dx, head_dy + gaze_dy, opacity=open_vis_l, clip_to_eyes=True)
            paste_layer("highlight_left", head_dx + gaze_dx * 0.65, head_dy + gaze_dy * 0.65, opacity=open_vis_l, clip_to_eyes=True)
            paste_layer("upper_lash_left", head_dx, head_dy, opacity=open_vis_l)
        if open_vis_r > 0.02:
            paste_layer("iris_right", head_dx + gaze_dx, head_dy + gaze_dy, opacity=open_vis_r, clip_to_eyes=True)
            paste_layer("highlight_right", head_dx + gaze_dx * 0.65, head_dy + gaze_dy * 0.65, opacity=open_vis_r, clip_to_eyes=True)
            paste_layer("upper_lash_right", head_dx, head_dy, opacity=open_vis_r)

        paste_layer("blink_left", head_dx, head_dy, opacity=blink_l)
        paste_layer("blink_right", head_dx, head_dy, opacity=blink_r)
        paste_layer("happy_eye_left", head_dx, head_dy, opacity=happy_l)
        paste_layer("happy_eye_right", head_dx, head_dy, opacity=happy_r)

        if mouth_open < 0.15:
            paste_layer("mouth_closed", head_dx, head_dy, opacity=1.0 - mouth_open / 0.15)
        if mouth_open > 0.05:
            paste_layer("mouth_open", head_dx, head_dy, opacity=min(1.0, mouth_open / 0.2), scale_y=0.25 + 0.75 * mouth_open)

        b_meta, b_im = layer_imgs["front_bangs"]
        paste_layer("front_bangs", head_dx, head_dy, custom_im=shear_bangs(b_im, b_meta, bangs_dx))

        focus = canvas.crop((120, 20, 1240, 1360)).resize((520, 622), Image.Resampling.LANCZOS)
        d = ImageDraw.Draw(focus)
        d.rectangle([(8, 8), (345, 34)], fill=(0, 0, 0, 165))
        d.text((16, 14), title, fill=(140, 255, 200, 255))
        return focus

    p1 = render_pose("1. Idle Neutral (Reconstructed)")
    p2 = render_pose("2. Gaze Left (-11px) + Half Mouth (0.45)", head_dx=-10, head_dy=-4, gaze_dx=-11, gaze_dy=-3, bangs_dx=-8, back_hair_dx=9, mouth_open=0.45)
    p3 = render_pose("3. Natural Blink + Bangs Sway (+12px)", head_dx=12, head_dy=-8, bangs_dx=12, back_hair_dx=-11, blink_l=1.0, blink_r=1.0)
    p4 = render_pose("4. Playful Wink + Full Open Mouth (1.0)", head_dx=8, head_dy=4, gaze_dx=8, gaze_dy=-2, bangs_dx=7, happy_r=1.0, mouth_open=1.0)

    sheet = Image.new("RGBA", (1040, 1244), (20, 22, 28, 255))
    sheet.paste(p1, (0, 0))
    sheet.paste(p2, (520, 0))
    sheet.paste(p3, (0, 622))
    sheet.paste(p4, (520, 622))
    sheet.save(os.path.join(TMP_DIR, "qa_reconstructed_states_v2.png"))
    print("Saved qa_reconstructed_states_v2.png")


if __name__ == "__main__":
    main()
