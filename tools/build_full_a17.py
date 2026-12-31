import json
import os
import cv2
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt

WORKSPACE = r"e:\Sophie Neuenmuller"
SRC_DIR = os.path.join(WORKSPACE, "build_tmp", "a17_full")
SKIN_DIR = os.path.join(WORKSPACE, "web_25d", "assets", "skins", "sophie_a17_full")
LAYERS_DIR = os.path.join(SKIN_DIR, "layers")
MANIFEST_PATH = os.path.join(SKIN_DIR, "manifest.json")
DEPTH_OUT_PATH = os.path.join(SKIN_DIR, "depth_map.png")

os.makedirs(LAYERS_DIR, exist_ok=True)
for old_f in os.listdir(LAYERS_DIR):
    if old_f.endswith(".png"):
        os.remove(os.path.join(LAYERS_DIR, old_f))

FULL_W, FULL_H = 1728, 2304
HEAD_BOX = (532, 110, 1196, 774)  # 664x664 box on 1728x2304 canvas
BG_COLOR = np.array([225.0, 230.0, 236.0], dtype=np.float32)


def fill_transparent_rgb_nearest(rgb: np.ndarray, alpha_f: np.ndarray) -> np.ndarray:
    """Replace hidden RGB under transparent pixels with nearest valid opaque pixel RGB."""
    valid = alpha_f > 0.35
    if not np.any(valid):
        return rgb
    _, indices = distance_transform_edt(~valid, return_indices=True)
    filled = rgb[indices[0], indices[1]]
    return np.where(valid[:, :, None], rgb, filled)


def poly_mask(shape_hw, pts, feather=1.5) -> np.ndarray:
    m = np.zeros(shape_hw, dtype=np.uint8)
    cv2.fillPoly(m, [np.array(pts, dtype=np.int32)], 255)
    mf = m.astype(np.float32) / 255.0
    if feather > 0:
        k = int(max(3, round(feather * 4) | 1))
        mf = cv2.GaussianBlur(mf, (k, k), feather)
    return np.clip(mf, 0.0, 1.0)


def match_skin_tone(patch_rgb: np.ndarray, ref_rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    out = patch_rgb.astype(np.float32).copy()
    ref_f = ref_rgb.astype(np.float32)
    m = mask > 0.5
    if np.sum(m) < 50:
        return patch_rgb
    for c in range(3):
        p_vals = out[:, :, c][m]
        r_vals = ref_f[:, :, c][m]
        p_mean, p_std = p_vals.mean(), max(p_vals.std(), 1.0)
        r_mean, r_std = r_vals.mean(), max(r_vals.std(), 1.0)
        gain = np.clip(r_std / p_std, 0.88, 1.12)
        out[:, :, c] = (out[:, :, c] - p_mean) * gain + r_mean
    return np.clip(out, 0, 255).astype(np.uint8)


def unpremultiply_against_bg(fg_rgb: np.ndarray, bg_rgb: np.ndarray, min_diff=10.0, full_diff=50.0):
    fg_f = fg_rgb.astype(np.float32)
    bg_f = bg_rgb.astype(np.float32)
    dist = np.linalg.norm(fg_f - bg_f, axis=2)
    darkness = np.maximum(0.0, bg_f.mean(axis=2) - fg_f.mean(axis=2))
    score = 0.65 * dist + 0.55 * darkness
    alpha = np.clip((score - min_diff) / (full_diff - min_diff), 0.0, 1.0)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.45)
    safe_a = np.maximum(alpha[:, :, None], 0.22)
    true_rgb = (fg_f - (1.0 - alpha[:, :, None]) * bg_f) / safe_a
    out_rgb = np.where(alpha[:, :, None] < 0.92, true_rgb, fg_f)
    return np.clip(out_rgb, 0, 255).astype(np.uint8), alpha


def extract_clean_fg(rgb: np.ndarray, punch_hair_holes=True, punch_staff_holes=False):
    """
    Extract clean halo-free foreground RGBA from flat #E2E6EC background:
    1. Border-connected flood background detection + enclosed cool-gray background pockets.
    2. Smooth sub-pixel anti-aliased edge ramp + RGB background de-contamination.
    3. Nearest-opaque RGB fill in transparent area.
    """
    h, w = rgb.shape[:2]
    rgb_f = rgb.astype(np.float32)
    corners = np.concatenate(
        [
            rgb_f[:40, :40].reshape(-1, 3),
            rgb_f[:40, -40:].reshape(-1, 3),
            rgb_f[-40:, :40].reshape(-1, 3),
            rgb_f[-40:, -40:].reshape(-1, 3),
        ],
        axis=0,
    )
    bg = np.median(corners, axis=0)

    dist = np.linalg.norm(rgb_f - bg[None, None, :], axis=2)
    cool_bias = rgb_f[:, :, 2] - rgb_f[:, :, 0]  # bg has B - R ~ +11

    bg_cand = (dist < 17.5) & (cool_bias > 2.0)
    bg_u8 = bg_cand.astype(np.uint8)
    _, lbls = cv2.connectedComponents(bg_u8, connectivity=8)

    border_labels = set()
    border_labels.update(np.unique(lbls[0, :]).tolist())
    border_labels.update(np.unique(lbls[-1, :]).tolist())
    border_labels.update(np.unique(lbls[:, 0]).tolist())
    border_labels.update(np.unique(lbls[:, -1]).tolist())
    border_labels.discard(0)

    is_bg = np.isin(lbls, list(border_labels))

    yy, xx = np.mgrid[0:h, 0:w]
    if punch_hair_holes:
        hair_pocket = (yy >= 290) & (yy <= 560) & (xx >= 540) & (xx <= 1060) & (dist < 11.5) & (cool_bias > 5.5)
        is_bg = is_bg | hair_pocket

    if punch_staff_holes:
        staff_pocket = (xx >= 1255) & (xx <= 1385) & (yy >= 448) & (yy <= 695) & (dist < 8.5) & (cool_bias > 7.5)
        is_bg = is_bg | staff_pocket

    bg_dil2 = cv2.dilate(is_bg.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
    rim_zone = bg_dil2 & (~is_bg)

    raw_a = (~is_bg).astype(np.float32)
    rim_ramp = np.clip((dist - 6.5) / 22.0, 0.0, 1.0)
    alpha = np.where(rim_zone, np.minimum(raw_a, rim_ramp), raw_a)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.52)
    alpha = np.where(is_bg & (dist < 9.0), 0.0, alpha)

    fg_bin = (alpha > 0.75).astype(np.uint8) * 255
    eroded = cv2.erode(fg_bin, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
    _, nearest_idx = distance_transform_edt(~eroded, return_indices=True)
    interior_rgb = rgb_f[nearest_idx[0], nearest_idx[1]]

    safe_a = np.maximum(alpha[:, :, None], 0.25)
    unpremult = np.clip((rgb_f - (1.0 - alpha[:, :, None]) * bg[None, None, :]) / safe_a, 0.0, 255.0)
    clean_rim_rgb = 0.55 * unpremult + 0.45 * interior_rgb

    decontam_rgb = np.where((alpha[:, :, None] > 0.01) & (alpha[:, :, None] < 0.94), clean_rim_rgb, rgb_f)
    decontam_u8 = np.clip(decontam_rgb, 0, 255).astype(np.uint8)
    sanitized_rgb = fill_transparent_rgb_nearest(decontam_u8, alpha)
    return sanitized_rgb, alpha


def ecc_align_rgb(ref_rgb: np.ndarray, mov_rgb: np.ndarray, mask_u8: np.ndarray) -> np.ndarray:
    h, w = ref_rgb.shape[:2]
    if mov_rgb.shape[:2] != (h, w):
        mov_rgb = cv2.resize(mov_rgb, (w, h), interpolation=cv2.INTER_LANCZOS4)
    ref_g = cv2.cvtColor(ref_rgb, cv2.COLOR_RGB2GRAY)
    mov_g = cv2.cvtColor(mov_rgb, cv2.COLOR_RGB2GRAY)
    warp = np.eye(2, 3, dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 150, 1e-6)
    cc, warp = cv2.findTransformECC(ref_g, mov_g, warp, cv2.MOTION_AFFINE, criteria, mask_u8, 5)
    aligned = cv2.warpAffine(
        mov_rgb,
        warp,
        (w, h),
        flags=cv2.INTER_LANCZOS4 | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_REPLICATE,
    )
    print(f"  ECC cc={cc:.5f}, dx={warp[0,2]:.3f}, dy={warp[1,2]:.3f}")
    return aligned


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
    Image.fromarray(cropped).save(os.path.join(LAYERS_DIR, fname))

    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    px, py = pivot if pivot is not None else (cx, cy)
    meta = {
        "id": name,
        "file": f"assets/skins/sophie_a17_full/layers/{fname}",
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


def keep_single_closest_cc(mask_u8: np.ndarray, target_cx: float, target_cy: float, min_area=18):
    """Keep ONLY the single connected component closest to (target_cx, target_cy) -> 0 chin-outline ghosts!"""
    nl, lbls, stats, centroids = cv2.connectedComponentsWithStats((mask_u8 > 0).astype(np.uint8), 8)
    best_lbl = -1
    best_score = 1e12
    for i in range(1, nl):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < min_area:
            continue
        cx, cy = centroids[i]
        dist = np.hypot(cx - target_cx, cy - target_cy)
        # Strongly favor proximity to true mouth center and substantial area
        score = dist - min(area, 600) * 0.015
        if dist < 24.0 and score < best_score:
            best_score = score
            best_lbl = i
    out = np.zeros_like(mask_u8)
    if best_lbl > 0:
        out[lbls == best_lbl] = 255
    return out


def main():
    print("1. Loading & ECC-aligning full-body variants (Stage 1A.1 Benchmark)...")
    raw_864 = np.array(Image.open(os.path.join(SRC_DIR, "00_raw_master.jpg")).convert("RGB"))
    h0, w0 = raw_864.shape[:2]
    body_inv_mask = np.zeros((h0, w0), dtype=np.uint8)
    body_inv_mask[70:265, 270:570] = 255
    body_inv_mask[880:1135, 330:540] = 255

    def load_aligned_2x(fname):
        print(f" Aligning {fname}:")
        im = np.array(Image.open(os.path.join(SRC_DIR, fname)).convert("RGB"))
        al = ecc_align_rgb(raw_864, im, body_inv_mask)
        return cv2.resize(al, (FULL_W, FULL_H), interpolation=cv2.INTER_LANCZOS4)

    master_2x = cv2.resize(raw_864, (FULL_W, FULL_H), interpolation=cv2.INTER_LANCZOS4)
    peel1_2x = load_aligned_2x("02_peel1_inner_dress.jpg")
    peel2_2x = load_aligned_2x("02_peel2_pelvis_legs.jpg")
    staff_2x = load_aligned_2x("02_action_staff.jpg")
    book_2x = load_aligned_2x("02_action_book.jpg")
    flask_2x = load_aligned_2x("02_action_flask.jpg")
    behind_2x = load_aligned_2x("02_action_behind.jpg")

    print("2. Loading & ECC-aligning 4K 1024x1024 head & expression patches...")
    hcrop_ref = np.array(Image.open(os.path.join(SRC_DIR, "01_head_crop_for_4k.png")).convert("RGB"))
    head_inv_mask = np.ones((1024, 1024), dtype=np.uint8) * 255
    head_inv_mask[290:675, 325:705] = 0

    def load_head_patch_in_full(fname, match_to=None):
        print(f" Aligning head patch {fname}:")
        im = np.array(Image.open(os.path.join(SRC_DIR, fname)).convert("RGB"))
        al_1024 = ecc_align_rgb(hcrop_ref, im, head_inv_mask)
        if match_to is not None:
            cheek_m = np.zeros((1024, 1024), dtype=np.float32)
            cheek_m[460:540, 355:440] = 1.0
            cheek_m[460:540, 580:665] = 1.0
            al_1024 = match_skin_tone(al_1024, match_to, cheek_m)
        hx0, hy0, hx1, hy1 = HEAD_BOX
        al_664 = cv2.resize(al_1024, (hx1 - hx0, hy1 - hy0), interpolation=cv2.INTER_LANCZOS4)
        return al_1024, al_664

    h4k_1024, h4k_664 = load_head_patch_in_full("02_head_4k.jpg")
    _, hoccl_664 = load_head_patch_in_full("03_head_bare_occl.jpg", match_to=h4k_1024)
    _, hblink_664 = load_head_patch_in_full("03_head_blink.jpg", match_to=h4k_1024)
    _, hhappy_664 = load_head_patch_in_full("03_head_happy_open.jpg", match_to=h4k_1024)
    _, hcat_664 = load_head_patch_in_full("03_head_cat_halfmoon.jpg", match_to=h4k_1024)
    _, hstar_664 = load_head_patch_in_full("03_head_o_starry.jpg", match_to=h4k_1024)
    _, hpout_664 = load_head_patch_in_full("03_head_pout_sweat.jpg", match_to=h4k_1024)

    hx0, hy0, hx1, hy1 = HEAD_BOX
    fuse_mask = poly_mask(
        (hy1 - hy0, hx1 - hx0),
        [(24, 18), (640, 18), (640, 515), (535, 585), (125, 585), (24, 515)],
        feather=14.0,
    )
    master_fused = master_2x.copy()
    roi_m = master_fused[hy0:hy1, hx0:hx1].astype(np.float32)
    master_fused[hy0:hy1, hx0:hx1] = np.clip(
        roi_m * (1.0 - fuse_mask[:, :, None]) + h4k_664.astype(np.float32) * fuse_mask[:, :, None],
        0,
        255,
    ).astype(np.uint8)

    def embed_head_664(patch_664):
        full = master_fused.copy()
        full[hy0:hy1, hx0:hx1] = np.clip(
            master_2x[hy0:hy1, hx0:hx1].astype(np.float32) * (1.0 - fuse_mask[:, :, None])
            + patch_664.astype(np.float32) * fuse_mask[:, :, None],
            0,
            255,
        ).astype(np.uint8)
        return full

    occl_full_raw = embed_head_664(hoccl_664)
    blink_full_raw = embed_head_664(hblink_664)
    happy_full_raw = embed_head_664(hhappy_664)
    cat_full_raw = embed_head_664(hcat_664)
    star_full_raw = embed_head_664(hstar_664)
    pout_full_raw = embed_head_664(hpout_664)

    print("3. Running background de-fringing & hidden-RGB sanitization...")
    base_rgb, base_a = extract_clean_fg(master_fused, punch_hair_holes=True)
    peel1_rgb, peel1_a = extract_clean_fg(peel1_2x, punch_hair_holes=True)
    peel2_rgb, peel2_a = extract_clean_fg(peel2_2x, punch_hair_holes=True)
    staff_rgb, staff_a = extract_clean_fg(staff_2x, punch_hair_holes=True, punch_staff_holes=True)
    book_rgb, book_a = extract_clean_fg(book_2x, punch_hair_holes=True)
    flask_rgb, flask_a = extract_clean_fg(flask_2x, punch_hair_holes=True)
    behind_rgb, behind_a = extract_clean_fg(behind_2x, punch_hair_holes=True)

    occl_rgb = fill_transparent_rgb_nearest(occl_full_raw, base_a)
    blink_rgb = fill_transparent_rgb_nearest(blink_full_raw, base_a)
    happy_rgb = fill_transparent_rgb_nearest(happy_full_raw, base_a)
    cat_rgb = fill_transparent_rgb_nearest(cat_full_raw, base_a)
    star_rgb = fill_transparent_rgb_nearest(star_full_raw, base_a)
    pout_rgb = fill_transparent_rgb_nearest(pout_full_raw, base_a)

    fg_u8 = (base_a > 0.5).astype(np.uint8) * 255
    outer_rim = (fg_u8 > 0) & (cv2.erode(fg_u8, np.ones((3, 3), np.uint8), iterations=1) == 0)
    bright_rim = outer_rim & (base_rgb.mean(axis=2) > 220)
    print(f"  Outer rim bright>220 pixel ratio: {100.0 * bright_rim.sum() / max(1, outer_rim.sum()):.2f}%")

    yy, xx = np.mgrid[0:FULL_H, 0:FULL_W]
    kernel3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    kernel5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    kernel7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    kernel9 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

    r_f = base_rgb[:, :, 0].astype(np.float32)
    g_f = base_rgb[:, :, 1].astype(np.float32)
    b_f = base_rgb[:, :, 2].astype(np.float32)
    wine_score = (r_f - g_f) - 0.65 * np.maximum(0.0, g_f - b_f)

    manifest_layers = []

    def keep_largest_cc(alpha_f, min_area=1500):
        u8 = (alpha_f > 0.15).astype(np.uint8)
        nl, lbls, stats, _ = cv2.connectedComponentsWithStats(u8, 8)
        keep = np.zeros_like(u8)
        for i in range(1, nl):
            if stats[i, cv2.CC_STAT_AREA] >= min_area:
                keep[lbls == i] = 1
        return cv2.GaussianBlur(alpha_f * keep, (3, 3), 0.45)

    # =========================================================================
    # LAYER 1: BACK HAIR LEFT (Viewer-left flying side ponytail, z=10)
    # =========================================================================
    scarf_left_zone = poly_mask(
        (FULL_H, FULL_W),
        [(640, 150), (860, 150), (775, 290), (718, 360), (645, 290)],
        feather=1.2,
    )
    is_left_scarf = (scarf_left_zone > 0.35) & (wine_score < 32.0)

    ponytail_poly = [
        (540, 305),
        (692, 315),
        (724, 356),
        (732, 412),
        (725, 472),
        (706, 504),
        (540, 504),
    ]
    pt_zone = poly_mask((FULL_H, FULL_W), ponytail_poly, feather=1.2)
    pt_vis_a = pt_zone * (1.0 - is_left_scarf.astype(np.float32)) * base_a

    pt_root_ext = poly_mask(
        (FULL_H, FULL_W),
        [(695, 340), (756, 352), (758, 468), (712, 480)],
        feather=4.5,
    )
    pt_root_rgb = base_rgb.copy()
    non_wine = ((pt_root_ext > 0.1) & (wine_score < 24.0)).astype(np.uint8) * 255
    pt_root_rgb = cv2.inpaint(pt_root_rgb, non_wine, 10, cv2.INPAINT_TELEA)
    pt_total_a = np.maximum(pt_vis_a, pt_root_ext * 0.96)
    pt_final_rgb = np.where(pt_vis_a[:, :, None] > 0.5, base_rgb, pt_root_rgb)
    manifest_layers.append(
        save_trimmed_layer(
            "back_hair_left",
            np.dstack([pt_final_rgb, np.clip(pt_total_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=10,
            group="back_hair",
            pivot=(724, 382),
        )
    )

    # =========================================================================
    # LAYER 2: HEAD SILHOUETTE MASK
    # =========================================================================
    jaw_poly = [
        (750, 395),
        (757, 450),
        (782, 484),
        (824, 506),
        (863, 515),
        (902, 506),
        (944, 484),
        (969, 450),
        (976, 395),
    ]
    face_jaw_mask = poly_mask((FULL_H, FULL_W), jaw_poly, feather=1.0)
    is_teal_collar = (g_f > r_f + 8.0) & (b_f > r_f + 18.0) & (yy > 496)
    is_gold_collar_rim = (yy > 502) & ((xx < 790) | (xx > 936)) & (r_f > 175.0) & (g_f > 145.0) & ((g_f - b_f) > 28.0)
    hair_lower_zone = poly_mask(
        (FULL_H, FULL_W),
        [(690, 355), (1085, 355), (1085, 532), (972, 530), (955, 502), (772, 502), (754, 532), (690, 532)],
        feather=1.2,
    )
    is_lower_hair = (hair_lower_zone > 0.3) & (~is_teal_collar) & (~is_gold_collar_rim)
    upper_head_box = (yy <= 472).astype(np.float32)

    raw_head_mask = np.clip(np.maximum(face_jaw_mask, np.maximum(upper_head_box, is_lower_hair.astype(np.float32))), 0.0, 1.0)
    head_silhouette_a = np.clip(raw_head_mask - pt_zone * (1.0 - is_left_scarf.astype(np.float32)), 0.0, 1.0) * base_a
    head_silhouette_a = keep_largest_cc(head_silhouette_a, min_area=600) * base_a

    # =========================================================================
    # LAYER 3: CONTINUOUS UNBROKEN LEGS & BOOTS (Peel 2, z=12)
    # =========================================================================
    legs_zone = poly_mask(
        (FULL_H, FULL_W),
        [(660, 910), (1068, 910), (1120, 2280), (610, 2280)],
        feather=3.0,
    )
    legs_a = peel2_a * legs_zone
    manifest_layers.append(
        save_trimmed_layer(
            "legs_and_boots",
            np.dstack([peel2_rgb, np.clip(legs_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=12,
            group="legs",
            pivot=(864, 2235),
        )
    )

    # =========================================================================
    # LAYER 4: SKIRT RED — EXACT SCALLOPED FRILL CUTOFF (0.00% THIGH SKIN!)
    # =========================================================================
    p1_r = peel1_rgb[:, :, 0].astype(np.float32)
    p1_g = peel1_rgb[:, :, 1].astype(np.float32)
    p1_b = peel1_rgb[:, :, 2].astype(np.float32)

    # Benchmark Guardrail: On Peel 1 below y=1335, pink shaded thigh skin has R-G > 36 and G-B < 8.5 and R > 205,
    # whereas the cream-gold lower pleated frill has warm yellow-cream tint (G-B >= 10) + dark-brown scalloped bottom hem!
    true_pink_thigh = (yy >= 1335) & (peel1_a > 0.3) & ((p1_r - p1_g) > 36.0) & ((p1_g - p1_b) < 8.5) & (p1_r > 205.0)
    # Expand horizontally by 13px (height=1 so we NEVER encroach upward into the frill hem!) to cover the 3px vertical dark thigh outlines!
    thigh_horiz = cv2.dilate(true_pink_thigh.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_RECT, (27, 1)), iterations=1) > 0
    # Propagate downward along each column: once thigh skin starts at y0(x), every pixel >= y0(x) in that column is strictly thigh, NOT skirt!
    thigh_below = np.maximum.accumulate(thigh_horiz.astype(np.uint8), axis=0) > 0

    skirt_raw = (peel1_a > 0.25) & (yy >= 895) & (yy <= 1372) & (~thigh_below)
    skirt_u8 = cv2.morphologyEx(skirt_raw.astype(np.uint8) * 255, cv2.MORPH_OPEN, kernel3)
    skirt_a = keep_largest_cc(skirt_u8.astype(np.float32) / 255.0, min_area=4000) * peel1_a
    # Also ensure zero bleed onto thigh_below after 1px blur
    skirt_a *= cv2.GaussianBlur((~thigh_below).astype(np.float32), (3, 3), 0.55)

    # Assert 0 pink thigh skin pixels remain inside skirt_red!
    leaked_thigh_px = int(((skirt_a > 0.2) & true_pink_thigh).sum())
    print(f"  [QA] skirt_red leaked pink thigh pixels: {leaked_thigh_px} (must be 0)")
    assert leaked_thigh_px == 0, f"Found {leaked_thigh_px} thigh pixels in skirt_red!"

    manifest_layers.append(
        save_trimmed_layer(
            "skirt_red",
            np.dstack([peel1_rgb, np.clip(skirt_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=16,
            group="skirt",
            pivot=(864, 925),
        )
    )

    # Soft dynamic semi-transparent cast shadow of scalloped skirt hem onto continuous Peel 2 thighs (z=14)
    M_drop = np.float32([[1, 0, 0], [0, 1, 20]])
    shifted_skirt = cv2.warpAffine(skirt_a, M_drop, (FULL_W, FULL_H))
    thigh_shadow_a = cv2.GaussianBlur(shifted_skirt, (25, 25), 7.5) * legs_a * (1.0 - skirt_a * 0.92) * 0.21
    thigh_shadow_zone = ((yy >= 1310) & (yy <= 1435)).astype(np.float32)
    thigh_shadow_a *= cv2.GaussianBlur(thigh_shadow_zone, (19, 19), 5.0)
    shadow_plum_rgb = np.full((FULL_H, FULL_W, 3), [138, 82, 92], dtype=np.uint8)
    manifest_layers.append(
        save_trimmed_layer(
            "skirt_cast_shadow",
            np.dstack([shadow_plum_rgb, np.clip(thigh_shadow_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=14,
            group="skirt_shadow",
            pivot=(864, 1355),
        )
    )

    # =========================================================================
    # LAYER 5: WHALE PENDANT & TORSO INNER (Neck + Blouse + Corset, z=18 & z=21)
    # =========================================================================
    pendant_zone = poly_mask(
        (FULL_H, FULL_W),
        [(816, 540), (912, 540), (925, 592), (915, 622), (812, 622), (806, 588)],
        feather=1.0,
    )
    chest_skin_dist = np.linalg.norm(base_rgb.astype(np.float32) - np.array([251.0, 232.0, 226.0]), axis=2)
    pendant_core = (pendant_zone > 0.4) & (chest_skin_dist > 25.0)
    pendant_u8 = cv2.morphologyEx(pendant_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel3)
    pendant_a = cv2.GaussianBlur(pendant_u8.astype(np.float32) / 255.0, (3, 3), 0.55) * pendant_zone * base_a
    manifest_layers.append(
        save_trimmed_layer(
            "whale_pendant",
            np.dstack([base_rgb, np.clip(pendant_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=21,
            group="pendant",
            pivot=(863, 550),
        )
    )

    torso_rgb = peel1_rgb.copy()
    neck_chest_patch_mask = poly_mask(
        (FULL_H, FULL_W),
        [(805, 505), (922, 505), (930, 625), (798, 625)],
        feather=5.0,
    )
    pendant_inp = cv2.dilate((pendant_u8 > 0).astype(np.uint8) * 255, kernel5, iterations=1)
    master_no_pendant = cv2.inpaint(base_rgb, pendant_inp, 10, cv2.INPAINT_TELEA)
    torso_rgb = np.clip(
        torso_rgb.astype(np.float32) * (1.0 - neck_chest_patch_mask[:, :, None])
        + master_no_pendant.astype(np.float32) * neck_chest_patch_mask[:, :, None],
        0,
        255,
    ).astype(np.uint8)

    neck_sample = base_rgb[515:525, 836:890].reshape(-1, 3).astype(np.float32)
    neck_median = np.median(neck_sample, axis=0)
    chin_shave = cv2.dilate((head_silhouette_a > 0.04).astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21)), iterations=1) > 0
    upper_neck_box = (xx >= 792) & (xx <= 936) & (yy >= 482) & (yy <= 536)
    need_neck_fill = upper_neck_box & (chin_shave | (peel1_a < 0.5))
    shade_grad = 1.0 - 0.09 * np.clip((522.0 - yy) / 42.0, 0.0, 1.0)
    synth_neck_rgb = np.clip(neck_median[None, None, :] * shade_grad[:, :, None], 0, 255).astype(np.uint8)
    torso_rgb = np.where(need_neck_fill[:, :, None], synth_neck_rgb, torso_rgb)
    seam_neck = cv2.dilate(need_neck_fill.astype(np.uint8) * 255, kernel3, iterations=1) & (~need_neck_fill) & (yy >= 505) & (yy <= 538)
    torso_rgb = cv2.inpaint(torso_rgb, seam_neck.astype(np.uint8) * 255, 5, cv2.INPAINT_TELEA)

    torso_keep_poly = poly_mask(
        (FULL_H, FULL_W),
        [
            (794, 484),
            (934, 484),
            (938, 545),
            (994, 574),
            (1002, 706),
            (1055, 735),
            (1055, 945),
            (920, 992),
            (864, 962),
            (808, 992),
            (673, 945),
            (673, 735),
            (726, 706),
            (734, 574),
            (790, 545),
        ],
        feather=2.5,
    )
    neck_ext_a = poly_mask((FULL_H, FULL_W), [(794, 485), (934, 485), (938, 545), (790, 545)], feather=3.0)
    torso_a = np.maximum(peel1_a * torso_keep_poly, neck_ext_a * 0.99)
    torso_a = np.where(yy < 482, 0.0, torso_a)

    manifest_layers.append(
        save_trimmed_layer(
            "torso_inner",
            np.dstack([torso_rgb, np.clip(torso_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=18,
            group="torso",
            pivot=(864, 910),
        )
    )

    # =========================================================================
    # LAYER 6: UNBROKEN NOTCH-FREE COAT PANELS + 5 ACTION POSTURES + RIGID PROPS
    # =========================================================================
    # Use 02_action_behind.jpg below y=915 for coat_front_left/right so the outer flared coat edges have ZERO y=1190 sleeve-cut notch!
    behind_lower_blend = np.clip((yy - 880.0) / 45.0, 0.0, 1.0)
    coat_src_rgb = np.clip(
        base_rgb.astype(np.float32) * (1.0 - behind_lower_blend[:, :, None])
        + behind_rgb.astype(np.float32) * behind_lower_blend[:, :, None],
        0,
        255,
    ).astype(np.uint8)

    left_arm_upper_cut = poly_mask(
        (FULL_H, FULL_W),
        [(280, 560), (696, 578), (704, 650), (698, 760), (691, 855), (668, 920), (280, 920)],
        feather=1.0,
    )
    right_arm_upper_cut = poly_mask(
        (FULL_H, FULL_W),
        [(1032, 578), (1448, 560), (1448, 920), (1060, 920), (1035, 855), (1028, 760), (1024, 650)],
        feather=1.0,
    )
    coat_src_a = base_a * (1.0 - behind_lower_blend) * (1.0 - np.clip(left_arm_upper_cut + right_arm_upper_cut, 0.0, 1.0)) + behind_a * behind_lower_blend

    # Only trim coat strictly inside torso_inner's neck width (x=828..898, y<506) so collar & inner hair meet neck with ZERO gap!
    chin_only_trim = ((xx >= 828) & (xx <= 898) & (yy < 506)).astype(np.float32)
    coat_armless_a = coat_src_a * (1.0 - chin_only_trim) * ((yy >= 492) & (yy <= 1648)).astype(np.float32)

    coat_front_left_inner = poly_mask(
        (FULL_H, FULL_W),
        [
            (340, 495),
            (826, 495),
            (824, 540),
            (772, 595),
            (758, 705),
            (750, 865),
            (716, 1060),
            (672, 1280),
            (638, 1470),
            (620, 1640),
            (340, 1640),
        ],
        feather=1.2,
    )
    coat_front_right_inner = poly_mask(
        (FULL_H, FULL_W),
        [
            (902, 495),
            (1390, 495),
            (1390, 1640),
            (1108, 1640),
            (1090, 1470),
            (1056, 1280),
            (1012, 1060),
            (978, 865),
            (970, 705),
            (956, 595),
            (904, 540),
        ],
        feather=1.2,
    )

    cfl_a = keep_largest_cc(coat_armless_a * coat_front_left_inner)
    cfr_a = keep_largest_cc(coat_armless_a * coat_front_right_inner)
    coat_panels_union = np.clip(cfl_a + cfr_a, 0.0, 1.0)
    # Dilate coat panel mask slightly below y=910 to carve exact notch-free arm masks against the true coat outer silhouette!
    true_coat_body_below_900 = cv2.GaussianBlur(
        (cv2.dilate(((coat_panels_union > 0.35) & (yy > 900)).astype(np.uint8) * 255, kernel3, iterations=1) > 0).astype(np.float32),
        (3, 3),
        0.5,
    )

    def build_arm_with_shoulder_tab(src_rgb, src_a, zone_mask, is_left: bool):
        vis_a = src_a * zone_mask
        sx0, sx1 = (686, 722) if is_left else (1006, 1042)
        tab_poly = poly_mask(
            (FULL_H, FULL_W),
            [(sx0, 586), (sx1, 594), (sx1, 795), (sx0, 795)],
            feather=4.5,
        )
        sample_box = src_rgb[650:730, 635:675] if is_left else src_rgb[650:730, 1052:1092]
        teal_med = np.median(sample_box.reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
        arm_rgb = np.where((vis_a[:, :, None] < 0.45) & (tab_poly[:, :, None] > 0.05), teal_med[None, None, :], src_rgb)
        total_a = np.maximum(vis_a, tab_poly * 0.96 * (src_a > 0.2).astype(np.float32))
        return np.dstack([arm_rgb, np.clip(total_a * 255.0, 0, 255).astype(np.uint8)])

    # 1) ACTION: IDLE ARMS (carved cleanly outside true_coat_body_below_900!)
    left_idle_zone = poly_mask(
        (FULL_H, FULL_W),
        [(280, 560), (696, 578), (704, 650), (698, 760), (691, 855), (672, 920), (620, 1210), (280, 1210)],
        feather=1.0,
    ) * (1.0 - true_coat_body_below_900)
    right_idle_zone = poly_mask(
        (FULL_H, FULL_W),
        [(1032, 578), (1448, 560), (1448, 1210), (1108, 1210), (1056, 920), (1035, 855), (1028, 760), (1024, 650)],
        feather=1.0,
    ) * (1.0 - true_coat_body_below_900)

    manifest_layers.append(
        save_trimmed_layer(
            "arm_idle_left",
            build_arm_with_shoulder_tab(base_rgb, base_a, left_idle_zone, is_left=True),
            z_index=22,
            group="arm_l",
            pivot=(702, 608),
            extra={"actionMode": "idle"},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_idle_right",
            build_arm_with_shoulder_tab(base_rgb, base_a, right_idle_zone, is_left=False),
            z_index=23,
            group="arm_r",
            pivot=(1026, 608),
            extra={"actionMode": "idle"},
        )
    )

    # 2) ACTION: HANDS BEHIND BACK (tucked upper sleeves behind coat_front_left/right!)
    behind_left_zone = poly_mask(
        (FULL_H, FULL_W),
        [(600, 575), (698, 578), (708, 660), (704, 920), (600, 920)],
        feather=1.2,
    )
    behind_right_zone = poly_mask(
        (FULL_H, FULL_W),
        [(1030, 578), (1128, 575), (1128, 920), (1024, 920), (1020, 660)],
        feather=1.2,
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_behind_left",
            build_arm_with_shoulder_tab(behind_rgb, behind_a, behind_left_zone, is_left=True),
            z_index=22,
            group="arm_l_behind",
            pivot=(702, 608),
            extra={"actionMode": "behind"},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_behind_right",
            build_arm_with_shoulder_tab(behind_rgb, behind_a, behind_right_zone, is_left=False),
            z_index=23,
            group="arm_r_behind",
            pivot=(1026, 608),
            extra={"actionMode": "behind"},
        )
    )

    # 3) ACTION: STAFF — SPLIT INTO SOFT SLEEVE (arm_staff_sleeve_right) + 100% RIGID STAFF PROP (prop_alchemy_staff)!
    staff_left_zone = poly_mask(
        (FULL_H, FULL_W),
        [(280, 560), (696, 578), (704, 650), (696, 760), (686, 875), (650, 970), (585, 1210), (280, 1210)],
        feather=1.0,
    ) * (1.0 - true_coat_body_below_900)
    manifest_layers.append(
        save_trimmed_layer(
            "arm_staff_left",
            build_arm_with_shoulder_tab(staff_rgb, staff_a, staff_left_zone, is_left=True),
            z_index=22,
            group="arm_l_staff",
            pivot=(702, 608),
            extra={"actionMode": "staff"},
        )
    )

    # Clean curve separating the raised teal sleeve + wide white cuff (left of wrist x~1295..1330) from the gripping hand + complete staff!
    # Notice: at y=700..855, white cuff outer ring ends around x=1295..1335 while gripping hand + staff shaft sit at x>=1295 (and above y=695 or below y=920, 100% of x>1060 is the staff!).
    staff_prop_poly = poly_mask(
        (FULL_H, FULL_W),
        [
            (1055, 35),
            (1715, 35),
            (1715, 1855),
            (1365, 1855),
            (1355, 965),
            (1332, 835),
            (1292, 768),
            (1284, 712),
            (1250, 650),
            (1055, 540),
        ],
        feather=1.2,
    )
    staff_all_right_zone = poly_mask(
        (FULL_H, FULL_W),
        [
            (1022, 35),
            (1715, 35),
            (1715, 1855),
            (1365, 1855),
            (1365, 980),
            (1140, 980),
            (1042, 885),
            (1022, 815),
            (1024, 650),
            (1032, 578),
        ],
        feather=1.0,
    )

    prop_staff_a = keep_largest_cc(staff_a * staff_prop_poly, min_area=2000)
    sleeve_staff_zone = np.clip(staff_all_right_zone * (1.0 - staff_prop_poly * 0.96), 0.0, 1.0)
    sleeve_staff_rgba = build_arm_with_shoulder_tab(staff_rgb, staff_a, sleeve_staff_zone, is_left=False)

    # Extend cuff inner opening 16px rightward under wrist grip (1315, 755) with authentic lavender-gray cuff hollow shade so wrist rotation NEVER opens a gap!
    cuff_hollow_poly = poly_mask(
        (FULL_H, FULL_W),
        [(1272, 716), (1344, 720), (1350, 825), (1280, 835)],
        feather=3.5,
    ) * staff_a
    cuff_shade_med = np.median(staff_rgb[785:845, 1305:1345].reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
    sl_rgb = sleeve_staff_rgba[:, :, :3]
    sl_a = sleeve_staff_rgba[:, :, 3].astype(np.float32) / 255.0
    sl_rgb = np.where((sl_a[:, :, None] < 0.45) & (cuff_hollow_poly[:, :, None] > 0.05), cuff_shade_med[None, None, :], sl_rgb)
    sl_a = np.maximum(sl_a, cuff_hollow_poly * 0.96)

    manifest_layers.append(
        save_trimmed_layer(
            "arm_staff_sleeve_right",
            np.dstack([sl_rgb, np.clip(sl_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=23,
            group="arm_r_staff",
            pivot=(1026, 612),
            extra={"actionMode": "staff", "wristX": 1335.0, "wristY": 752.0},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "prop_alchemy_staff",
            np.dstack([staff_rgb, np.clip(prop_staff_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=27,
            group="prop_staff",
            pivot=(1335, 752),
            extra={"actionMode": "staff", "rigid": True, "orbTipX": 1306.0, "orbTipY": 314.0, "wristX": 1335.0, "wristY": 752.0},
        )
    )

    # 4) ACTION: GLOWING ALCHEMY FLASK — SPLIT INTO LEFT ARM + RIGHT SLEEVE + 100% RIGID FLASK PROP!
    flask_left_zone = poly_mask(
        (FULL_H, FULL_W),
        [(360, 560), (696, 578), (704, 650), (696, 760), (686, 875), (650, 970), (575, 1275), (360, 1275)],
        feather=1.0,
    ) * (1.0 - true_coat_body_below_900)
    manifest_layers.append(
        save_trimmed_layer(
            "arm_flask_left",
            build_arm_with_shoulder_tab(flask_rgb, flask_a, flask_left_zone, is_left=True),
            z_index=22,
            group="arm_l_flask",
            pivot=(702, 608),
            extra={"actionMode": "flask"},
        )
    )

    flask_prop_poly = poly_mask(
        (FULL_H, FULL_W),
        [
            (1225, 480),
            (1450, 480),
            (1450, 805),
            (1315, 805),
            (1265, 765),
            (1235, 705),
            (1228, 630),
        ],
        feather=1.2,
    )
    flask_all_right_zone = poly_mask(
        (FULL_H, FULL_W),
        [
            (1032, 578),
            (1220, 480),
            (1450, 480),
            (1450, 945),
            (1135, 945),
            (1042, 875),
            (1022, 805),
            (1024, 650),
        ],
        feather=1.0,
    ) * (1.0 - true_coat_body_below_900)

    prop_flask_a = keep_largest_cc(flask_a * flask_prop_poly, min_area=1200)
    sleeve_flask_zone = np.clip(flask_all_right_zone * (1.0 - flask_prop_poly * 0.95), 0.0, 1.0)
    sleeve_flask_rgba = build_arm_with_shoulder_tab(flask_rgb, flask_a, sleeve_flask_zone, is_left=False)

    fl_hollow_poly = poly_mask(
        (FULL_H, FULL_W),
        [(1222, 680), (1292, 695), (1295, 785), (1228, 785)],
        feather=3.5,
    ) * flask_a
    fl_shade_med = np.median(flask_rgb[720:780, 1230:1265].reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
    fsl_rgb = sleeve_flask_rgba[:, :, :3]
    fsl_a = sleeve_flask_rgba[:, :, 3].astype(np.float32) / 255.0
    fsl_rgb = np.where((fsl_a[:, :, None] < 0.45) & (fl_hollow_poly[:, :, None] > 0.05), fl_shade_med[None, None, :], fsl_rgb)
    fsl_a = np.maximum(fsl_a, fl_hollow_poly * 0.96)

    manifest_layers.append(
        save_trimmed_layer(
            "arm_flask_sleeve_right",
            np.dstack([fsl_rgb, np.clip(fsl_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=23,
            group="arm_r_flask",
            pivot=(1026, 610),
            extra={"actionMode": "flask", "wristX": 1265.0, "wristY": 725.0},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "prop_alchemy_flask",
            np.dstack([flask_rgb, np.clip(prop_flask_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=27,
            group="prop_flask",
            pivot=(1265, 725),
            extra={"actionMode": "flask", "rigid": True, "flaskBulbX": 1332.0, "flaskBulbY": 698.0, "flaskMouthX": 1296.0, "flaskMouthY": 556.0, "wristX": 1265.0, "wristY": 725.0},
        )
    )

    # 5) ACTION: READING ALCHEMY RECIPE BOOK
    book_upper_sleeves = poly_mask(
        (FULL_H, FULL_W),
        [
            (694, 580),
            (716, 586),
            (736, 710),
            (992, 710),
            (1012, 586),
            (1034, 580),
            (1176, 860),
            (1172, 1028),
            (995, 1028),
            (960, 935),
            (768, 935),
            (733, 1028),
            (554, 1028),
            (550, 860),
        ],
        feather=1.5,
    )
    diff_book_master = np.linalg.norm(book_rgb.astype(np.float32) - base_rgb.astype(np.float32), axis=2)
    book_center_poly = poly_mask(
        (FULL_H, FULL_W),
        [(678, 692), (864, 736), (1048, 692), (1035, 922), (864, 956), (692, 922)],
        feather=1.2,
    )
    book_outer_sleeves = (book_upper_sleeves > 0.3) & (book_a > 0.25) & (
        (diff_book_master > 15.0) | (xx < 706) | (xx > 1022) | (book_center_poly > 0.35)
    )
    book_u8 = cv2.morphologyEx(book_outer_sleeves.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel9)
    book_layer_a = keep_largest_cc(book_u8.astype(np.float32) / 255.0, min_area=2000) * book_a
    manifest_layers.append(
        save_trimmed_layer(
            "arms_reading_book",
            np.dstack([book_rgb, np.clip(book_layer_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=28,
            group="arms_book",
            pivot=(864, 835),
            extra={"actionMode": "book"},
        )
    )

    # Save Notch-Free Outer Coat Front Panels (z=25, 26)
    manifest_layers.append(
        save_trimmed_layer(
            "coat_front_left",
            np.dstack([coat_src_rgb, np.clip(cfl_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=25,
            group="coat_l",
            pivot=(755, 585),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "coat_front_right",
            np.dstack([coat_src_rgb, np.clip(cfr_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=26,
            group="coat_r",
            pivot=(973, 585),
        )
    )

    # Coat Lapel Cast Shadow onto Corset & Skirt (z=20)
    M_in_l = np.float32([[1, 0, 16], [0, 1, 8]])
    M_in_r = np.float32([[1, 0, -16], [0, 1, 8]])
    coat_sh_raw = np.maximum(
        cv2.warpAffine(cfl_a, M_in_l, (FULL_W, FULL_H)),
        cv2.warpAffine(cfr_a, M_in_r, (FULL_W, FULL_H)),
    )
    inner_receiver = np.clip(torso_a + skirt_a, 0.0, 1.0) * ((yy >= 585) & (yy <= 1365)).astype(np.float32)
    coat_shadow_a = cv2.GaussianBlur(coat_sh_raw, (21, 21), 6.0) * inner_receiver * (1.0 - np.clip(cfl_a + cfr_a, 0, 1) * 0.7) * 0.22
    manifest_layers.append(
        save_trimmed_layer(
            "coat_shadow_inner",
            np.dstack([np.full((FULL_H, FULL_W, 3), [52, 42, 62], dtype=np.uint8), np.clip(coat_shadow_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=20,
            group="coat_shadow",
            pivot=(864, 920),
        )
    )

    # Smooth Curved Coat Back Hem Lining (z=5, follows a natural curved arc tucked cleanly inside front coat panels!)
    beige_lining_med = np.median(behind_rgb[1355:1395, 650:685].reshape(-1, 3).astype(np.float32), axis=0)
    navy_border_med = np.median(behind_rgb[1415:1430, 645:685].reshape(-1, 3).astype(np.float32), axis=0)
    # Natural upward-arching back coat curve matching master_fused (y=1432 at sides -> y=1426 at center, tucked strictly inside x=640..1088)
    arc_pts = [(646, 1150), (1082, 1150)]
    for u in np.linspace(1.0, -1.0, 21):
        ax = 864.0 + u * 234.0
        ay = 1428.0 + (u * u) * 18.0
        arc_pts.append((ax, ay))
    back_hem_poly = poly_mask((FULL_H, FULL_W), arc_pts, feather=2.0)
    hem_curve_y = 1400.0 + ((xx - 864.0) / 234.0) ** 2 * 18.0
    is_bottom_trim = np.clip((yy - hem_curve_y) / 8.0, 0.0, 1.0)[:, :, None]
    fold_wave = (0.93 + 0.07 * np.cos((xx - 864.0) / 42.0))[:, :, None]
    synth_back_rgb = np.clip(
        (beige_lining_med[None, None, :] * (1.0 - is_bottom_trim) + navy_border_med[None, None, :] * is_bottom_trim) * fold_wave,
        0,
        255,
    ).astype(np.uint8)
    vis_back = (yy >= 1300) & (yy <= 1460) & (behind_a > 0.5) & (legs_a < 0.25) & (skirt_a < 0.25) & (cfl_a < 0.25) & (cfr_a < 0.25)
    back_rgb = np.where(vis_back[:, :, None], behind_rgb, synth_back_rgb)
    back_a = np.maximum(back_hem_poly * 0.98, vis_back.astype(np.float32) * behind_a)
    manifest_layers.append(
        save_trimmed_layer(
            "coat_back_hem",
            np.dstack([back_rgb, np.clip(back_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=5,
            group="coat_back",
            pivot=(864, 1160),
        )
    )

    # =========================================================================
    # LAYER 7: 4K HEAD BASE (BROWLESS & MOUTHLESS), 4-DOF BROWS, SCALABLE IRISES,
    #          HALF-MOON LIDS, 6 CLEAN MOUTHS & ANIME EMOTION DECALS
    # =========================================================================
    # Extract independent 4-DOF Eyebrows (brow_left, brow_right) from clean bare forehead occl_rgb, AND inpaint brows off occl_rgb!
    brow_zone_l = poly_mask((FULL_H, FULL_W), [(754, 326), (838, 326), (838, 364), (754, 364)], feather=1.5)
    brow_zone_r = poly_mask((FULL_H, FULL_W), [(890, 326), (974, 326), (974, 364), (890, 364)], feather=1.5)
    brow_union_zone = np.clip(brow_zone_l + brow_zone_r, 0.0, 1.0)

    forehead_skin_sample = occl_rgb[285:322, 815:910].reshape(-1, 3).astype(np.float32)
    fskin_med = np.median(forehead_skin_sample, axis=0)
    brow_dark_mask = (brow_union_zone > 0.15) & (np.linalg.norm(occl_rgb.astype(np.float32) - fskin_med[None, None, :], axis=2) > 16.0)
    brow_inp_u8 = cv2.dilate(brow_dark_mask.astype(np.uint8) * 255, kernel5, iterations=1)
    occl_browless_rgb = cv2.inpaint(occl_rgb, brow_inp_u8, 7, cv2.INPAINT_TELEA)

    br_rgb, br_a = unpremultiply_against_bg(occl_rgb, occl_browless_rgb, min_diff=7.0, full_diff=36.0)
    brow_l_a = br_a * brow_zone_l * head_silhouette_a
    brow_r_a = br_a * brow_zone_r * head_silhouette_a

    head_rgb = base_rgb.copy()
    forehead_poly = [
        (760, 250),
        (815, 236),
        (864, 234),
        (915, 238),
        (964, 256),
        (970, 336),
        (962, 368),
        (890, 371),
        (864, 377),
        (835, 371),
        (762, 368),
        (756, 336),
    ]
    forehead_blend = poly_mask((FULL_H, FULL_W), forehead_poly, feather=6.5)
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - forehead_blend[:, :, None])
        + occl_browless_rgb.astype(np.float32) * forehead_blend[:, :, None]
    ).astype(np.uint8)

    # Eye socket sclera & clipping masks
    occl_gray = cv2.cvtColor(occl_browless_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    occl_sat = occl_browless_rgb.max(axis=2).astype(np.float32) - occl_browless_rgb.min(axis=2).astype(np.float32)

    def extract_eye_socket(cx, cy, rx, ry):
        ell = (((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2) <= 1.0
        raw = ell & (occl_gray > 200.0) & (occl_sat < 42.0)
        raw_u8 = cv2.morphologyEx(raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel5)
        nl, lbls, stats, centroids = cv2.connectedComponentsWithStats(raw_u8, 8)
        best = np.zeros_like(raw_u8)
        best_area = -1
        for i in range(1, nl):
            area = stats[i, cv2.CC_STAT_AREA]
            if area > 200 and np.hypot(centroids[i][0] - cx, centroids[i][1] - cy) < 28 and area > best_area:
                best_area = area
                best = (lbls == i).astype(np.uint8) * 255
        best = cv2.dilate(best, kernel3, iterations=1)
        return cv2.GaussianBlur(best.astype(np.float32) / 255.0, (5, 5), 1.0)

    socket_left = extract_eye_socket(795.0, 409.0, 42.0, 27.5)
    socket_right = extract_eye_socket(928.0, 409.0, 42.0, 27.5)
    eye_socket_union = np.clip(socket_left + socket_right, 0.0, 1.0)

    sclera_replace = cv2.GaussianBlur(
        cv2.dilate((eye_socket_union > 0.25).astype(np.uint8) * 255, kernel5, iterations=1).astype(np.float32) / 255.0,
        (7, 7),
        1.5,
    )
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - sclera_replace[:, :, None])
        + occl_browless_rgb.astype(np.float32) * sclera_replace[:, :, None]
    ).astype(np.uint8)

    # Erase default closed mouth line from head_rgb & extract clean mouth_closed
    mouth_closed_box = poly_mask((FULL_H, FULL_W), [(834, 467), (892, 467), (892, 486), (834, 486)], feather=1.6)
    mouth_dark = ((mouth_closed_box > 0.2) & (base_rgb.min(axis=2) < 226)).astype(np.uint8) * 255
    mouth_dark = cv2.dilate(mouth_dark, kernel5, iterations=1)
    mouthless_head_rgb = cv2.inpaint(head_rgb, mouth_dark, 7, cv2.INPAINT_TELEA)

    mc_rgb, mc_a = unpremultiply_against_bg(base_rgb, mouthless_head_rgb, min_diff=8.0, full_diff=40.0)
    mc_a *= mouth_closed_box
    head_rgb = mouthless_head_rgb

    manifest_layers.append(
        save_trimmed_layer(
            "head_base",
            np.dstack([head_rgb, np.clip(head_silhouette_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=30,
            group="head",
            pivot=(863, 505),
        )
    )

    eye_mask_rgba = np.zeros((FULL_H, FULL_W, 4), dtype=np.uint8)
    eye_mask_rgba[:, :, :3] = 255
    eye_mask_rgba[:, :, 3] = np.clip(eye_socket_union * 255.0, 0, 255).astype(np.uint8)
    manifest_layers.append(
        save_trimmed_layer("eye_clip_mask", eye_mask_rgba, z_index=31, group="mask", pivot=(863, 411))
    )

    # Irises + Specular Highlights (scalable around exact iris centers (796,411) and (928,411)!)
    def extract_iris_and_highlight(cx: float, cy: float, rx: float, ry: float):
        in_eye = (((xx - cx) / (rx * 0.92)) ** 2 + ((yy - cy) / (ry * 0.92)) ** 2) <= 1.0
        sat = base_rgb.max(axis=2).astype(np.float32) - base_rgb.min(axis=2).astype(np.float32)
        bright_hl = in_eye & (base_rgb.min(axis=2) > 232) & (sat < 26.0) & (yy < cy + ry * 0.35)
        hl_mask = cv2.GaussianBlur(bright_hl.astype(np.float32), (3, 3), 0.6)
        hy_pts, hx_pts = np.where(bright_hl)
        hx = float(hx_pts.mean()) if len(hx_pts) > 0 else cx - 12.0
        hy = float(hy_pts.mean()) if len(hy_pts) > 0 else cy - 10.0
        hl_rgba = np.dstack([np.full_like(base_rgb, 255), np.clip(hl_mask * 255.0, 0, 255).astype(np.uint8)])

        iris_ell = np.clip(1.18 - np.sqrt(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2), 0.0, 0.22) / 0.22
        hl_inp = cv2.dilate(bright_hl.astype(np.uint8) * 255, kernel3, iterations=1)
        iris_filled = cv2.inpaint(base_rgb, hl_inp, 5, cv2.INPAINT_TELEA)

        ir_rgb, ir_diff_a = unpremultiply_against_bg(iris_filled, occl_browless_rgb, min_diff=12.0, full_diff=45.0)
        core_ell = (((xx - cx) / (rx * 0.78)) ** 2 + ((yy - cy) / (ry * 0.78)) ** 2) <= 1.0
        ir_a = np.maximum(ir_diff_a, core_ell.astype(np.float32) * 0.96) * iris_ell
        lash_cut_y = cy - ry * 0.78
        ir_a *= np.clip((yy - lash_cut_y) / 5.0, 0.0, 1.0)
        ir_rgba = np.dstack([ir_rgb, np.clip(ir_a * 255.0, 0, 255).astype(np.uint8)])
        return ir_rgba, hl_rgba, (hx, hy)

    iris_l, hl_l, hl_piv_l = extract_iris_and_highlight(796.0, 411.0, 31.0, 28.0)
    iris_r, hl_r, hl_piv_r = extract_iris_and_highlight(928.0, 411.0, 31.0, 28.0)
    manifest_layers.append(save_trimmed_layer("iris_left", iris_l, z_index=34, group="iris_l", pivot=(796, 411)))
    manifest_layers.append(save_trimmed_layer("iris_right", iris_r, z_index=35, group="iris_r", pivot=(928, 411)))
    manifest_layers.append(save_trimmed_layer("highlight_left", hl_l, z_index=36, group="hl_l", pivot=hl_piv_l))
    manifest_layers.append(save_trimmed_layer("highlight_right", hl_r, z_index=37, group="hl_r", pivot=hl_piv_r))

    # Anime 4-Point Sparkling Star Eye Catchlights (fx_star_left / fx_star_right, z=38, 39) from star_rgb!
    def extract_star_highlight(cx: float, cy: float):
        in_iris = (((xx - cx) / 28.0) ** 2 + ((yy - cy) / 25.0) ** 2) <= 1.0
        luma_gain = star_rgb.astype(np.float32).mean(axis=2) - base_rgb.astype(np.float32).mean(axis=2)
        star_core = in_iris & ((luma_gain > 20.0) | ((star_rgb.min(axis=2) > 218) & (star_rgb[:, :, 0] > 238)))
        star_a = cv2.GaussianBlur(star_core.astype(np.float32), (3, 3), 0.55) * in_iris.astype(np.float32)
        s_rgb = np.clip(star_rgb.astype(np.float32) * 1.06, 0, 255).astype(np.uint8)
        s_rgb = fill_transparent_rgb_nearest(s_rgb, star_a)
        return np.dstack([s_rgb, np.clip(star_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("fx_star_left", extract_star_highlight(796.0, 412.0), z_index=38, group="fx_star", pivot=(796, 412)))
    manifest_layers.append(save_trimmed_layer("fx_star_right", extract_star_highlight(928.0, 412.0), z_index=39, group="fx_star", pivot=(928, 412)))

    # Anime Pink Diagonal Blush Hatch Lines (fx_blush_lines, z=33) on cheeks from star_rgb!
    cheek_blush_zone = np.clip(
        poly_mask((FULL_H, FULL_W), [(758, 434), (832, 434), (832, 464), (758, 464)], feather=3.0)
        + poly_mask((FULL_H, FULL_W), [(894, 434), (968, 434), (968, 464), (894, 464)], feather=3.0),
        0.0,
        1.0,
    )
    red_gain = (star_rgb[:, :, 0].astype(np.float32) - star_rgb[:, :, 1].astype(np.float32)) - (
        base_rgb[:, :, 0].astype(np.float32) - base_rgb[:, :, 1].astype(np.float32)
    )
    blush_a = np.clip((red_gain - 4.5) / 14.0, 0.0, 1.0) * cheek_blush_zone * head_silhouette_a
    blush_a = cv2.GaussianBlur(blush_a, (3, 3), 0.45)
    blush_pink_rgb = np.full((FULL_H, FULL_W, 3), [238, 118, 136], dtype=np.uint8)
    manifest_layers.append(
        save_trimmed_layer(
            "fx_blush_lines",
            np.dstack([blush_pink_rgb, np.clip(blush_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=33,
            group="fx_blush",
            pivot=(863, 448),
        )
    )

    # Upper Eyelashes (z=40, 41)
    lash_l_zone = poly_mask((FULL_H, FULL_W), [(748, 372), (842, 374), (840, 415), (816, 396), (775, 396), (748, 418)], feather=1.5)
    lash_r_zone = poly_mask((FULL_H, FULL_W), [(884, 374), (978, 372), (978, 418), (950, 396), (910, 396), (886, 415)], feather=1.5)

    def extract_upper_lash(zone):
        dark_score = np.clip((202.0 - base_rgb.min(axis=2).astype(np.float32)) / 56.0, 0.0, 1.0)
        la = cv2.GaussianBlur(dark_score, (3, 3), 0.45) * zone * (1.0 - np.clip((eye_socket_union - 0.55) * 2.5, 0.0, 1.0))
        return np.dstack([base_rgb, np.clip(la * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("upper_lash_left", extract_upper_lash(lash_l_zone), z_index=40, group="lash_l", pivot=(795, 390)))
    manifest_layers.append(save_trimmed_layer("upper_lash_right", extract_upper_lash(lash_r_zone), z_index=41, group="lash_r", pivot=(929, 390)))

    # Tiny Glistening Corner Teardrops (fx_teardrops, z=42) from pout_rgb!
    tear_zone = np.clip(
        poly_mask((FULL_H, FULL_W), [(756, 414), (802, 414), (802, 444), (756, 444)], feather=1.5)
        + poly_mask((FULL_H, FULL_W), [(926, 414), (970, 414), (970, 444), (926, 444)], feather=1.5),
        0.0,
        1.0,
    )
    tear_diff = np.linalg.norm(pout_rgb.astype(np.float32) - base_rgb.astype(np.float32), axis=2)
    tear_a = np.clip((tear_diff - 14.0) / 28.0, 0.0, 1.0) * tear_zone * head_silhouette_a
    tear_a = cv2.GaussianBlur(tear_a, (3, 3), 0.45)
    tear_clean_rgb = fill_transparent_rgb_nearest(pout_rgb, tear_a)
    manifest_layers.append(
        save_trimmed_layer(
            "fx_teardrops",
            np.dstack([tear_clean_rgb, np.clip(tear_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=42,
            group="fx_tears",
            pivot=(863, 428),
        )
    )

    # Clean forehead bang tips on closed/happy/halfmoon eyelid patches before cropping eyelids
    temple_hair = ((wine_score > 24.0) & (g_f < 145.0) & ((xx < 766) | (xx > 960))).astype(np.float32)
    not_temple_hair = 1.0 - cv2.GaussianBlur(temple_hair, (5, 5), 1.0)

    def clean_bangs_on_lid_patch(patch_src):
        w_sc = (patch_src[:, :, 0].astype(np.float32) - patch_src[:, :, 1].astype(np.float32)) - 0.65 * np.maximum(
            0.0, patch_src[:, :, 1].astype(np.float32) - patch_src[:, :, 2].astype(np.float32)
        )
        b_on_face = (w_sc > 26.0) & (patch_src[:, :, 1] < 142) & (xx >= 774) & (xx <= 952) & (yy < 386)
        b_u8 = cv2.dilate(b_on_face.astype(np.uint8) * 255, kernel3, iterations=1)
        return cv2.inpaint(patch_src, b_u8, 5, cv2.INPAINT_TELEA)

    blink_clean = clean_bangs_on_lid_patch(blink_rgb)
    happy_clean = clean_bangs_on_lid_patch(happy_rgb)
    cat_clean = clean_bangs_on_lid_patch(cat_rgb)

    # Authentic Live2D Half-Moon Upper Eyelids (half_lid_left / half_lid_right, z=43, 44):
    # Sample Sophie's exact upper-eyelid porcelain skin right at y=375 (RGB ~ [253,233,225]) so it blends with 0.0 seam into head_base!
    porcelain_lid_med = np.median(head_rgb[372:377, 782:812].reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
    pure_lid_skin_rgb = np.broadcast_to(porcelain_lid_med[None, None, :], (FULL_H, FULL_W, 3)).copy()

    def build_half_moon_lid(is_left: bool):
        cx = 796.0 if is_left else 928.0
        x_min, x_max = (750, 844) if is_left else (882, 976)
        lid_box = poly_mask(
            (FULL_H, FULL_W),
            [(x_min, 370), (cx, 367), (x_max, 370), (x_max, 401), (x_min, 401)],
            feather=1.0,
        )
        is_porcelain_upper = (yy >= 369) & (yy <= 394)
        is_horiz_lash = (yy >= 390) & (yy <= 401) & (cat_clean.min(axis=2) < 176)
        hm_raw = (lid_box > 0.12) & (is_porcelain_upper | is_horiz_lash)
        hm_u8 = cv2.morphologyEx(hm_raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel3)
        hm_a = (hm_u8.astype(np.float32) / 255.0) * head_silhouette_a * not_temple_hair
        # Keep 100% opaque alpha across y=373..396 to completely hide head_base's open upper eyelash underneath!
        top_feather = np.clip((yy - 368.0) / 4.5, 0.0, 1.0)
        hm_a = cv2.GaussianBlur(hm_a * top_feather, (3, 3), 0.4)
        use_clean_lid_skin = (cat_clean.min(axis=2) >= 165) | (yy <= 390)
        blended_lid_rgb = np.where(use_clean_lid_skin[:, :, None], pure_lid_skin_rgb, cat_clean)
        hm_rgb = fill_transparent_rgb_nearest(blended_lid_rgb, hm_a)
        return np.dstack([hm_rgb, np.clip(hm_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("half_lid_left", build_half_moon_lid(True), z_index=43, group="lid_half_l", pivot=(796, 388)))
    manifest_layers.append(save_trimmed_layer("half_lid_right", build_half_moon_lid(False), z_index=44, group="lid_half_r", pivot=(928, 388)))

    # Full Blink & Happy ^ ^ Eyelids (z=45..48)
    left_lid_poly = [(760, 375), (796, 368), (842, 374), (844, 434), (826, 450), (766, 450), (756, 428)]
    right_lid_poly = [(884, 374), (928, 368), (966, 375), (970, 428), (960, 450), (900, 450), (882, 434)]
    lid_mask_l = poly_mask((FULL_H, FULL_W), left_lid_poly, feather=4.0) * head_silhouette_a * not_temple_hair
    lid_mask_r = poly_mask((FULL_H, FULL_W), right_lid_poly, feather=4.0) * head_silhouette_a * not_temple_hair

    manifest_layers.append(save_trimmed_layer("blink_left", np.dstack([blink_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=45, group="lid_blink_l", pivot=(795, 412)))
    manifest_layers.append(save_trimmed_layer("blink_right", np.dstack([blink_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=46, group="lid_blink_r", pivot=(929, 412)))
    manifest_layers.append(save_trimmed_layer("happy_eye_left", np.dstack([happy_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=47, group="lid_happy_l", pivot=(795, 410)))
    manifest_layers.append(save_trimmed_layer("happy_eye_right", np.dstack([happy_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=48, group="lid_happy_r", pivot=(929, 410)))

    # =========================================================================
    # 6 MOUTH LAYERS (z=50..55) — STRICTLY ABOVE CHIN (y<=497) & SINGLE COMPONENT!
    # =========================================================================
    manifest_layers.append(
        save_trimmed_layer("mouth_closed", np.dstack([mc_rgb, np.clip(mc_a * 255.0, 0, 255).astype(np.uint8)]), z_index=50, group="mouth_closed", pivot=(863, 475))
    )

    def extract_line_emotion_mouth(src_patch_rgb, box_pts):
        m_box = poly_mask((FULL_H, FULL_W), box_pts, feather=1.6)
        em_rgb, em_a = unpremultiply_against_bg(src_patch_rgb, mouthless_head_rgb, min_diff=8.0, full_diff=38.0)
        em_a *= m_box
        em_a = np.where(yy >= 496, 0.0, em_a)
        return np.dstack([em_rgb, np.clip(em_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(
        save_trimmed_layer(
            "mouth_cat",
            extract_line_emotion_mouth(cat_rgb, [(835, 465), (893, 465), (893, 483), (835, 483)]),
            z_index=51,
            group="mouth_cat",
            pivot=(863, 474),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "mouth_pout",
            extract_line_emotion_mouth(pout_rgb, [(842, 468), (885, 468), (885, 485), (842, 485)]),
            z_index=52,
            group="mouth_pout",
            pivot=(863, 475),
        )
    )

    # Strictly clamp bottom of open_mouth_zone to y=496 (10px ABOVE jawline y=506!) AND keep ONLY the single closest component to (863, 476)!
    strict_mouth_zone = poly_mask((FULL_H, FULL_W), [(830, 460), (896, 460), (896, 496), (830, 496)], feather=1.5)

    def extract_filled_mouth_strict(src_patch_rgb, name_tag: str):
        m_core = (strict_mouth_zone > 0.35) & (yy <= 496) & (
            ((src_patch_rgb[:, :, 0].astype(np.float32) - src_patch_rgb[:, :, 1].astype(np.float32)) > 20.0)
            | (src_patch_rgb.min(axis=2) < 215)
        )
        m_closed = cv2.morphologyEx(m_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel7)
        m_single = keep_single_closest_cc(m_closed, target_cx=863.0, target_cy=476.0, min_area=35)
        contours, _ = cv2.findContours(m_single, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        m_filled = np.zeros_like(m_single)
        for cnt in contours:
            cv2.drawContours(m_filled, [cnt], -1, 255, thickness=cv2.FILLED)
        m_dil = cv2.dilate(m_filled, kernel3, iterations=1)
        final_a = cv2.GaussianBlur(m_dil.astype(np.float32) / 255.0, (5, 5), 0.8) * strict_mouth_zone
        final_a = np.where(yy >= 498, 0.0, final_a)

        # Automated QA Assertion: MUST have exactly 1 connected component and ZERO pixels at y >= 498!
        nl_check, _, _, _ = cv2.connectedComponentsWithStats((final_a > 0.08).astype(np.uint8), 8)
        chin_leak = int((final_a[498:, :] > 0.01).sum())
        print(f"  [QA] {name_tag}: connected_components={nl_check - 1} (must be 1), y>=498 pixels={chin_leak} (must be 0)")
        assert nl_check - 1 == 1 and chin_leak == 0, f"Mouth QA failed on {name_tag}!"

        clean_rgb = fill_transparent_rgb_nearest(src_patch_rgb, final_a)
        return np.dstack([clean_rgb, np.clip(final_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("mouth_o", extract_filled_mouth_strict(star_rgb, "mouth_o"), z_index=53, group="mouth_o", pivot=(863, 479)))
    manifest_layers.append(save_trimmed_layer("mouth_mid", extract_filled_mouth_strict(blink_clean, "mouth_mid"), z_index=54, group="mouth_mid", pivot=(863, 474)))
    manifest_layers.append(save_trimmed_layer("mouth_open", extract_filled_mouth_strict(happy_clean, "mouth_open"), z_index=55, group="mouth_open", pivot=(863, 473)))

    # Save Independent 4-DOF Eyebrows (z=61, 62 — pure warm-burgundy ink RGB with ZERO light-skin fringe halo over bangs!)
    brow_ink_rgb = np.full((FULL_H, FULL_W, 3), [88, 28, 36], dtype=np.uint8)
    brow_l_clean_a = cv2.GaussianBlur(np.clip((brow_l_a - 0.14) / 0.72, 0.0, 1.0), (3, 3), 0.45) * 0.86
    brow_r_clean_a = cv2.GaussianBlur(np.clip((brow_r_a - 0.14) / 0.72, 0.0, 1.0), (3, 3), 0.45) * 0.86
    manifest_layers.append(
        save_trimmed_layer(
            "brow_left",
            np.dstack([brow_ink_rgb, np.clip(brow_l_clean_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=61,
            group="brow_l",
            pivot=(796, 346),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "brow_right",
            np.dstack([brow_ink_rgb, np.clip(brow_r_clean_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=62,
            group="brow_r",
            pivot=(930, 346),
        )
    )

    # Front Bangs + Bangs Forehead Cast Shadow (z=58 & z=60)
    # Clean baked-in stationary shine-through eyebrow dark strokes from base_rgb inside brow_union_zone so moving brows never leave a ghost line on bangs!
    bang_brow_ghost = ((brow_union_zone > 0.15) & (g_f < 42.0) & (r_f < 135.0)).astype(np.uint8) * 255
    bang_brow_ghost = cv2.dilate(bang_brow_ghost, kernel3, iterations=1)
    bangs_clean_base_rgb = cv2.inpaint(base_rgb, bang_brow_ghost, 5, cv2.INPAINT_TELEA)

    bangs_crown_poly = [
        (742, 224),
        (790, 198),
        (864, 194),
        (938, 198),
        (978, 228),
        (974, 388),
        (936, 386),
        (890, 395),
        (845, 396),
        (792, 386),
        (748, 388),
        (736, 310),
    ]
    bangs_outer_zone = poly_mask((FULL_H, FULL_W), bangs_crown_poly, feather=2.0)
    raw_bang_hair = ((wine_score > 26.0) & (g_f < 145.0)) | ((yy < 285) & (wine_score > 18.0))
    wine_core = cv2.morphologyEx(raw_bang_hair.astype(np.uint8) * 255, cv2.MORPH_OPEN, kernel3)
    wine_in_bangs = (wine_core > 0) & (bangs_outer_zone > 0.05)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(wine_in_bangs.astype(np.uint8), 8)
    bangs_wine_main = np.zeros((FULL_H, FULL_W), dtype=np.uint8)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 350:
            bangs_wine_main[lbls == i] = 255
    upper_closed = cv2.morphologyEx(bangs_wine_main, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    bangs_wine_main = np.where(yy < 292, upper_closed, bangs_wine_main)

    within_2px_of_wine = cv2.dilate(bangs_wine_main, kernel5, iterations=1) > 0
    not_upper_lash = 1.0 - np.clip((lash_l_zone + lash_r_zone) * 1.4 - 0.35, 0.0, 1.0)

    bangs_unp_rgb, bangs_forehead_a = unpremultiply_against_bg(bangs_clean_base_rgb, occl_browless_rgb, min_diff=16.0, full_diff=52.0)
    not_brow_stroke = 1.0 - np.clip((brow_l_a + brow_r_a) * 1.15, 0.0, 0.85)
    # Exclude dark neutral-brown upper eyelash arch (g_f < 48 inside lash zones) from bangs_core_f so front_bangs NEVER carries a ghost upper lash over half_lid!
    is_dark_eyelash_arch = ((lash_l_zone + lash_r_zone) > 0.35) & (g_f < 52.0) & (yy > 376)
    bangs_core_f = cv2.GaussianBlur(((bangs_wine_main > 0) & (~is_dark_eyelash_arch)).astype(np.float32), (3, 3), 0.55)
    bangs_tip_a = np.maximum(bangs_core_f, bangs_forehead_a * within_2px_of_wine.astype(np.float32) * not_brow_stroke * not_upper_lash)

    crown_solid_zone = poly_mask(
        (FULL_H, FULL_W),
        [(752, 226), (795, 204), (864, 198), (932, 204), (968, 230), (968, 268), (752, 268)],
        feather=10.0,
    )
    bangs_final_a = np.maximum(bangs_tip_a * bangs_outer_zone, crown_solid_zone * (bangs_wine_main > 0).astype(np.float32)) * head_silhouette_a
    bangs_final_rgb = np.where((forehead_blend[:, :, None] > 0.2) & (bangs_final_a[:, :, None] < 0.9), bangs_unp_rgb, bangs_clean_base_rgb)

    manifest_layers.append(
        save_trimmed_layer(
            "front_bangs",
            np.dstack([bangs_final_rgb, np.clip(bangs_final_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=60,
            group="bangs",
            pivot=(864, 220),
        )
    )

    M_bang_sh = np.float32([[1, 0, 0], [0, 1, 9]])
    b_sh = cv2.warpAffine(bangs_final_a, M_bang_sh, (FULL_W, FULL_H))
    b_sh_a = cv2.GaussianBlur(b_sh, (13, 13), 3.6) * forehead_blend * (1.0 - bangs_final_a * 0.75) * 0.17
    manifest_layers.append(
        save_trimmed_layer(
            "bangs_shadow",
            np.dstack([np.full((FULL_H, FULL_W, 3), [175, 108, 118], dtype=np.uint8), np.clip(b_sh_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=58,
            group="bangs_shadow",
            pivot=(864, 228),
        )
    )

    # Anime Translucent Temple Sweat Drop (fx_sweat_drop, z=63, rendered cleanly over right temple hair!)
    sweat_zone = poly_mask((FULL_H, FULL_W), [(956, 338), (996, 338), (996, 405), (956, 405)], feather=1.5)
    sw_diff = np.linalg.norm(pout_rgb.astype(np.float32) - base_rgb.astype(np.float32), axis=2)
    sw_cool = pout_rgb[:, :, 2].astype(np.float32) - pout_rgb[:, :, 0].astype(np.float32)
    sw_core = (sweat_zone > 0.3) & (sw_diff > 26.0) & ((sw_cool > -15.0) | (pout_rgb.min(axis=2) > 195))
    sw_u8 = cv2.morphologyEx(sw_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel5)
    contours_sw, _ = cv2.findContours(sw_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    sw_filled = np.zeros_like(sw_u8)
    for cnt in contours_sw:
        if cv2.contourArea(cnt) > 25:
            cv2.drawContours(sw_filled, [cnt], -1, 255, thickness=cv2.FILLED)
    sw_a = cv2.GaussianBlur(sw_filled.astype(np.float32) / 255.0, (3, 3), 0.55) * sweat_zone
    sw_clean_rgb = fill_transparent_rgb_nearest(pout_rgb, sw_a)
    manifest_layers.append(
        save_trimmed_layer(
            "fx_sweat_drop",
            np.dstack([sw_clean_rgb, np.clip(sw_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=63,
            group="fx_sweat",
            pivot=(976, 365),
        )
    )

    # =========================================================================
    # STEP 5: PROCESS & EXTRAPOLATE FULL-BODY 2.5D GRAYSCALE DEPTH MAP
    # =========================================================================
    print("4. Processing 1:1 grayscale 2.5D depth map...")
    dep_raw = np.array(Image.open(os.path.join(SRC_DIR, "02_full_depth_map.jpg")).convert("L"))
    dep_2x = cv2.resize(dep_raw, (FULL_W, FULL_H), interpolation=cv2.INTER_LANCZOS4).astype(np.float32)
    dep_valid = cv2.erode(((dep_2x > 16.0) & (base_a > 0.5)).astype(np.uint8) * 255, kernel9, iterations=1) > 0
    _, dep_idx = distance_transform_edt(~dep_valid, return_indices=True)
    dep_extrap = dep_2x[dep_idx[0], dep_idx[1]]
    dep_smooth = cv2.GaussianBlur(dep_extrap, (25, 25), 6.0)
    Image.fromarray(np.clip(dep_smooth, 0, 255).astype(np.uint8)).resize((576, 768), Image.Resampling.LANCZOS).save(DEPTH_OUT_PATH)

    # =========================================================================
    # WRITE MANIFEST.JSON
    # =========================================================================
    manifest = {
        "id": "sophie_a17_full",
        "era": "a17_novice",
        "version": "1A.1",
        "name": "苏菲·诺伊恩缪勒（初代 A17 经典蓝外套 · 全身 2.5D 精修标杆版）",
        "mode": "full_body",
        "canvasWidth": FULL_W,
        "canvasHeight": FULL_H,
        "depthMap": "assets/skins/sophie_a17_full/depth_map.png",
        "anchors": {
            "feetY": 2248.0,
            "kneesY": 1625.0,
            "pelvisY": 1060.0,
            "waistX": 864.0,
            "waistY": 925.0,
            "neckJointX": 863.0,
            "neckJointY": 556.0,
            "faceCenterX": 863.0,
            "faceCenterY": 420.0,
            "chinX": 863.0,
            "chinY": 502.0,
            "bangsCrownY": 236.0,
            "shoulderLeft": [702.0, 608.0],
            "shoulderRight": [1026.0, 608.0],
            "staffOrb": [1306.0, 314.0],
            "staffWrist": [1335.0, 752.0],
            "flaskWrist": [1265.0, 725.0],
            "flaskBulb": [1332.0, 698.0],
            "flaskMouth": [1296.0, 556.0],
            "browLeft": [796.0, 346.0],
            "browRight": [930.0, 346.0],
        },
        "eyeSockets": {
            "left": {"cx": 796.0, "cy": 411.0, "rx": 34.0, "ry": 30.0},
            "right": {"cx": 928.0, "cy": 411.0, "rx": 34.0, "ry": 30.0},
        },
        "mouth": {"cx": 863.0, "cy": 476.0, "upperLipY": 470.0},
        "layers": sorted(manifest_layers, key=lambda x: x["zIndex"]),
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"Exported {len(manifest_layers)} Stage 1A.1 benchmark layers to {SKIN_DIR}")

    # =========================================================================
    # OFFLINE QA COMPOSITE SHEETS (THIGH SEAM ZOOM + MOUTHS/BROWS + 5 POSES)
    # =========================================================================
    print("5. Rendering Stage 1A.1 offline QA sheets (thigh seam zoom + mouths/brows + 5 poses)...")
    loaded = {
        m["id"]: (m, Image.open(os.path.join(WORKSPACE, "web_25d", m["file"])).convert("RGBA"))
        for m in manifest["layers"]
    }

    def render_qa_pose(
        title,
        action_mode="idle",
        bg_rgba=(245, 240, 232, 255),
        hip_dx=0.0,
        head_dx=0.0,
        head_dy=0.0,
        gaze_dx=0.0,
        gaze_dy=0.0,
        iris_scale=1.0,
        coat_dx=0.0,
        skirt_dx=0.0,
        brow_dy=0.0,
        half_lid=0.0,
        blink=0.0,
        happy=0.0,
        mouth_id="mouth_closed",
        star_eyes=False,
        blush_lines=False,
        teardrops=False,
        sweat_drop=False,
    ):
        canvas = Image.new("RGBA", (FULL_W, FULL_H), bg_rgba)

        def paste(lid, dx=0.0, dy=0.0, opacity=1.0, clip_eyes=False, scale=1.0):
            if opacity <= 0.01 or lid not in loaded:
                return
            meta, lim = loaded[lid]
            im_use = lim
            px_off = int(round(meta["x"] + dx))
            py_off = int(round(meta["y"] + dy))
            if abs(scale - 1.0) > 0.01:
                nw = max(2, int(round(meta["w"] * scale)))
                nh = max(2, int(round(meta["h"] * scale)))
                im_use = lim.resize((nw, nh), Image.Resampling.LANCZOS)
                px_off = int(round(meta["pivotX"] + dx - (meta["pivotX"] - meta["x"]) * scale))
                py_off = int(round(meta["pivotY"] + dy - (meta["pivotY"] - meta["y"]) * scale))
            if opacity < 0.999:
                arr = np.array(im_use)
                arr[:, :, 3] = (arr[:, :, 3].astype(np.float32) * opacity).astype(np.uint8)
                im_use = Image.fromarray(arr)
            temp = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
            temp.paste(im_use, (px_off, py_off))
            if clip_eyes:
                em_meta, em_im = loaded["eye_clip_mask"]
                em_full = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
                em_full.paste(em_im, (int(round(em_meta["x"] + head_dx)), int(round(em_meta["y"] + head_dy))))
                t_arr = np.array(temp)
                e_arr = np.array(em_full)[:, :, 3].astype(np.float32) / 255.0
                t_arr[:, :, 3] = (t_arr[:, :, 3].astype(np.float32) * e_arr).astype(np.uint8)
                temp = Image.fromarray(t_arr)
            canvas.alpha_composite(temp)

        paste("coat_back_hem", hip_dx - coat_dx * 0.35, 0)
        paste("back_hair_left", head_dx * 0.7, head_dy)
        paste("legs_and_boots", hip_dx * 0.65, 0)
        paste("skirt_cast_shadow", hip_dx + skirt_dx * 0.5, 0)
        paste("skirt_red", hip_dx + skirt_dx, 0)
        paste("torso_inner", hip_dx + head_dx * 0.25, 0)
        paste("coat_shadow_inner", hip_dx + coat_dx * 0.5, 0)
        paste("whale_pendant", hip_dx + head_dx * 0.4, 0)

        if action_mode == "idle":
            paste("arm_idle_left", hip_dx - coat_dx * 0.25, 0)
            paste("arm_idle_right", hip_dx + coat_dx * 0.25, 0)
        elif action_mode == "behind":
            paste("arm_behind_left", hip_dx, 0)
            paste("arm_behind_right", hip_dx, 0)
        elif action_mode == "staff":
            paste("arm_staff_left", hip_dx - coat_dx * 0.2, 0)
            paste("arm_staff_sleeve_right", hip_dx + coat_dx * 0.15, 0)
        elif action_mode == "flask":
            paste("arm_flask_left", hip_dx - coat_dx * 0.2, 0)
            paste("arm_flask_sleeve_right", hip_dx + coat_dx * 0.15, 0)

        paste("coat_front_left", hip_dx - coat_dx, 0)
        paste("coat_front_right", hip_dx + coat_dx, 0)

        if action_mode == "staff":
            paste("prop_alchemy_staff", hip_dx + coat_dx * 0.15, 0)
        elif action_mode == "flask":
            paste("prop_alchemy_flask", hip_dx + coat_dx * 0.15, 0)
        elif action_mode == "book":
            paste("arms_reading_book", hip_dx + head_dx * 0.2, 0)

        paste("head_base", head_dx, head_dy)
        if blush_lines:
            paste("fx_blush_lines", head_dx, head_dy)

        open_vis = 1.0 - max(blink, happy)
        if open_vis > 0.02:
            paste("iris_left", head_dx + gaze_dx, head_dy + gaze_dy, opacity=open_vis, clip_eyes=True, scale=iris_scale)
            paste("iris_right", head_dx + gaze_dx, head_dy + gaze_dy, opacity=open_vis, clip_eyes=True, scale=iris_scale)
            paste("highlight_left", head_dx + gaze_dx * 0.65, head_dy + gaze_dy * 0.65, opacity=open_vis, clip_eyes=True)
            paste("highlight_right", head_dx + gaze_dx * 0.65, head_dy + gaze_dy * 0.65, opacity=open_vis, clip_eyes=True)
            if star_eyes:
                paste("fx_star_left", head_dx + gaze_dx * 0.75, head_dy + gaze_dy * 0.75, opacity=open_vis, clip_eyes=True)
                paste("fx_star_right", head_dx + gaze_dx * 0.75, head_dy + gaze_dy * 0.75, opacity=open_vis, clip_eyes=True)
            if half_lid < 0.85:
                paste("upper_lash_left", head_dx, head_dy, opacity=open_vis * (1.0 - half_lid))
                paste("upper_lash_right", head_dx, head_dy, opacity=open_vis * (1.0 - half_lid))
            if half_lid > 0.02:
                paste("half_lid_left", head_dx, head_dy, opacity=half_lid * open_vis)
                paste("half_lid_right", head_dx, head_dy, opacity=half_lid * open_vis)
            if teardrops:
                paste("fx_teardrops", head_dx, head_dy, opacity=open_vis)

        paste("blink_left", head_dx, head_dy, opacity=blink)
        paste("blink_right", head_dx, head_dy, opacity=blink)
        paste("happy_eye_left", head_dx, head_dy, opacity=happy)
        paste("happy_eye_right", head_dx, head_dy, opacity=happy)

        paste(mouth_id, head_dx, head_dy)
        paste("bangs_shadow", head_dx * 1.12, head_dy)
        paste("front_bangs", head_dx * 1.15, head_dy)
        paste("brow_left", head_dx, head_dy + brow_dy)
        paste("brow_right", head_dx, head_dy + brow_dy)
        if sweat_drop:
            paste("fx_sweat_drop", head_dx, head_dy)
        return canvas, title

    # Sheet 1: Light-background Thigh & Coat Outer Edge Stress Test (exact reproduction of user's light-bg screenshot!)
    c_thigh_l, _ = render_qa_pose("Thigh Sway Left (-18px)", action_mode="idle", bg_rgba=(250, 245, 236, 255), hip_dx=-6, skirt_dx=-18, coat_dx=16)
    c_thigh_r, _ = render_qa_pose("Thigh Sway Right (+18px)", action_mode="behind", bg_rgba=(250, 245, 236, 255), hip_dx=6, skirt_dx=18, coat_dx=-14)
    thigh_qa = Image.new("RGB", (1120, 560), (240, 236, 228))
    thigh_qa.paste(c_thigh_l.convert("RGB").crop((460, 1020, 1268, 1620)).resize((545, 540), Image.Resampling.LANCZOS), (10, 10))
    thigh_qa.paste(c_thigh_r.convert("RGB").crop((460, 1020, 1268, 1620)).resize((545, 540), Image.Resampling.LANCZOS), (565, 10))
    thigh_qa.save(os.path.join(SRC_DIR, "qa_thigh_hem_zoom.jpg"), quality=94)

    # Sheet 2: 5 Action Postures + New Expressions & Mouth Chin-Line Check
    p_a, t_a = render_qa_pose("1. Hands Behind + Starry Excited (1.16x Iris)", action_mode="behind", bg_rgba=(24, 26, 36, 255), iris_scale=1.16, brow_dy=-5, mouth_id="mouth_o", star_eyes=True, blush_lines=True)
    p_b, t_b = render_qa_pose("2. Alchemy Flask + Half-Moon Cat (0.80x Iris)", action_mode="flask", bg_rgba=(24, 26, 36, 255), iris_scale=0.80, half_lid=1.0, mouth_id="mouth_cat")
    p_c, t_c = render_qa_pose("3. Rigid Staff + Speaking Mid Mouth (0 Chin Edge)", action_mode="staff", bg_rgba=(24, 26, 36, 255), mouth_id="mouth_mid")
    p_d, t_d = render_qa_pose("4. Pout + Teardrops + Sweat + Shrunk Iris (0.76x)", action_mode="book", bg_rgba=(24, 26, 36, 255), iris_scale=0.76, brow_dy=4, mouth_id="mouth_pout", teardrops=True, sweat_drop=True)

    face_qa = Image.new("RGB", (1160, 560), (20, 22, 30))
    for idx, (canv, title) in enumerate([(p_a, t_a), (p_b, t_b), (p_c, t_c), (p_d, t_d)]):
        fc = canv.convert("RGB").crop((700, 240, 1026, 566)).resize((278, 510), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(fc)
        dr.rectangle([(4, 4), (274, 26)], fill=(0, 0, 0))
        dr.text((8, 8), title[:34], fill=(150, 255, 205))
        face_qa.paste(fc, (10 + idx * 287, 25))
    face_qa.save(os.path.join(SRC_DIR, "qa_head_neck_zoom.jpg"), quality=94)

    panel_w, panel_h = 460, 614
    sheet = Image.new("RGB", (panel_w * 2, panel_h * 2), (18, 20, 28))
    for idx, (canv, title) in enumerate([(p_a, t_a), (p_b, t_b), (p_c, t_c), (p_d, t_d)]):
        thumb = canv.convert("RGB").resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(thumb)
        dr.rectangle([(8, 8), (448, 32)], fill=(0, 0, 0))
        dr.text((14, 13), title, fill=(140, 255, 200))
        sheet.paste(thumb, ((idx % 2) * panel_w, (idx // 2) * panel_h))
    sheet.save(os.path.join(SRC_DIR, "qa_full_a17_states.jpg"), quality=93)
    print("Saved qa_thigh_hem_zoom.jpg, qa_head_neck_zoom.jpg, and qa_full_a17_states.jpg!")


if __name__ == "__main__":
    main()
