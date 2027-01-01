import json
import os
import cv2
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt

WORKSPACE = r"e:\Sophie Neuenmuller"
SRC_DIR = os.path.join(WORKSPACE, "build_tmp", "a17_full")
HEAD_V2_DIR = os.path.join(WORKSPACE, "build_tmp", "a17_head_v15")
OLD_V2_DIR = os.path.join(WORKSPACE, "build_tmp", "a17_head_v2")
SKIN_DIR = os.path.join(WORKSPACE, "web_25d", "assets", "skins", "sophie_a17_noco_full")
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

# True measured iris centers & radii on 1728x2304 canvas (Official Anime/Live2D v1.5-C 1:1 matched to 02_head_4k.png: y=387.4..430.6 tucked under y=380..389 upper lash!)
IRIS_LEFT_CX, IRIS_LEFT_CY = 807.5, 409.0
IRIS_RIGHT_CX, IRIS_RIGHT_CY = 919.5, 409.0
IRIS_RX, IRIS_RY = 19.6, 21.6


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


def extract_clean_fg(
    rgb: np.ndarray,
    punch_hair_holes=True,
    punch_staff_holes=False,
    punch_elbow_holes=False,
):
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

    bg_cand = (dist < 18.0) & (cool_bias > 1.8)
    bg_u8 = bg_cand.astype(np.uint8)
    nl_bg, lbls, stats_bg, _ = cv2.connectedComponentsWithStats(bg_u8, connectivity=8)

    border_labels = set()
    border_labels.update(np.unique(lbls[0, :]).tolist())
    border_labels.update(np.unique(lbls[-1, :]).tolist())
    border_labels.update(np.unique(lbls[:, 0]).tolist())
    border_labels.update(np.unique(lbls[:, -1]).tolist())
    border_labels.discard(0)

    is_bg = np.isin(lbls, list(border_labels))

    yy, xx = np.mgrid[0:h, 0:w]
    pocket_mask = np.zeros((h, w), dtype=bool)
    if punch_hair_holes:
        # Punch ALL enclosed #E2E6EC pockets inside viewer-left flying ponytail AND viewer-right NOCO thin hair loops + bob slits!
        enclosed_hair_labels = []
        for cc_i in range(1, nl_bg):
            if cc_i in border_labels:
                continue
            x0_c, y0_c, w_c, h_c, area_c = stats_bg[cc_i]
            if area_c < 8:
                continue
            if (y0_c >= 250) and (y0_c + h_c <= 560) and (x0_c >= 535) and (x0_c + w_c <= 1135):
                if float(dist[lbls == cc_i].min()) < 8.5:
                    enclosed_hair_labels.append(cc_i)
        if enclosed_hair_labels:
            h_cc_mask = np.isin(lbls, enclosed_hair_labels)
            is_bg = is_bg | h_cc_mask
            pocket_mask = pocket_mask | h_cc_mask
        hair_pocket = (yy >= 270) & (yy <= 558) & (xx >= 540) & (xx <= 1130) & (dist < 12.5) & (cool_bias > 5.0)
        is_bg = is_bg | hair_pocket
        pocket_mask = pocket_mask | hair_pocket

    if punch_staff_holes:
        staff_pocket = (xx >= 1030) & (xx <= 1385) & (yy >= 448) & (yy <= 820) & (dist < 10.5) & (cool_bias > 6.5)
        is_bg = is_bg | staff_pocket
        pocket_mask = pocket_mask | staff_pocket

    if punch_elbow_holes:
        # Punch ALL enclosed #E2E6EC background pockets trapped inside bent elbows (< >) or narrow sleeve-to-coat waist slits (y=540..1145)
        enclosed_elbow_labels = []
        for cc_i in range(1, nl_bg):
            if cc_i in border_labels:
                continue
            x0_c, y0_c, w_c, h_c, area_c = stats_bg[cc_i]
            if area_c < 12:
                continue
            in_y = (y0_c >= 540) and (y0_c + h_c <= 1145)
            in_lr = ((x0_c >= 500) and (x0_c + w_c <= 752)) or ((x0_c >= 976) and (x0_c + w_c <= 1228))
            if in_y and in_lr and float(dist[lbls == cc_i].min()) < 8.0:
                enclosed_elbow_labels.append(cc_i)
        if enclosed_elbow_labels:
            cc_mask = np.isin(lbls, enclosed_elbow_labels)
            is_bg = is_bg | cc_mask
            pocket_mask = pocket_mask | cc_mask
        elbow_tip_fallback = (
            (yy >= 560)
            & (yy <= 1125)
            & (((xx >= 520) & (xx <= 745)) | ((xx >= 983) & (xx <= 1215)))
            & (dist < 13.5)
            & (cool_bias > 5.0)
        )
        is_bg = is_bg | elbow_tip_fallback
        pocket_mask = pocket_mask | elbow_tip_fallback

    # Trim 1-2px Lanczos-brightened cool-white halo pixels hugging ANY narrow enclosed pocket border (hair loops, ponytail, or elbows)
    if np.any(pocket_mask):
        pocket_rim_1px = (
            cv2.dilate(pocket_mask.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
        ) & (~is_bg)
        bright_slit_halo = pocket_rim_1px & (rgb_f.min(axis=2) > 168.0) & (cool_bias > 1.5)
        is_bg = is_bg | bright_slit_halo
        pocket_mask = pocket_mask | bright_slit_halo

    bg_dil2 = cv2.dilate(is_bg.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
    rim_zone = bg_dil2 & (~is_bg)
    pocket_rim_zone = (
        cv2.dilate(pocket_mask.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)), iterations=1) > 0
    ) & (~is_bg) if np.any(pocket_mask) else np.zeros((h, w), dtype=bool)

    raw_a = (~is_bg).astype(np.float32)
    rim_ramp = np.clip((dist - 6.5) / 22.0, 0.0, 1.0)
    pocket_cool_halo = pocket_rim_zone & (rgb_f.min(axis=2) > 135.0) & (cool_bias > 0.0)
    rim_ramp = np.where(pocket_cool_halo, np.minimum(rim_ramp, np.clip((dist - 16.0) / 28.0, 0.0, 1.0) * 0.35), rim_ramp)
    alpha = np.where(rim_zone | pocket_cool_halo, np.minimum(raw_a, rim_ramp), raw_a)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.52)
    alpha = np.where(is_bg & ((dist < 9.0) | pocket_mask), 0.0, alpha)

    fg_bin = ((alpha > 0.75) & (~pocket_cool_halo)).astype(np.uint8) * 255
    eroded = cv2.erode(fg_bin, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)), iterations=1) > 0
    _, nearest_idx = distance_transform_edt(~eroded, return_indices=True)
    interior_rgb = rgb_f[nearest_idx[0], nearest_idx[1]]

    safe_a = np.maximum(alpha[:, :, None], 0.25)
    unpremult = np.clip((rgb_f - (1.0 - alpha[:, :, None]) * bg[None, None, :]) / safe_a, 0.0, 255.0)
    clean_rim_rgb = np.where(pocket_rim_zone[:, :, None], 0.20 * unpremult + 0.80 * interior_rgb, 0.55 * unpremult + 0.45 * interior_rgb)

    decontam_rgb = np.where(((alpha[:, :, None] > 0.01) & (alpha[:, :, None] < 0.94)) | pocket_rim_zone[:, :, None], clean_rim_rgb, rgb_f)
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
        "file": f"assets/skins/sophie_a17_noco_full/layers/{fname}",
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
        score = dist - min(area, 600) * 0.015
        if dist < 24.0 and score < best_score:
            best_score = score
            best_lbl = i
    out = np.zeros_like(mask_u8)
    if best_lbl > 0:
        out[lbls == best_lbl] = 255
    return out


def main():
    print("1. Loading & ECC-aligning full-body variants (Stage 1A.2 Final Benchmark)...")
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
    greet_2x = load_aligned_2x("02_action_greet.jpg")
    akimbo_2x = load_aligned_2x("02_action_akimbo.jpg")

    print("2. Loading & ECC-aligning NOCO Baby-Face 4K 1024x1024 head v2 & expression patches...")
    hcrop_ref = np.array(Image.open(os.path.join(SRC_DIR, "01_head_crop_for_4k.png")).convert("RGB"))
    collar_anchor_mask = np.zeros((1024, 1024), dtype=np.uint8)
    collar_anchor_mask[660:1010, 140:884] = 255

    print(" Aligning NOCO master head 02_head_4k.png to body collar/pendant anchor:")
    h4k_raw = np.array(Image.open(os.path.join(HEAD_V2_DIR, "02_head_4k.png")).convert("RGB"))
    h4k_1024 = ecc_align_rgb(hcrop_ref, h4k_raw, collar_anchor_mask)
    hx0, hy0, hx1, hy1 = HEAD_BOX
    h4k_664 = cv2.resize(h4k_1024, (hx1 - hx0, hy1 - hy0), interpolation=cv2.INTER_LANCZOS4)

    # Align all v1.5 head patches strictly on the invariant collar/neck anchor (y=660..1010) so headscarf rounding NEVER shifts the face by 1.4px!
    head_inv_mask = collar_anchor_mask.copy()

    def load_head_patch_in_full(fname, match_to=None):
        print(f" Aligning v2 head patch {fname}:")
        im = np.array(Image.open(os.path.join(HEAD_V2_DIR, fname)).convert("RGB"))
        al_1024 = ecc_align_rgb(h4k_1024, im, head_inv_mask)
        if match_to is not None:
            cheek_m = np.zeros((1024, 1024), dtype=np.float32)
            cheek_m[465:535, 360:435] = 1.0
            cheek_m[465:535, 590:665] = 1.0
            al_1024 = match_skin_tone(al_1024, match_to, cheek_m)
        al_664 = cv2.resize(al_1024, (hx1 - hx0, hy1 - hy0), interpolation=cv2.INTER_LANCZOS4)
        return al_1024, al_664

    _, hoccl_664 = load_head_patch_in_full("03_head_bare_occl.png", match_to=h4k_1024)
    _, hblink_664 = load_head_patch_in_full("03_head_blink.png", match_to=h4k_1024)
    _, hhappy_664 = load_head_patch_in_full("03_head_happy_open.png", match_to=h4k_1024)
    _, hcat_664 = load_head_patch_in_full("03_head_cat_halfmoon.png", match_to=h4k_1024)
    _, hstar_664 = load_head_patch_in_full("03_head_o_starry.png", match_to=h4k_1024)
    _, hpout_664 = load_head_patch_in_full("03_head_pout_sweat.png", match_to=h4k_1024)

    fuse_mask = poly_mask(
        (hy1 - hy0, hx1 - hx0),
        [(18, 16), (646, 16), (646, 485), (525, 555), (140, 555), (18, 485)],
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
    # Keep original body master (orig_body_rgb / orig_body_a) 100% untouched for torso, whale pendant & stand-up coat collar ("只换头不换身" -> zero collarbone seam & razor-sharp gold collar trim)!
    orig_body_rgb, orig_body_a = extract_clean_fg(master_2x, punch_hair_holes=True, punch_elbow_holes=True)
    base_rgb, base_a = extract_clean_fg(master_fused, punch_hair_holes=True, punch_elbow_holes=True)
    peel1_rgb, peel1_a = extract_clean_fg(peel1_2x, punch_hair_holes=True)
    peel2_rgb, peel2_a = extract_clean_fg(peel2_2x, punch_hair_holes=True)
    staff_rgb, staff_a = extract_clean_fg(staff_2x, punch_hair_holes=True, punch_staff_holes=True, punch_elbow_holes=True)
    book_rgb, book_a = extract_clean_fg(book_2x, punch_hair_holes=True, punch_elbow_holes=True)
    flask_rgb, flask_a = extract_clean_fg(flask_2x, punch_hair_holes=True, punch_staff_holes=True, punch_elbow_holes=True)
    behind_rgb, behind_a = extract_clean_fg(behind_2x, punch_hair_holes=True, punch_elbow_holes=True)
    greet_rgb, greet_a = extract_clean_fg(greet_2x, punch_hair_holes=True, punch_staff_holes=True, punch_elbow_holes=True)
    akimbo_rgb, akimbo_a = extract_clean_fg(akimbo_2x, punch_hair_holes=True, punch_elbow_holes=True)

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
        (536, 305),
        (692, 315),
        (722, 358),
        (726, 415),
        (718, 475),
        (698, 514),
        (536, 514),
    ]
    pt_zone = poly_mask((FULL_H, FULL_W), ponytail_poly, feather=1.2)
    pt_vis_a = pt_zone * (1.0 - is_left_scarf.astype(np.float32)) * base_a

    pt_root_ext = poly_mask(
        (FULL_H, FULL_W),
        [(692, 340), (754, 352), (756, 468), (710, 480)],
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
            pivot=(722, 382),
        )
    )

    # =========================================================================
    # LAYER 2: HEAD SILHOUETTE MASK (NOCO Round Baby-Face + Choppy Bob + Right Hair Loops)
    # =========================================================================
    jaw_poly = [
        (756, 395),
        (766, 442),
        (780, 462),
        (800, 484),
        (826, 503),
        (848, 513),
        (863, 518),
        (878, 513),
        (900, 504),
        (924, 486),
        (944, 465),
        (960, 442),
        (970, 395),
    ]
    face_jaw_mask = poly_mask((FULL_H, FULL_W), jaw_poly, feather=1.0)
    is_teal_collar = (g_f > r_f + 8.0) & (b_f > r_f + 18.0) & (yy > 494)
    is_gold_collar_rim = (yy > 498) & ((xx < 788) | (xx > 938)) & (r_f > 175.0) & (g_f > 145.0) & ((g_f - b_f) > 28.0)
    hair_bob_zone = poly_mask(
        (FULL_H, FULL_W),
        [(672, 345), (1095, 345), (1095, 518), (976, 518), (968, 550), (924, 550), (924, 496), (802, 496), (802, 550), (758, 550), (750, 518), (672, 518)],
        feather=1.2,
    )
    # Below y=506 (inner face-framing locks dipping past collar top), require authentic wine-burgundy hair hue so zero collar/neck skin enters head_base!
    is_lower_hair = (hair_bob_zone > 0.3) & (~is_teal_collar) & (~is_gold_collar_rim) & ((yy <= 506) | (wine_score > 16.0))
    upper_head_box = (yy <= 476).astype(np.float32)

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

    true_pink_thigh = (yy >= 1335) & (peel1_a > 0.3) & ((p1_r - p1_g) > 36.0) & ((p1_g - p1_b) < 8.5) & (p1_r > 205.0)
    thigh_horiz = cv2.dilate(true_pink_thigh.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_RECT, (27, 1)), iterations=1) > 0
    thigh_below = np.maximum.accumulate(thigh_horiz.astype(np.uint8), axis=0) > 0

    skirt_raw = (peel1_a > 0.25) & (yy >= 895) & (yy <= 1372) & (~thigh_below)
    skirt_u8 = cv2.morphologyEx(skirt_raw.astype(np.uint8) * 255, cv2.MORPH_OPEN, kernel3)
    skirt_a = keep_largest_cc(skirt_u8.astype(np.float32) / 255.0, min_area=4000) * peel1_a
    skirt_a *= cv2.GaussianBlur((~thigh_below).astype(np.float32), (3, 3), 0.55)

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
    # LAYER 5: WHALE PENDANT & TORSO INNER (100% Original Body Master -> Zero Collarbone Seam!)
    # =========================================================================
    pendant_zone = poly_mask(
        (FULL_H, FULL_W),
        [(816, 540), (912, 540), (925, 592), (915, 622), (812, 622), (806, 588)],
        feather=1.0,
    )
    chest_skin_dist = np.linalg.norm(orig_body_rgb.astype(np.float32) - np.array([251.0, 232.0, 226.0]), axis=2)
    pendant_core = (pendant_zone > 0.4) & (chest_skin_dist > 25.0)
    pendant_u8 = cv2.morphologyEx(pendant_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel3)
    pendant_a = cv2.GaussianBlur(pendant_u8.astype(np.float32) / 255.0, (3, 3), 0.55) * pendant_zone * orig_body_a
    manifest_layers.append(
        save_trimmed_layer(
            "whale_pendant",
            np.dstack([orig_body_rgb, np.clip(pendant_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=21,
            group="pendant",
            pivot=(863, 550),
        )
    )

    torso_rgb = peel1_rgb.copy()
    neck_chest_patch_mask = poly_mask(
        (FULL_H, FULL_W),
        [(805, 505), (922, 505), (930, 625), (798, 625)],
        feather=10.0,
    )
    pendant_inp = cv2.dilate((pendant_u8 > 0).astype(np.uint8) * 255, kernel5, iterations=1)
    master_no_pendant = cv2.inpaint(orig_body_rgb, pendant_inp, 10, cv2.INPAINT_TELEA)
    # Match master_no_pendant skin brightness seamlessly to peel1 chest skin so neck_chest_patch_mask has ZERO horizontal step!
    chest_cal_m = ((xx >= 808) & (xx <= 918) & (yy >= 605) & (yy <= 645)).astype(np.float32)
    master_no_pendant = match_skin_tone(master_no_pendant, torso_rgb, chest_cal_m)
    torso_rgb = np.clip(
        torso_rgb.astype(np.float32) * (1.0 - neck_chest_patch_mask[:, :, None])
        + master_no_pendant.astype(np.float32) * neck_chest_patch_mask[:, :, None],
        0,
        255,
    ).astype(np.uint8)

    neck_sample = orig_body_rgb[515:525, 836:890].reshape(-1, 3).astype(np.float32)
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
            (1004, 775),
            (1014, 865),
            (1036, 945),
            (920, 992),
            (864, 962),
            (808, 992),
            (692, 945),
            (714, 865),
            (724, 775),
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
    # LAYER 6: STEP-FREE A-LINE COAT PANELS + 6 POSTURES + TRANSIENT GREET WAVE
    # =========================================================================
    # Stage 1A.2 Guardrail 6: Blend 02_action_behind.jpg ONLY below y=1045..1085 (well BELOW behind-back upper sleeves y<=1005!)
    # AND constrain outer edges strictly to the continuous smooth A-line coat silhouette!
    behind_lower_blend = np.clip((yy - 1045.0) / 40.0, 0.0, 1.0)
    coat_src_rgb = np.clip(
        orig_body_rgb.astype(np.float32) * (1.0 - behind_lower_blend[:, :, None])
        + behind_rgb.astype(np.float32) * behind_lower_blend[:, :, None],
        0,
        255,
    ).astype(np.uint8)
    # Clean ONLY true dark wine-red hair tips (R-G > 32 AND G < 115, strictly preserving bright warm gold collar trim where G > 140!)
    collar_hair_overlap = (
        (yy >= 492)
        & (yy <= 558)
        & (((xx >= 752) & (xx <= 806)) | ((xx >= 920) & (xx <= 976)))
        & ((coat_src_rgb[:, :, 0].astype(np.float32) - coat_src_rgb[:, :, 1].astype(np.float32)) > 32.0)
        & (coat_src_rgb[:, :, 1] < 118)
    )
    collar_hair_inp = cv2.dilate(collar_hair_overlap.astype(np.uint8) * 255, kernel3, iterations=1)
    coat_src_rgb = cv2.inpaint(coat_src_rgb, collar_hair_inp, 5, cv2.INPAINT_TELEA)

    # Exact smooth A-line outer coat boundary passing cleanly through the natural armpit-waist gap in master_fused:
    # Left outer edge: (696,578)->(706,650)->(710,770)->(699,860)->(682,905)->(666,945)->(650,985)->(632,1025)->(572,1120)->(340,1520)
    coat_front_left_poly = poly_mask(
        (FULL_H, FULL_W),
        [
            (696, 578),
            (710, 520),
            (826, 495),
            (824, 540),
            (772, 595),
            (758, 705),
            (750, 865),
            (716, 1060),
            (672, 1280),
            (638, 1470),
            (620, 1645),
            (340, 1645),
            (340, 1440),
            (554, 1135),
            (614, 1055),
            (632, 1022),
            (650, 985),
            (667, 945),
            (683, 902),
            (698, 858),
            (710, 775),
            (706, 650),
        ],
        feather=1.2,
    )
    coat_front_right_poly = poly_mask(
        (FULL_H, FULL_W),
        [
            (902, 495),
            (1018, 520),
            (1032, 578),
            (1022, 650),
            (1018, 775),
            (1030, 858),
            (1045, 902),
            (1061, 945),
            (1078, 985),
            (1096, 1022),
            (1114, 1055),
            (1174, 1135),
            (1388, 1440),
            (1388, 1645),
            (1108, 1645),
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

    coat_raw_a = orig_body_a * (1.0 - behind_lower_blend) + behind_a * behind_lower_blend
    chin_only_trim = ((xx >= 828) & (xx <= 898) & (yy < 506)).astype(np.float32)
    coat_armless_a = coat_raw_a * (1.0 - chin_only_trim) * ((yy >= 492) & (yy <= 1648)).astype(np.float32)

    cfl_a = keep_largest_cc(coat_armless_a * coat_front_left_poly)
    cfr_a = keep_largest_cc(coat_armless_a * coat_front_right_poly)

    # Automated QA Assertion: Coat waist/underarm outer silhouette from y=855..1150 MUST be smooth with ZERO 39px waist step!
    cfl_x_mins = []
    for y_chk in range(855, 1151):
        xs_c = np.where(cfl_a[y_chk] > 0.25)[0]
        cfl_x_mins.append(int(xs_c.min()))
    max_coat_jump = int(np.max(np.abs(np.diff(cfl_x_mins))))
    print(f"  [QA] coat_front_left max row-to-row waist outer edge step (y=855..1150): {max_coat_jump}px (must be <= 3px, was 39px)")
    assert max_coat_jump <= 3, f"Coat outer edge jump too large: {max_coat_jump}px!"

    coat_panels_union = np.clip(cfl_a + cfr_a, 0.0, 1.0)
    # Only subtract true lower coat body below y=985 (where idle cuffs cross behind/beside lower flared coat), NEVER carving into upper/mid sleeves!
    true_coat_lower_mask = cv2.GaussianBlur(
        (cv2.dilate(((coat_panels_union > 0.42) & (yy > 995)).astype(np.uint8) * 255, kernel3, iterations=1) > 0).astype(np.float32),
        (3, 3),
        0.5,
    )

    # Guardrail 9: Any synthetic shoulder overlap tab (z=22,23) MUST stay strictly inside an eroded interior of coat_panels_union (z=25,26)
    # and strictly above y<=698 (where capeW === 0 in sophie25d.js), so 0 synthetic teal pixels EVER protrude into open underarm/elbow air!
    coat_tab_guard = cv2.GaussianBlur(
        (
            cv2.erode(
                (coat_panels_union > 0.88).astype(np.uint8) * 255,
                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)),
                iterations=1,
            )
            > 0
        ).astype(np.float32),
        (5, 5),
        1.0,
    )

    def build_arm_with_shoulder_tab(src_rgb, src_a, zone_mask, is_left: bool):
        vis_a = src_a * zone_mask
        if is_left:
            tab_pts = [(714, 586), (758, 594), (756, 698), (722, 698)]
            sample_box = src_rgb[615:700, 640:685]
        else:
            tab_pts = [(970, 594), (1014, 586), (1006, 698), (972, 698)]
            sample_box = src_rgb[615:700, 1043:1088]
        tab_poly = poly_mask((FULL_H, FULL_W), tab_pts, feather=3.5) * coat_tab_guard
        leaked_tab_px = int(((tab_poly > 0.005) & (coat_panels_union < 0.85)).sum())
        assert leaked_tab_px == 0, f"Synthetic shoulder tab leaked {leaked_tab_px}px outside coat front panel!"
        teal_med = np.median(sample_box.reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
        arm_rgb = np.where((vis_a[:, :, None] < 0.45) & (tab_poly[:, :, None] > 0.05), teal_med[None, None, :], src_rgb)
        total_a = np.maximum(vis_a, tab_poly * 0.97 * (yy >= 584).astype(np.float32))
        clean_rgb = fill_transparent_rgb_nearest(arm_rgb, total_a)
        return np.dstack([clean_rgb, np.clip(total_a * 255.0, 0, 255).astype(np.uint8)])

    # Smooth sleeve boundary matching the outer side of the natural armpit-waist gap!
    left_sleeve_outer_poly = [
        (280, 560),
        (696, 578),
        (706, 650),
        (708, 775),
        (694, 858),
        (677, 902),
        (661, 945),
        (644, 985),
        (626, 1025),
        (560, 1275),
        (280, 1275),
    ]
    right_sleeve_outer_poly = [
        (1032, 578),
        (1448, 560),
        (1448, 1275),
        (1168, 1275),
        (1102, 1025),
        (1084, 985),
        (1067, 945),
        (1051, 902),
        (1034, 858),
        (1020, 775),
        (1022, 650),
    ]

    # 1) ACTION: IDLE ARMS (complete unbroken sleeves + generous underarm tab!)
    left_idle_zone = poly_mask((FULL_H, FULL_W), left_sleeve_outer_poly, feather=1.0) * (1.0 - true_coat_lower_mask)
    right_idle_zone = poly_mask((FULL_H, FULL_W), right_sleeve_outer_poly, feather=1.0) * (1.0 - true_coat_lower_mask)

    manifest_layers.append(
        save_trimmed_layer(
            "arm_idle_left",
            build_arm_with_shoulder_tab(orig_body_rgb, orig_body_a, left_idle_zone, is_left=True),
            z_index=22,
            group="arm_l",
            pivot=(702, 608),
            extra={"actionMode": "idle"},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_idle_right",
            build_arm_with_shoulder_tab(orig_body_rgb, orig_body_a, right_idle_zone, is_left=False),
            z_index=23,
            group="arm_r",
            pivot=(1026, 608),
            extra={"actionMode": "idle"},
        )
    )

    # 2) ACTION: HANDS BEHIND BACK (tucked upper sleeves behind coat_front_left/right!)
    behind_left_zone = poly_mask(
        (FULL_H, FULL_W),
        [(600, 575), (698, 578), (708, 660), (704, 985), (600, 985)],
        feather=1.2,
    ) * (1.0 - coat_panels_union * 0.96)
    behind_right_zone = poly_mask(
        (FULL_H, FULL_W),
        [(1030, 578), (1128, 575), (1128, 985), (1024, 985), (1020, 660)],
        feather=1.2,
    ) * (1.0 - coat_panels_union * 0.96)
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

    # 3) ACTION: AKIMBO (双手叉腰 — Upper sleeves z=22,23 behind collar + Forearms/Cuffs/Hands z=27,28 in front of coat!)
    # Compose armless body reference (torso + skirt + coat) to isolate exact akimbo forearms & fingers over coat/skirt!
    armless_comp = np.full((FULL_H, FULL_W, 3), [225.0, 230.0, 236.0], dtype=np.float32)
    for l_rgb, l_a in [(peel1_rgb, np.clip(torso_a + skirt_a, 0, 1)), (coat_src_rgb, coat_panels_union)]:
        armless_comp = armless_comp * (1.0 - l_a[:, :, None]) + l_rgb.astype(np.float32) * l_a[:, :, None]
    diff_akimbo = np.linalg.norm(akimbo_rgb.astype(np.float32) - armless_comp, axis=2)

    ak_upper_l_zone = poly_mask(
        (FULL_H, FULL_W),
        [(440, 565), (698, 578), (708, 650), (704, 742), (622, 770), (440, 765)],
        feather=2.0,
    ) * (1.0 - coat_panels_union * 0.92)
    ak_upper_r_zone = poly_mask(
        (FULL_H, FULL_W),
        [(1030, 578), (1288, 565), (1288, 765), (1106, 770), (1024, 742), (1020, 650)],
        feather=2.0,
    ) * (1.0 - coat_panels_union * 0.92)

    manifest_layers.append(
        save_trimmed_layer(
            "arm_akimbo_upper_left",
            build_arm_with_shoulder_tab(akimbo_rgb, akimbo_a, ak_upper_l_zone, is_left=True),
            z_index=22,
            group="arm_l_akimbo",
            pivot=(702, 608),
            extra={"actionMode": "akimbo"},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_akimbo_upper_right",
            build_arm_with_shoulder_tab(akimbo_rgb, akimbo_a, ak_upper_r_zone, is_left=False),
            z_index=23,
            group="arm_r_akimbo",
            pivot=(1026, 608),
            extra={"actionMode": "akimbo"},
        )
    )

    body_overlap_guard = (
        cv2.dilate(
            ((coat_panels_union + torso_a + skirt_a) > 0.12).astype(np.uint8) * 255,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)),
            iterations=1,
        )
        > 0
    )

    def extract_akimbo_forearm(is_left: bool):
        if is_left:
            # Follow natural inner elbow crease at y=722..778 (since enclosed #E2E6EC pocket is already alpha=0!), staying >20px clear of coat outer edge at y=755..884!
            f_box = poly_mask(
                (FULL_H, FULL_W),
                [(445, 722), (684, 722), (682, 748), (636, 782), (636, 862), (682, 886), (772, 892), (772, 1012), (662, 1006), (540, 1028), (445, 925)],
                feather=1.2,
            )
            cuff_x_ok = xx <= 674
        else:
            f_box = poly_mask(
                (FULL_H, FULL_W),
                [(1044, 722), (1283, 722), (1283, 925), (1188, 1028), (1066, 1006), (956, 1012), (956, 892), (1046, 886), (1092, 862), (1092, 782), (1046, 748)],
                feather=1.2,
            )
            cuff_x_ok = xx >= 1054

        ak_r = akimbo_rgb[:, :, 0].astype(np.float32)
        ak_g = akimbo_rgb[:, :, 1].astype(np.float32)
        ak_b = akimbo_rgb[:, :, 2].astype(np.float32)
        is_red_skirt_px = ((ak_r - ak_g) > 54.0) & (ak_g < 108.0)
        is_teal_coat_px = (ak_b > ak_r + 12.0) & (ak_g > ak_r + 4.0)
        is_gold_btn_px = (ak_r > 165.0) & (ak_g > 130.0) & (ak_b < 120.0) & ((ak_g - ak_b) > 32.0)

        is_hand_skin = (
            (yy >= 884)
            & (yy <= 1010)
            & (ak_r > 202.0)
            & (ak_g > 152.0)
            & ((ak_r - ak_b) > 16.0)
            & ((ak_r - ak_g) > 12.0)
            & (~is_red_skirt_px)
            & (~is_gold_btn_px)
        )
        # Include 2px dark finger ink contour tightly hugging porcelain hand skin (excluding red skirt, teal coat & gold coat buttons)
        hand_with_ink = (
            cv2.dilate((is_hand_skin & (f_box > 0.2)).astype(np.uint8) * 255, kernel5, iterations=1) > 0
        ) & (~is_red_skirt_px) & (~is_teal_coat_px) & (~is_gold_btn_px) & ((diff_akimbo > 14.0) | is_hand_skin)

        is_white_cuff = (
            cuff_x_ok
            & (yy >= 820)
            & (yy <= 1022)
            & (np.minimum(np.minimum(ak_r, ak_g), ak_b) > 176.0)
            & ((ak_r - ak_b) < 26.0)
        )

        outside_body = (~body_overlap_guard) & (akimbo_a > 0.25)
        over_body = body_overlap_guard & (akimbo_a > 0.25) & (hand_with_ink | is_white_cuff)
        core = (f_box > 0.25) & (outside_body | over_body)
        core_u8 = cv2.morphologyEx(core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel3)
        fa = keep_largest_cc(core_u8.astype(np.float32) / 255.0, min_area=1800) * akimbo_a
        # Smooth top join at y=724..748 over arm_akimbo_upper_*
        top_ramp = np.clip((yy - 722.0) / 18.0, 0.0, 1.0)
        fa = cv2.GaussianBlur(fa * top_ramp, (3, 3), 0.45)
        clean = fill_transparent_rgb_nearest(akimbo_rgb, fa)
        return np.dstack([clean, np.clip(fa * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(
        save_trimmed_layer(
            "arm_akimbo_forearm_left",
            extract_akimbo_forearm(is_left=True),
            z_index=27,
            group="arm_l_akimbo_front",
            pivot=(680, 910),
            extra={"actionMode": "akimbo"},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_akimbo_forearm_right",
            extract_akimbo_forearm(is_left=False),
            z_index=28,
            group="arm_r_akimbo_front",
            pivot=(1048, 910),
            extra={"actionMode": "akimbo"},
        )
    )

    # 4) TRANSIENT GESTURE: VERTICAL RAISED HAND WAVE (greet — 3D Cuff Sandwich: Sleeve z=23 < Waving Hand z=27 < White Cuff Lip z=28!)
    greet_left_zone = poly_mask((FULL_H, FULL_W), left_sleeve_outer_poly, feather=1.0) * (1.0 - true_coat_lower_mask)
    manifest_layers.append(
        save_trimmed_layer(
            "arm_greet_left",
            build_arm_with_shoulder_tab(greet_rgb, greet_a, greet_left_zone, is_left=True),
            z_index=22,
            group="arm_l_greet",
            pivot=(702, 608),
            extra={"actionMode": "greet"},
        )
    )

    # Extract upright bare waving palm + wrist (y=480..722, x=1125..1325) cleanly via skin tone + enclosed hand contour!
    gr_r = greet_rgb[:, :, 0].astype(np.float32)
    gr_g = greet_rgb[:, :, 1].astype(np.float32)
    gr_b = greet_rgb[:, :, 2].astype(np.float32)
    greet_hand_box = poly_mask(
        (FULL_H, FULL_W),
        [(1125, 475), (1330, 475), (1330, 726), (1245, 726), (1182, 714), (1125, 678)],
        feather=1.0,
    )
    is_greet_skin = (gr_r > 195.0) & (gr_g > 155.0) & ((gr_r - gr_b) > 16.0) & ((gr_r - gr_g) > 12.0)
    # Include finger dark outlines tightly adjacent to skin above the white cuff!
    skin_dil = cv2.dilate((is_greet_skin & (greet_hand_box > 0.25) & (greet_a > 0.3)).astype(np.uint8) * 255, kernel5, iterations=1) > 0
    is_white_cuff_px = (np.minimum(np.minimum(gr_r, gr_g), gr_b) > 208.0) & ((gr_r - gr_b) < 15.0) & (yy > 662)
    hand_raw = skin_dil & (greet_a > 0.25) & (greet_hand_box > 0.2) & (~is_white_cuff_px)
    hand_u8 = keep_single_closest_cc(cv2.morphologyEx(hand_raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel3), 1218.0, 595.0, min_area=400)
    hand_vis_a = cv2.GaussianBlur(hand_u8.astype(np.float32) / 255.0, (3, 3), 0.45) * greet_a

    # Add 22px downward porcelain wrist-skin anchor tab tucked INSIDE the cuff opening so ±12° waving NEVER opens a wrist gap!
    wrist_tab_poly = poly_mask(
        (FULL_H, FULL_W),
        [(1162, 682), (1222, 696), (1216, 738), (1154, 724)],
        feather=3.0,
    )
    wrist_skin_med = np.median(greet_rgb[635:675, 1175:1215].reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
    hand_rgb_ext = np.where((hand_vis_a[:, :, None] < 0.45) & (wrist_tab_poly[:, :, None] > 0.05), wrist_skin_med[None, None, :], greet_rgb)
    hand_total_a = np.maximum(hand_vis_a, wrist_tab_poly * 0.98)
    hand_clean_rgb = fill_transparent_rgb_nearest(hand_rgb_ext, hand_total_a)

    # Raised greet sleeve (z=23): remove bare waving hand above cuff & fill cuff inner opening with authentic cuff-hollow lavender-gray!
    greet_sleeve_zone = poly_mask(
        (FULL_H, FULL_W),
        [(1022, 575), (1115, 575), (1298, 668), (1298, 975), (1045, 975), (1022, 835)],
        feather=1.0,
    ) * (1.0 - coat_panels_union * 0.95)
    cuff_inner_shade = np.median(greet_rgb[725:765, 1218:1255].reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
    greet_sleeve_src_rgb = np.where((hand_vis_a[:, :, None] > 0.25) & (yy[:, :, None] > 655), cuff_inner_shade[None, None, :], greet_rgb)
    greet_sleeve_clean_a = greet_a * greet_sleeve_zone * (1.0 - hand_vis_a * (yy < 702).astype(np.float32))
    greet_sleeve_rgba = build_arm_with_shoulder_tab(greet_sleeve_src_rgb, greet_sleeve_clean_a, np.ones((FULL_H, FULL_W), dtype=np.float32), is_left=False)

    # Front folded white cuff collar lip (z=28, sits OVER the waving wrist tab for true 3D sleeve opening!)
    cuff_lip_zone = poly_mask(
        (FULL_H, FULL_W),
        [(1112, 672), (1202, 704), (1245, 765), (1212, 818), (1108, 760)],
        feather=1.2,
    )
    cuff_lip_a = cuff_lip_zone * greet_a * (1.0 - (hand_vis_a * (yy < 692).astype(np.float32)))
    cuff_lip_rgb = fill_transparent_rgb_nearest(greet_rgb, cuff_lip_a)

    manifest_layers.append(
        save_trimmed_layer(
            "arm_greet_sleeve_right",
            greet_sleeve_rgba,
            z_index=23,
            group="arm_r_greet",
            pivot=(1026, 610),
            extra={"actionMode": "greet", "wristX": 1192.0, "wristY": 706.0},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_greet_hand_right",
            np.dstack([hand_clean_rgb, np.clip(hand_total_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=27,
            group="hand_r_greet",
            pivot=(1192, 706),
            extra={"actionMode": "greet", "rigid": True, "wristX": 1192.0, "wristY": 706.0},
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_greet_cuff_lip",
            np.dstack([cuff_lip_rgb, np.clip(cuff_lip_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=28,
            group="cuff_r_greet",
            pivot=(1026, 610),
            extra={"actionMode": "greet"},
        )
    )

    # 5) ACTION: STAFF — SPLIT INTO SOFT SLEEVE + 100% RIGID STAFF PROP!
    staff_left_zone = poly_mask((FULL_H, FULL_W), left_sleeve_outer_poly, feather=1.0) * (1.0 - true_coat_lower_mask)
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
            (1020, 815),
            (1022, 650),
            (1032, 578),
        ],
        feather=1.0,
    )

    prop_staff_a = keep_largest_cc(staff_a * staff_prop_poly, min_area=2000)
    sleeve_staff_zone = np.clip(staff_all_right_zone * (1.0 - staff_prop_poly * 0.96), 0.0, 1.0)
    sleeve_staff_rgba = build_arm_with_shoulder_tab(staff_rgb, staff_a, sleeve_staff_zone, is_left=False)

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

    # 6) ACTION: GLOWING ALCHEMY FLASK — SPLIT INTO LEFT ARM + RIGHT SLEEVE + 100% RIGID FLASK PROP!
    flask_left_zone = poly_mask((FULL_H, FULL_W), left_sleeve_outer_poly, feather=1.0) * (1.0 - true_coat_lower_mask)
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
            (1020, 805),
            (1022, 650),
        ],
        feather=1.0,
    ) * (1.0 - true_coat_lower_mask)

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

    # 7) ACTION: READING ALCHEMY RECIPE BOOK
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

    # Save Step-Free Smooth A-Line Outer Coat Front Panels (z=25, 26)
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

    # Smooth Curved Coat Back Hem Lining (z=5)
    beige_lining_med = np.median(behind_rgb[1355:1395, 650:685].reshape(-1, 3).astype(np.float32), axis=0)
    navy_border_med = np.median(behind_rgb[1415:1430, 645:685].reshape(-1, 3).astype(np.float32), axis=0)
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
    # LAYER 7: 4K HEAD BASE, SPOTLESS SCLERA, TRUE IRIS DISCS, SYMMETRIC DUAL
    #          CATCHLIGHTS, 4-DOF BROWS, HALF-MOON LIDS, 6 MOUTHS & DECALS
    # =========================================================================
    # Extract delicate thin curved eyebrows at 02_head_4k.png's exact true eyebrow height (peak y=344, outer tip y=352 -> ZERO double-brow offset!)
    brow_zone_l = poly_mask((FULL_H, FULL_W), [(773, 336), (835, 336), (835, 358), (773, 358)], feather=1.5)
    brow_zone_r = poly_mask((FULL_H, FULL_W), [(891, 336), (953, 336), (953, 358), (891, 358)], feather=1.5)
    brow_union_zone = np.clip(brow_zone_l + brow_zone_r, 0.0, 1.0)

    forehead_skin_sample = occl_rgb[280:320, 818:908].reshape(-1, 3).astype(np.float32)
    fskin_med = np.median(forehead_skin_sample, axis=0)
    brow_dark_mask = (
        (poly_mask((FULL_H, FULL_W), [(772, 328), (838, 328), (838, 368), (772, 368)], feather=1.0) + poly_mask((FULL_H, FULL_W), [(888, 328), (954, 328), (954, 368), (888, 368)], feather=1.0)) > 0.1
    ) & (np.linalg.norm(occl_rgb.astype(np.float32) - fskin_med[None, None, :], axis=2) > 15.0)
    brow_inp_u8 = cv2.dilate(brow_dark_mask.astype(np.uint8) * 255, kernel5, iterations=1)
    occl_browless_rgb = cv2.inpaint(occl_rgb, brow_inp_u8, 7, cv2.INPAINT_TELEA)

    # Synthesize slender 2.5px curved anime eyebrows at 02_head_4k.png's exact y=344..352 coordinates!
    brow_canvas_l = np.zeros((FULL_H * 2, FULL_W * 2), dtype=np.uint8)
    brow_canvas_r = np.zeros((FULL_H * 2, FULL_W * 2), dtype=np.uint8)
    pts_bl = np.array([[775, 352], [789, 346], [805, 344], [820, 345], [832, 348]], dtype=np.int32) * 2
    pts_br = np.array([[895, 348], [907, 345], [922, 344], [938, 346], [952, 352]], dtype=np.int32) * 2
    cv2.polylines(brow_canvas_l, [pts_bl], False, 238, thickness=4, lineType=cv2.LINE_AA)
    cv2.polylines(brow_canvas_r, [pts_br], False, 238, thickness=4, lineType=cv2.LINE_AA)
    br_a_l = cv2.resize(brow_canvas_l, (FULL_W, FULL_H), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    br_a_r = cv2.resize(brow_canvas_r, (FULL_W, FULL_H), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    taper_l = np.clip(1.0 - np.abs(xx - 805.0) / 31.0, 0.28, 1.0)
    taper_r = np.clip(1.0 - np.abs(xx - 922.0) / 31.0, 0.28, 1.0)
    brow_l_a = cv2.GaussianBlur(br_a_l * taper_l, (3, 3), 0.42) * brow_zone_l * head_silhouette_a
    brow_r_a = cv2.GaussianBlur(br_a_r * taper_r, (3, 3), 0.42) * brow_zone_r * head_silhouette_a

    head_rgb = base_rgb.copy()
    # Strictly protect side/temple wine hair on base_rgb (x<764 or x>961, medium wine G=48..170) while allowing dark outer eyelash flick tips (G<48 inside x=756..960) to be cleanly erased from head_base!
    base_side_hair = ((wine_score > 21.0) & (g_f >= 48.0) & (g_f < 170.0) & ((xx < 764) | (xx > 961))).astype(np.uint8) * 255
    not_base_side_hair = 1.0 - cv2.GaussianBlur(
        cv2.dilate(base_side_hair, kernel3, iterations=1).astype(np.float32) / 255.0,
        (5, 5),
        1.0,
    )
    occl_is_porcelain = (
        (occl_browless_rgb[:, :, 1] > 186)
        & ((occl_browless_rgb[:, :, 0].astype(np.float32) - occl_browless_rgb[:, :, 1].astype(np.float32)) < 52.0)
    ).astype(np.float32)
    occl_porcelain_mask = cv2.GaussianBlur(occl_is_porcelain, (5, 5), 1.2)

    forehead_poly = [
        (762, 246),
        (812, 228),
        (864, 226),
        (916, 230),
        (962, 250),
        (964, 340),
        (954, 369),
        (892, 371),
        (864, 373),
        (835, 371),
        (772, 369),
        (760, 340),
    ]
    forehead_blend = poly_mask((FULL_H, FULL_W), forehead_poly, feather=5.0) * not_base_side_hair * occl_porcelain_mask
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - forehead_blend[:, :, None])
        + occl_browless_rgb.astype(np.float32) * forehead_blend[:, :, None]
    ).astype(np.uint8)

    # Erase ONLY the tiny central bangs strand tip (x=834..892, y=366..386) on head_rgb using surrounding bright porcelain nose-bridge skin (ZERO pinkish occl shadow on nose bridge!)
    glabella_bang_tip = (
        (xx >= 834)
        & (xx <= 892)
        & (yy >= 366)
        & (yy <= 386)
        & ((head_rgb[:, :, 1] < 224) | ((head_rgb[:, :, 0].astype(np.float32) - head_rgb[:, :, 1].astype(np.float32)) > 22.0))
    )
    glabella_inp_u8 = cv2.dilate(glabella_bang_tip.astype(np.uint8) * 255, kernel3, iterations=1)
    if np.any(glabella_inp_u8):
        head_rgb = cv2.inpaint(head_rgb, glabella_inp_u8, 6, cv2.INPAINT_TELEA)

    # Eye socket sclera & clipping masks (1:1 aligned to 02_head_4k.png full vertical opening y=385..431 tucked right under y=380..389 upper eyelash -> ZERO startled upper-sclera gap!)
    occl_gray = cv2.cvtColor(occl_browless_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    occl_sat = occl_browless_rgb.max(axis=2).astype(np.float32) - occl_browless_rgb.min(axis=2).astype(np.float32)

    def extract_eye_socket(cx, cy, rx, ry):
        ell = (((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2) <= 1.0
        raw = ell & (occl_gray > 198.0) & (occl_sat < 44.0)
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
        return cv2.GaussianBlur(best.astype(np.float32) / 255.0, (5, 5), 0.9)

    # Strict anatomical v1.5-C high-arched rounded eye-opening polygons (outer boundary tucked strictly INSIDE the x=774..781 / 946..953 outer eyelash frame wall!)
    almond_left = poly_mask(
        (FULL_H, FULL_W),
        [
            (781, 405),
            (783, 395),
            (792, 387),
            (808, 386),
            (821, 389),
            (828, 396),
            (830, 408),
            (827, 424),
            (808, 431),
            (788, 427),
            (782, 416),
        ],
        feather=1.1,
    )
    almond_right = poly_mask(
        (FULL_H, FULL_W),
        [
            (897, 408),
            (899, 396),
            (906, 389),
            (919, 386),
            (935, 387),
            (944, 395),
            (946, 405),
            (945, 416),
            (939, 427),
            (919, 431),
            (900, 424),
        ],
        feather=1.1,
    )
    socket_left = np.minimum(extract_eye_socket(806.5, 408.5, 36.0, 28.0), almond_left)
    socket_right = np.minimum(extract_eye_socket(920.5, 408.5, 36.0, 28.0), almond_right)
    # Guarantee full smooth almond coverage across the entire eye opening up to the upper-lash tuck line
    socket_left = np.maximum(socket_left, almond_left * 0.98)
    socket_right = np.maximum(socket_right, almond_right * 0.98)
    eye_socket_union = np.clip(socket_left + socket_right, 0.0, 1.0)

    # Purify BOTH sclera interior AND upper-eyelid crease (erasing static baked upper eyelashes from head_base z=30 because upper_lash_left/right are dynamic layers at z=40,41!)
    occl_eye_erase = (
        (yy >= 370)
        & (yy <= 432)
        & (((xx >= 754) & (xx <= 838)) | ((xx >= 888) & (xx <= 972)))
        & ((occl_browless_rgb[:, :, 1] < 216) | ((occl_browless_rgb[:, :, 0].astype(np.float32) - occl_browless_rgb[:, :, 2].astype(np.float32)) < 11.0))
    )
    occl_eye_inp = cv2.dilate(occl_eye_erase.astype(np.uint8) * 255, kernel5, iterations=1)
    lashless_lid_skin_rgb = cv2.inpaint(occl_browless_rgb, occl_eye_inp, 9, cv2.INPAINT_TELEA)
    lid_smooth = cv2.GaussianBlur(lashless_lid_skin_rgb, (9, 9), 2.2)
    smooth_zone = cv2.GaussianBlur(occl_eye_inp.astype(np.float32) / 255.0, (7, 7), 1.5)[:, :, None]
    lashless_lid_skin_rgb = np.clip(
        lashless_lid_skin_rgb.astype(np.float32) * (1.0 - smooth_zone) + lid_smooth.astype(np.float32) * smooth_zone,
        0,
        255,
    ).astype(np.uint8)
    # Match lashless_lid_skin_rgb tone directly to base_rgb's bright porcelain upper-face skin so eyelid erase leaves ZERO pinkish cast!
    lid_ref_m = (((xx >= 838) & (xx <= 888) & (yy >= 386) & (yy <= 416))).astype(np.float32)
    lashless_lid_skin_rgb = match_skin_tone(lashless_lid_skin_rgb, head_rgb, lid_ref_m)

    # Blend lashless_lid_skin_rgb onto head_rgb ONLY across the upper-eyelid arch + outer flick zone (x=766..834 & 893..960), strictly outside the glabella/nose bridge!
    upper_lid_clean_zone = (
        np.clip(
            poly_mask((FULL_H, FULL_W), [(766, 368), (833, 368), (833, 398), (780, 398), (766, 408)], feather=2.5)
            + poly_mask((FULL_H, FULL_W), [(894, 368), (960, 368), (960, 408), (947, 398), (894, 398)], feather=2.5),
            0.0,
            1.0,
        )
        * not_base_side_hair
    )
    head_rgb = np.clip(
        head_rgb.astype(np.float32) * (1.0 - upper_lid_clean_zone[:, :, None])
        + lashless_lid_skin_rgb.astype(np.float32) * upper_lid_clean_zone[:, :, None],
        0,
        255,
    ).astype(np.uint8)

    top_ao = np.clip((396.0 - yy) / 11.0, 0.0, 1.0)[:, :, None]
    pure_sclera_rgb = np.clip(
        np.array([250.0, 245.0, 246.0])[None, None, :] * (1.0 - top_ao)
        + np.array([216.0, 194.0, 206.0])[None, None, :] * top_ao,
        0,
        255,
    ).astype(np.uint8)
    sclera_replace = cv2.GaussianBlur(
        cv2.dilate((eye_socket_union > 0.25).astype(np.uint8) * 255, kernel3, iterations=1).astype(np.float32) / 255.0,
        (5, 5),
        1.1,
    )
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - sclera_replace[:, :, None])
        + pure_sclera_rgb.astype(np.float32) * sclera_replace[:, :, None]
    ).astype(np.uint8)

    # Erase default closed mouth line from head_rgb & extract clean mouth_closed
    mouth_closed_box = poly_mask((FULL_H, FULL_W), [(832, 465), (894, 465), (894, 486), (832, 486)], feather=1.6)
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
        save_trimmed_layer("eye_clip_mask", eye_mask_rgba, z_index=31, group="mask", pivot=(863, 410))
    )

    # =========================================================================
    # STAGE 1A.2 GUARDRAIL 5: STRICT TRUE IRIS DISCS + SYMMETRIC LUMINOUS
    # CALIBRATION + OPTICALLY HOMOLOGOUS DUAL SPECULAR CATCHLIGHTS!
    # =========================================================================
    def build_clean_iris_texture(cx: float, cy: float, rx: float, ry: float):
        r_norm = np.sqrt(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2)
        in_disc = r_norm <= 1.06
        sat = base_rgb.max(axis=2).astype(np.float32) - base_rgb.min(axis=2).astype(np.float32)
        # Detect baked upper-left white/pink catchlight, upper-right pin-dot, AND dark upper-eyelash ink touching top rim (preserving 100% of warm golden-amber lower iris y >= cy+5!)
        hl_spot = ((((xx - (cx - 11.0)) / 9.5) ** 2 + ((yy - (cy - 11.0)) / 8.5) ** 2) <= 1.0) | (
            (((xx - (cx + 7.5)) / 8.5) ** 2 + ((yy - (cy - 9.5)) / 7.5) ** 2) <= 1.0
        )
        upper_lash_overlap = (yy < cy - 14.5) & (base_rgb[:, :, 1] < 36)
        baked_hl = in_disc & (
            ((yy < cy + 5.0) & (base_rgb.min(axis=2) > 190) & (sat < 48.0))
            | (hl_spot & (base_rgb[:, :, 0] > 212) & (base_rgb[:, :, 1] > 140) & (base_rgb[:, :, 2] > 146))
            | upper_lash_overlap
        )
        hl_inp = cv2.dilate(baked_hl.astype(np.uint8) * 255, kernel3, iterations=1)
        iris_no_hl = cv2.inpaint(base_rgb, hl_inp, 5, cv2.INPAINT_TELEA)
        return iris_no_hl, r_norm

    iris_l_tex, r_norm_l = build_clean_iris_texture(IRIS_LEFT_CX, IRIS_LEFT_CY, IRIS_RX, IRIS_RY)
    iris_r_tex, r_norm_r = build_clean_iris_texture(IRIS_RIGHT_CX, IRIS_RIGHT_CY, IRIS_RX, IRIS_RY)

    # Calibrate Right Iris brightness & ruby-amber richness to match Left Iris (full 45x45 window for rx=19.6, ry=21.6!)
    l_roi = iris_l_tex[int(IRIS_LEFT_CY - 22) : int(IRIS_LEFT_CY + 23), int(IRIS_LEFT_CX - 22) : int(IRIS_LEFT_CX + 23)]
    r_y0, r_x0 = int(IRIS_RIGHT_CY - 22), int(IRIS_RIGHT_CX - 22)
    r_roi = iris_r_tex[r_y0 : r_y0 + 45, r_x0 : r_x0 + 45]
    yy_i, xx_i = np.mgrid[-22:23, -22:23]
    cal_mask = ((xx_i / 17.5) ** 2 + (yy_i / 19.5) ** 2 <= 1.0).astype(np.float32)
    r_roi_matched = match_skin_tone(r_roi, l_roi, cal_mask)
    iris_r_tex = iris_r_tex.copy()
    blend_cal = cv2.GaussianBlur(cal_mask, (7, 7), 1.8)[:, :, None]
    iris_r_tex[r_y0 : r_y0 + 45, r_x0 : r_x0 + 45] = np.clip(
        r_roi.astype(np.float32) * (1.0 - blend_cal) + r_roi_matched.astype(np.float32) * blend_cal,
        0,
        255,
    ).astype(np.uint8)

    def finalize_iris_rgba(tex_rgb: np.ndarray, r_norm: np.ndarray, cy: float, ry: float, tag: str):
        # Strictly zero outside true colored iris disc (r_norm >= 1.03) AND exclude ONLY true neutral-white lateral sclera pixels!
        cx_cur = IRIS_LEFT_CX if "left" in tag else IRIS_RIGHT_CX
        sat = tex_rgb.max(axis=2).astype(np.float32) - tex_rgb.min(axis=2).astype(np.float32)
        is_sclera_bleed = (r_norm > 0.86) & (np.abs(xx - cx_cur) > IRIS_RX * 0.75) & (tex_rgb.min(axis=2) > 224) & (sat < 24.0)
        disc_a = np.clip((1.02 - r_norm) / 0.08, 0.0, 1.0) * (1.0 - is_sclera_bleed.astype(np.float32))
        # Extend colored iris top all the way up to y ~ 387.5 so it tucks seamlessly underneath z=40/41 upper eyelash (0.0px white sclera gap above iris!)
        lash_cut_y = cy - ry * 0.99
        disc_a *= np.clip((yy - lash_cut_y) / 2.2, 0.0, 1.0)
        disc_a = cv2.GaussianBlur(disc_a, (3, 3), 0.45)
        disc_a = np.where(r_norm >= 1.04, 0.0, disc_a)

        # Sanitize transparent RGB from deep colored iris interior (r_norm <= 0.85) so rim NEVER has cyan/black garbage!
        clean_rgb = fill_transparent_rgb_nearest(tex_rgb, (r_norm <= 0.86).astype(np.float32) * disc_a)

        outside_leak = int((disc_a[r_norm >= 1.05] > 0.005).sum())
        vis_px = clean_rgb[disc_a > 0.15]
        cyan_px = int(((vis_px[:, 2].astype(int) - vis_px[:, 0].astype(int)) > 8).sum())
        print(f"  [QA] {tag}: outside_disc_px={outside_leak} (must be 0), cyan_garbage_px={cyan_px} (must be 0), meanRGB={vis_px.mean(axis=0).round(1).tolist()}")
        assert outside_leak == 0 and cyan_px == 0, f"Iris QA failed on {tag}!"
        return np.dstack([clean_rgb, np.clip(disc_a * 255.0, 0, 255).astype(np.uint8)])

    iris_l_rgba = finalize_iris_rgba(iris_l_tex, r_norm_l, IRIS_LEFT_CY, IRIS_RY, "iris_left")
    iris_r_rgba = finalize_iris_rgba(iris_r_tex, r_norm_r, IRIS_RIGHT_CY, IRIS_RY, "iris_right")

    # Optically Homologous Dual Specular Catchlights (1:1 aligned to 02_head_4k.png upper-left primary anime oval + lower-right gem dot, 0 sclera dust!)
    def build_clean_dual_highlight(cx: float, cy: float, tag: str):
        dx1 = xx - (cx - 9.8)
        dy1 = yy - (cy - 10.2)
        c_ang, s_ang = np.cos(-0.38), np.sin(-0.38)
        rx1 = dx1 * c_ang - dy1 * s_ang
        ry1 = dx1 * s_ang + dy1 * c_ang
        r1 = np.sqrt((rx1 / 5.2) ** 2 + (ry1 / 4.0) ** 2)
        hl_main = np.clip((1.06 - r1) / 0.24, 0.0, 1.0)

        r2 = np.sqrt(((xx - (cx + 7.2)) / 2.5) ** 2 + ((yy - (cy + 8.6)) / 2.2) ** 2)
        hl_sub = np.clip((1.08 - r2) / 0.32, 0.0, 1.0) * 0.84

        r3 = np.sqrt(((xx - (cx + 6.4)) / 1.6) ** 2 + ((yy - (cy - 8.8)) / 1.6) ** 2)
        hl_pin = np.clip((1.10 - r3) / 0.38, 0.0, 1.0) * 0.70

        hl_a = cv2.GaussianBlur(np.maximum(hl_main, np.maximum(hl_sub, hl_pin)), (3, 3), 0.42)
        vis_ys, vis_xs = np.where(hl_a > 0.15)
        span_w = int(vis_xs.max() - vis_xs.min() + 1)
        print(f"  [QA] {tag}: opaque_px={int((hl_a > 0.7).sum())}, span_w={span_w}px (must be <= 32px, was 46px sclera dust)")
        assert span_w <= 32 and int((hl_a > 0.7).sum()) >= 38, f"Highlight QA failed on {tag}!"
        hl_rgb = np.full((FULL_H, FULL_W, 3), 255, dtype=np.uint8)
        return np.dstack([hl_rgb, np.clip(hl_a * 255.0, 0, 255).astype(np.uint8)]), (cx - 9.8, cy - 10.2)

    hl_l_rgba, hl_piv_l = build_clean_dual_highlight(IRIS_LEFT_CX, IRIS_LEFT_CY, "highlight_left")
    hl_r_rgba, hl_piv_r = build_clean_dual_highlight(IRIS_RIGHT_CX, IRIS_RIGHT_CY, "highlight_right")

    manifest_layers.append(save_trimmed_layer("iris_left", iris_l_rgba, z_index=34, group="iris_l", pivot=(IRIS_LEFT_CX, IRIS_LEFT_CY)))
    manifest_layers.append(save_trimmed_layer("iris_right", iris_r_rgba, z_index=35, group="iris_r", pivot=(IRIS_RIGHT_CX, IRIS_RIGHT_CY)))
    manifest_layers.append(save_trimmed_layer("highlight_left", hl_l_rgba, z_index=36, group="hl_l", pivot=hl_piv_l))
    manifest_layers.append(save_trimmed_layer("highlight_right", hl_r_rgba, z_index=37, group="hl_r", pivot=hl_piv_r))

    # Clean 4-Point Sparkling Star Eye Catchlights (fx_star_left / fx_star_right, z=38, 39) centered on true irises!
    def build_star_highlight(cx: float, cy: float):
        dx = xx - cx
        dy = yy - (cy + 1.0)
        # Crisp golden-white 4-point star + tiny companion sparkle inside iris disc
        ax_d = np.abs(dx) / 11.5
        ay_d = np.abs(dy) / 12.5
        star_shape = np.power(ax_d + 1e-4, 0.58) + np.power(ay_d + 1e-4, 0.58)
        main_star = np.clip((1.0 - star_shape) / 0.22, 0.0, 1.0)
        sub_dx = np.abs(xx - (cx + 7.2)) / 4.8
        sub_dy = np.abs(yy - (cy + 6.5)) / 5.0
        sub_star = np.clip((1.0 - (np.power(sub_dx + 1e-4, 0.62) + np.power(sub_dy + 1e-4, 0.62))) / 0.28, 0.0, 1.0) * 0.88
        st_a = cv2.GaussianBlur(np.maximum(main_star, sub_star), (3, 3), 0.42)
        core_w = np.clip((0.75 - star_shape) / 0.35, 0.0, 1.0)[:, :, None]
        st_rgb = np.clip(
            np.array([255.0, 236.0, 168.0])[None, None, :] * (1.0 - core_w)
            + np.array([255.0, 254.0, 248.0])[None, None, :] * core_w,
            0,
            255,
        ).astype(np.uint8)
        return np.dstack([st_rgb, np.clip(st_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("fx_star_left", build_star_highlight(IRIS_LEFT_CX, IRIS_LEFT_CY), z_index=38, group="fx_star", pivot=(IRIS_LEFT_CX, IRIS_LEFT_CY)))
    manifest_layers.append(save_trimmed_layer("fx_star_right", build_star_highlight(IRIS_RIGHT_CX, IRIS_RIGHT_CY), z_index=39, group="fx_star", pivot=(IRIS_RIGHT_CX, IRIS_RIGHT_CY)))

    # Crisp Hand-Crafted Anime Diagonal Blush Hatch Lines (fx_blush_lines, z=33 — zero blotchy diff noise!)
    blush_canvas = np.zeros((FULL_H * 2, FULL_W * 2), dtype=np.uint8)
    left_strokes = [
        ((772, 451), (779, 439)),
        ((782, 454), (790, 438)),
        ((793, 455), (801, 439)),
        ((804, 454), (811, 440)),
        ((814, 452), (820, 442)),
    ]
    right_strokes = [
        ((908, 452), (914, 441)),
        ((917, 454), (924, 439)),
        ((927, 455), (935, 439)),
        ((938, 454), (946, 438)),
        ((949, 451), (956, 440)),
    ]
    for (x0s, y0s), (x1s, y1s) in left_strokes + right_strokes:
        cv2.line(blush_canvas, (int(x0s * 2), int(y0s * 2)), (int(x1s * 2), int(y1s * 2)), 235, thickness=4, lineType=cv2.LINE_AA)
    blush_a = cv2.resize(blush_canvas, (FULL_W, FULL_H), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    blush_a = cv2.GaussianBlur(blush_a, (3, 3), 0.45) * head_silhouette_a * (1.0 - cv2.GaussianBlur(((wine_score > 24.0) & (g_f < 145.0)).astype(np.float32), (5, 5), 1.0)) * 0.82
    blush_pink_rgb = np.full((FULL_H, FULL_W, 3), [236, 114, 132], dtype=np.uint8)
    manifest_layers.append(
        save_trimmed_layer(
            "fx_blush_lines",
            np.dstack([blush_pink_rgb, np.clip(blush_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=33,
            group="fx_blush",
            pivot=(863, 447),
        )
    )

    # Upper Eyelashes (z=40, 41) — extracted directly from base_rgb (02_head_4k.png) including double-eyelid crease (y=373..379), plush center arch (down to y=391 for 3.5px seamless iris overlap), AND outer-corner lash frame wall (down to y=414 at x=773..782 / 945..954)!
    lash_l_zone = poly_mask(
        (FULL_H, FULL_W),
        [
            (769, 398),
            (773, 386),
            (785, 378),
            (808, 377),
            (824, 380),
            (833, 393),
            (831, 406),
            (825, 396),
            (818, 391),
            (808, 391),
            (795, 391),
            (784, 396),
            (782, 415),
            (773, 414),
        ],
        feather=1.1,
    )
    lash_r_zone = poly_mask(
        (FULL_H, FULL_W),
        [
            (894, 393),
            (903, 380),
            (919, 377),
            (942, 378),
            (954, 386),
            (958, 398),
            (954, 414),
            (945, 415),
            (943, 396),
            (932, 391),
            (919, 391),
            (909, 391),
            (902, 396),
            (896, 406),
        ],
        feather=1.1,
    )
    is_bangs_or_side_wine = (
        ((wine_score > 25.0) & (g_f >= 36.0) & (yy < 386))
        | ((wine_score > 21.0) & (g_f >= 28.0) & (((xx <= 775) & (yy >= 400)) | ((xx >= 952) & (yy >= 400))))
    ).astype(np.float32)
    not_bangs_or_side_wine = 1.0 - cv2.GaussianBlur(is_bangs_or_side_wine, (3, 3), 0.6)

    def extract_upper_lash(zone):
        dark_score = np.clip((206.0 - base_rgb[:, :, 1].astype(np.float32)) / 66.0, 0.0, 1.0)
        la = cv2.GaussianBlur(dark_score, (3, 3), 0.38) * zone * not_base_side_hair * not_bangs_or_side_wine
        clean_lash_rgb = fill_transparent_rgb_nearest(base_rgb, la)
        return np.dstack([clean_lash_rgb, np.clip(la * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("upper_lash_left", extract_upper_lash(lash_l_zone), z_index=40, group="lash_l", pivot=(802, 389)))
    manifest_layers.append(save_trimmed_layer("upper_lash_right", extract_upper_lash(lash_r_zone), z_index=41, group="lash_r", pivot=(925, 389)))

    # Tiny Glistening Corner Teardrops (fx_teardrops, z=42 — strictly inside face/eye corners, zero side hair!)
    tear_zone = (
        np.clip(
            poly_mask((FULL_H, FULL_W), [(773, 418), (806, 418), (806, 444), (773, 444)], feather=1.5)
            + poly_mask((FULL_H, FULL_W), [(920, 418), (952, 418), (952, 444), (920, 444)], feather=1.5),
            0.0,
            1.0,
        )
        * not_base_side_hair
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
            pivot=(863, 430),
        )
    )

    # Exclude side/temple hair on BOTH base_rgb AND occl_browless_rgb so zero dark inner-hair shadow ever enters any eyelid patch!
    occl_w_sc = (occl_browless_rgb[:, :, 0].astype(np.float32) - occl_browless_rgb[:, :, 1].astype(np.float32)) - 0.65 * np.maximum(
        0.0, occl_browless_rgb[:, :, 1].astype(np.float32) - occl_browless_rgb[:, :, 2].astype(np.float32)
    )
    temple_hair = (
        (((wine_score > 20.0) & (g_f < 165.0)) | ((occl_w_sc > 18.0) & (occl_browless_rgb[:, :, 1] < 175)))
        & ((xx < 774) | (xx > 952))
    ).astype(np.float32)
    not_temple_hair = 1.0 - cv2.GaussianBlur(cv2.dilate((temple_hair > 0.2).astype(np.uint8) * 255, kernel5, iterations=1).astype(np.float32) / 255.0, (5, 5), 1.2)

    def clean_bangs_on_lid_patch(patch_src, lash_y_floor: int):
        # Above lash_y_floor, replace bangs & watercolor bangs fringe with 100% LASH-FREE porcelain eyelid skin (ZERO double-eyelash ghosting)!
        w_sc = (patch_src[:, :, 0].astype(np.float32) - patch_src[:, :, 1].astype(np.float32)) - 0.65 * np.maximum(
            0.0, patch_src[:, :, 1].astype(np.float32) - patch_src[:, :, 2].astype(np.float32)
        )
        is_closed_lash_ink = (yy >= lash_y_floor) & (patch_src[:, :, 1] < 132)
        replace_upper = (
            ((yy < lash_y_floor) | ((yy < lash_y_floor + 8) & (w_sc > 18.0) & (~is_closed_lash_ink)))
            & (xx >= 766)
            & (xx <= 960)
        )
        rep_w = cv2.GaussianBlur(replace_upper.astype(np.float32), (5, 5), 1.1)[:, :, None]
        return np.clip(
            patch_src.astype(np.float32) * (1.0 - rep_w) + lashless_lid_skin_rgb.astype(np.float32) * rep_w,
            0,
            255,
        ).astype(np.uint8)

    blink_clean = clean_bangs_on_lid_patch(blink_rgb, lash_y_floor=405)
    happy_clean = clean_bangs_on_lid_patch(happy_rgb, lash_y_floor=393)
    cat_clean = clean_bangs_on_lid_patch(cat_rgb, lash_y_floor=391)

    def build_half_moon_lid(is_left: bool):
        cx = 803.0 if is_left else 923.0
        x_min, x_max = (769, 836) if is_left else (890, 957)
        lid_box = poly_mask(
            (FULL_H, FULL_W),
            [(x_min, 372), (cx, 369), (x_max, 372), (x_max, 401), (x_min, 401)],
            feather=1.2,
        )
        # Upper porcelain lid covers y=371..395; at y=393..401 keep ONLY dark plum horizontal lash ink (R<156 & G<85), strictly excluding bright ruby iris!
        is_porcelain_upper = (yy >= 371) & (yy <= 395)
        is_horiz_lash = (yy >= 393) & (yy <= 401) & (cat_clean[:, :, 0] < 156) & (cat_clean[:, :, 1] < 85)
        hm_raw = (lid_box > 0.18) & (is_porcelain_upper | is_horiz_lash)
        hm_u8 = cv2.morphologyEx(hm_raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel3)
        hm_a = (hm_u8.astype(np.float32) / 255.0) * head_silhouette_a * not_temple_hair
        hm_a = np.where(yy >= 402, 0.0, hm_a)
        top_feather = np.clip((yy - 370.0) / 5.0, 0.0, 1.0)
        hm_a = cv2.GaussianBlur(hm_a * top_feather, (3, 3), 0.45)
        blended_lid_rgb = np.where(is_horiz_lash[:, :, None], cat_clean, lashless_lid_skin_rgb)
        hm_rgb = fill_transparent_rgb_nearest(blended_lid_rgb, hm_a)
        return np.dstack([hm_rgb, np.clip(hm_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("half_lid_left", build_half_moon_lid(True), z_index=43, group="lid_half_l", pivot=(803, 389)))
    manifest_layers.append(save_trimmed_layer("half_lid_right", build_half_moon_lid(False), z_index=44, group="lid_half_r", pivot=(923, 389)))

    # Tight anatomical eyelid masks strictly inside face skin (0.00% overlap with side temple hair or lower cheek jawline!)
    left_lid_poly = [(770, 376), (804, 369), (836, 375), (838, 432), (824, 440), (780, 438), (769, 422)]
    right_lid_poly = [(890, 375), (922, 369), (956, 376), (957, 422), (945, 438), (902, 440), (888, 432)]
    lid_mask_l = poly_mask((FULL_H, FULL_W), left_lid_poly, feather=3.5) * head_silhouette_a * not_temple_hair
    lid_mask_r = poly_mask((FULL_H, FULL_W), right_lid_poly, feather=3.5) * head_silhouette_a * not_temple_hair

    manifest_layers.append(save_trimmed_layer("blink_left", np.dstack([blink_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=45, group="lid_blink_l", pivot=(795, 411)))
    manifest_layers.append(save_trimmed_layer("blink_right", np.dstack([blink_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=46, group="lid_blink_r", pivot=(931, 411)))
    manifest_layers.append(save_trimmed_layer("happy_eye_left", np.dstack([happy_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=47, group="lid_happy_l", pivot=(795, 408)))
    manifest_layers.append(save_trimmed_layer("happy_eye_right", np.dstack([happy_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=48, group="lid_happy_r", pivot=(931, 408)))

    # =========================================================================
    # 6 MOUTH LAYERS (z=50..55) — STRICTLY ABOVE CHIN (y<=497) & SINGLE COMPONENT!
    # =========================================================================
    manifest_layers.append(
        save_trimmed_layer("mouth_closed", np.dstack([mc_rgb, np.clip(mc_a * 255.0, 0, 255).astype(np.uint8)]), z_index=50, group="mouth_closed", pivot=(863, 476))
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
            extract_line_emotion_mouth(cat_rgb, [(832, 464), (896, 464), (896, 486), (832, 486)]),
            z_index=51,
            group="mouth_cat",
            pivot=(863, 475),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "mouth_pout",
            extract_line_emotion_mouth(pout_rgb, [(840, 468), (888, 468), (888, 488), (840, 488)]),
            z_index=52,
            group="mouth_pout",
            pivot=(863, 477),
        )
    )

    strict_mouth_zone = poly_mask((FULL_H, FULL_W), [(828, 456), (898, 456), (898, 495), (828, 495)], feather=1.5)

    def extract_filled_mouth_strict(src_patch_rgb, name_tag: str):
        m_core = (strict_mouth_zone > 0.35) & (yy <= 495) & (
            ((src_patch_rgb[:, :, 0].astype(np.float32) - src_patch_rgb[:, :, 1].astype(np.float32)) > 28.0)
            | (src_patch_rgb[:, :, 1] < 208)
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

        nl_check, _, _, _ = cv2.connectedComponentsWithStats((final_a > 0.08).astype(np.uint8), 8)
        chin_leak = int((final_a[498:, :] > 0.01).sum())
        print(f"  [QA] {name_tag}: connected_components={nl_check - 1} (must be 1), y>=498 pixels={chin_leak} (must be 0)")
        assert nl_check - 1 == 1 and chin_leak == 0, f"Mouth QA failed on {name_tag}!"

        clean_rgb = fill_transparent_rgb_nearest(src_patch_rgb, final_a)
        return np.dstack([clean_rgb, np.clip(final_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("mouth_o", extract_filled_mouth_strict(star_rgb, "mouth_o"), z_index=53, group="mouth_o", pivot=(863, 479)))
    manifest_layers.append(save_trimmed_layer("mouth_mid", extract_filled_mouth_strict(blink_clean, "mouth_mid"), z_index=54, group="mouth_mid", pivot=(863, 474)))
    manifest_layers.append(save_trimmed_layer("mouth_open", extract_filled_mouth_strict(happy_clean, "mouth_open"), z_index=55, group="mouth_open", pivot=(863, 473)))

    brow_ink_rgb = np.full((FULL_H, FULL_W, 3), [92, 30, 36], dtype=np.uint8)
    brow_l_clean_a = np.clip(brow_l_a * 0.94, 0.0, 1.0)
    brow_r_clean_a = np.clip(brow_r_a * 0.94, 0.0, 1.0)
    manifest_layers.append(
        save_trimmed_layer(
            "brow_left",
            np.dstack([brow_ink_rgb, np.clip(brow_l_clean_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=61,
            group="brow_l",
            pivot=(805, 346),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "brow_right",
            np.dstack([brow_ink_rgb, np.clip(brow_r_clean_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=62,
            group="brow_r",
            pivot=(922, 346),
        )
    )

    # Detect thin horizontal 3px eyebrow arches inside open porcelain forehead gaps (skin G>130 both 4px above & 4px below, preserving 100% of vertical bangs strands!)
    brow_erase_band = (
        (((xx >= 770) & (xx <= 840)) | ((xx >= 886) & (xx <= 956)))
        & (yy >= 336)
        & (yy <= 360)
    )
    g_up4 = np.roll(g_f, 4, axis=0)
    g_dn4 = np.roll(g_f, -4, axis=0)
    horiz_brow_in_gap = brow_erase_band & (g_f < 145.0) & (g_up4 > 128.0) & (g_dn4 > 128.0)
    bang_brow_ghost = cv2.dilate(horiz_brow_in_gap.astype(np.uint8) * 255, kernel3, iterations=1)
    bangs_clean_base_rgb = cv2.inpaint(base_rgb, bang_brow_ghost, 5, cv2.INPAINT_TELEA)

    bangs_crown_poly = [
        (756, 232),
        (792, 196),
        (864, 190),
        (936, 196),
        (970, 234),
        (968, 398),
        (944, 386),
        (894, 395),
        (834, 395),
        (782, 386),
        (758, 398),
        (754, 308),
    ]
    bangs_outer_zone = poly_mask((FULL_H, FULL_W), bangs_crown_poly, feather=2.0)
    # Curve the eyelash exclusion tightly along the anatomical upper-eyelash arch + double-eyelid crease so zero dark crease speck enters front_bangs!
    eyelash_arch_excl = poly_mask(
        (FULL_H, FULL_W),
        [(756, 406), (774, 381), (796, 371), (818, 374), (834, 392), (834, 422), (756, 422)],
        feather=2.0,
    ) + poly_mask(
        (FULL_H, FULL_W),
        [(892, 392), (908, 374), (930, 371), (952, 381), (970, 406), (970, 422), (892, 422)],
        feather=2.0,
    )
    not_upper_lash_full = 1.0 - np.clip(eyelash_arch_excl, 0.0, 1.0)

    # Compute bangs mask from bangs_clean_base_rgb (after horizontal brow-in-gap erasure!) so front_bangs NEVER captures horizontal eyebrow arches!
    rc_f = bangs_clean_base_rgb[:, :, 0].astype(np.float32)
    gc_f = bangs_clean_base_rgb[:, :, 1].astype(np.float32)
    bc_f = bangs_clean_base_rgb[:, :, 2].astype(np.float32)
    wine_clean = (rc_f - gc_f) - 0.65 * np.maximum(0.0, gc_f - bc_f)
    raw_bang_hair = ((((rc_f - gc_f) > 28.0) & (wine_clean > 22.0) & (gc_f < 164.0)) | ((yy < 285) & (wine_clean > 18.0))) & (~(bang_brow_ghost > 0))
    wine_in_bangs = raw_bang_hair & (bangs_outer_zone > 0.05) & (not_upper_lash_full > 0.35)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(wine_in_bangs.astype(np.uint8), 8)
    bangs_wine_main = np.zeros((FULL_H, FULL_W), dtype=np.uint8)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 35:
            bangs_wine_main[lbls == i] = 255
    upper_closed = cv2.morphologyEx(bangs_wine_main, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    bangs_wine_main = np.where(yy < 286, upper_closed, bangs_wine_main)

    within_2px_of_wine = cv2.dilate(bangs_wine_main, kernel5, iterations=1) > 0

    bangs_unp_rgb, bangs_forehead_a = unpremultiply_against_bg(bangs_clean_base_rgb, occl_browless_rgb, min_diff=16.0, full_diff=52.0)
    # Wine bangs are strictly darker in green channel AND warmer in wine_clean than porcelain forehead skin; reject any eyebrow-gap diff speck!
    bangs_forehead_a = np.where(
        (bangs_clean_base_rgb[:, :, 1].astype(np.float32) > occl_browless_rgb[:, :, 1].astype(np.float32) - 8.0)
        | (bang_brow_ghost > 0),
        0.0,
        bangs_forehead_a,
    )
    not_brow_stroke = 1.0 - np.clip((brow_l_a + brow_r_a) * 1.15, 0.0, 0.85)
    bangs_core_f = cv2.GaussianBlur((bangs_wine_main > 0).astype(np.float32), (3, 3), 0.55) * not_upper_lash_full
    bangs_tip_a = np.maximum(bangs_core_f, bangs_forehead_a * within_2px_of_wine.astype(np.float32) * not_brow_stroke * not_upper_lash_full)

    crown_solid_zone = poly_mask(
        (FULL_H, FULL_W),
        [(750, 224), (795, 200), (864, 194), (932, 200), (970, 228), (970, 266), (750, 266)],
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
            pivot=(864, 218),
        )
    )

    M_bang_sh = np.float32([[1, 0, 0], [0, 1, 8]])
    b_sh = cv2.warpAffine(bangs_final_a, M_bang_sh, (FULL_W, FULL_H))
    above_nose_bridge = np.clip((386.0 - yy) / 8.0, 0.0, 1.0)
    b_sh_a = cv2.GaussianBlur(b_sh, (13, 13), 3.6) * forehead_blend * above_nose_bridge * (1.0 - bangs_final_a * 0.75) * 0.15
    manifest_layers.append(
        save_trimmed_layer(
            "bangs_shadow",
            np.dstack([np.full((FULL_H, FULL_W, 3), [175, 108, 118], dtype=np.uint8), np.clip(b_sh_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=58,
            group="bangs_shadow",
            pivot=(864, 226),
        )
    )

    sweat_zone = poly_mask((FULL_H, FULL_W), [(966, 332), (996, 332), (996, 402), (966, 402)], feather=1.5)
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
            pivot=(977, 340),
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
        "id": "sophie_a17_noco_full",
        "era": "a17_novice",
        "version": "1A.5-official-live2d-v1.5",
        "name": "苏菲·诺伊恩缪勒（初代 A17 经典蓝外套 · 官方动画/Live2D 幼态精修版 v1.5）",
        "mode": "full_body",
        "canvasWidth": FULL_W,
        "canvasHeight": FULL_H,
        "depthMap": "assets/skins/sophie_a17_noco_full/depth_map.png",
        "anchors": {
            "feetY": 2248.0,
            "kneesY": 1625.0,
            "pelvisY": 1060.0,
            "waistX": 864.0,
            "waistY": 925.0,
            "neckJointX": 863.0,
            "neckJointY": 556.0,
            "faceCenterX": 863.0,
            "faceCenterY": 418.0,
            "chinX": 863.0,
            "chinY": 499.0,
            "bangsCrownY": 234.0,
            "shoulderLeft": [702.0, 608.0],
            "shoulderRight": [1026.0, 608.0],
            "irisLeft": [IRIS_LEFT_CX, IRIS_LEFT_CY],
            "irisRight": [IRIS_RIGHT_CX, IRIS_RIGHT_CY],
            "cheekLeft": [788.0, 444.0],
            "cheekRight": [938.0, 444.0],
            "staffOrb": [1306.0, 314.0],
            "staffWrist": [1335.0, 752.0],
            "flaskWrist": [1265.0, 725.0],
            "flaskBulb": [1332.0, 698.0],
            "flaskMouth": [1296.0, 556.0],
            "greetWrist": [1192.0, 706.0],
            "browLeft": [805.0, 346.0],
            "browRight": [922.0, 346.0],
        },
        "eyeSockets": {
            "left": {"cx": IRIS_LEFT_CX, "cy": IRIS_LEFT_CY, "rx": IRIS_RX, "ry": IRIS_RY},
            "right": {"cx": IRIS_RIGHT_CX, "cy": IRIS_RIGHT_CY, "rx": IRIS_RX, "ry": IRIS_RY},
        },
        "mouth": {"cx": 863.0, "cy": 473.0, "upperLipY": 465.0},
        "layers": sorted(manifest_layers, key=lambda x: x["zIndex"]),
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"Exported {len(manifest_layers)} Stage 1A.2 final benchmark layers to {SKIN_DIR}")

    # =========================================================================
    # OFFLINE QA COMPOSITE SHEETS (EXTREME GAZE + COAT/ARM SEAM + GREET & AKIMBO)
    # =========================================================================
    print("5. Rendering Stage 1A.2 offline QA sheets...")
    loaded = {
        m["id"]: (m, Image.open(os.path.join(WORKSPACE, "web_25d", m["file"])).convert("RGBA"))
        for m in manifest["layers"]
    }

    def render_qa_pose(
        title,
        action_mode="idle",
        bg_rgba=(24, 26, 36, 255),
        hip_dx=0.0,
        head_dx=0.0,
        head_dy=0.0,
        gaze_dx=0.0,
        gaze_dy=0.0,
        iris_scale=1.0,
        coat_dx=0.0,
        skirt_dx=0.0,
        arm_wave_dx=0.0,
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

        def paste(lid, dx=0.0, dy=0.0, opacity=1.0, clip_eyes=False, scale=1.0, rot_deg=0.0):
            if opacity <= 0.01 or lid not in loaded:
                return
            meta, lim = loaded[lid]
            im_use = lim
            px_off = int(round(meta["x"] + dx))
            py_off = int(round(meta["y"] + dy))
            temp = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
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
            temp.paste(im_use, (px_off, py_off))
            if abs(rot_deg) > 0.1:
                temp = temp.rotate(rot_deg, resample=Image.Resampling.BICUBIC, center=(meta["pivotX"] + dx, meta["pivotY"] + dy))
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
            paste("arm_idle_left", hip_dx, 0, rot_deg=-arm_wave_dx)
            paste("arm_idle_right", hip_dx, 0, rot_deg=arm_wave_dx)
        elif action_mode == "behind":
            paste("arm_behind_left", hip_dx, 0)
            paste("arm_behind_right", hip_dx, 0)
        elif action_mode == "akimbo":
            paste("arm_akimbo_upper_left", hip_dx, 0)
            paste("arm_akimbo_upper_right", hip_dx, 0)
        elif action_mode == "greet":
            paste("arm_greet_left", hip_dx, 0)
            paste("arm_greet_sleeve_right", hip_dx, 0)
        elif action_mode == "staff":
            paste("arm_staff_left", hip_dx, 0, rot_deg=-arm_wave_dx)
            paste("arm_staff_sleeve_right", hip_dx, 0)
        elif action_mode == "flask":
            paste("arm_flask_left", hip_dx, 0)
            paste("arm_flask_sleeve_right", hip_dx, 0)

        paste("coat_front_left", hip_dx - coat_dx, 0)
        paste("coat_front_right", hip_dx + coat_dx, 0)

        if action_mode == "akimbo":
            paste("arm_akimbo_forearm_left", hip_dx, 0)
            paste("arm_akimbo_forearm_right", hip_dx, 0)
        elif action_mode == "greet":
            paste("arm_greet_hand_right", hip_dx, 0, rot_deg=arm_wave_dx)
            paste("arm_greet_cuff_lip", hip_dx, 0)
        elif action_mode == "staff":
            paste("prop_alchemy_staff", hip_dx, 0)
        elif action_mode == "flask":
            paste("prop_alchemy_flask", hip_dx, 0)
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
                paste("fx_star_left", head_dx + gaze_dx * 0.78, head_dy + gaze_dy * 0.78, opacity=open_vis, clip_eyes=True)
                paste("fx_star_right", head_dx + gaze_dx * 0.78, head_dy + gaze_dy * 0.78, opacity=open_vis, clip_eyes=True)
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

    # Sheet 1: Extreme Gaze (+10px / -10px) + Symmetric Catchlights + Coat/Sleeve Underarm Outward Swing (+9 deg)!
    c_eye_r, _ = render_qa_pose("Extreme Right Gaze (+10px, 1.16x Starry)", gaze_dx=10.0, iris_scale=1.16, star_eyes=True, blush_lines=True, mouth_id="mouth_o")
    c_eye_l, _ = render_qa_pose("Extreme Left Gaze (-10px, Symmetric Highlights)", gaze_dx=-10.0, iris_scale=1.02)
    c_eye_mid, _ = render_qa_pose("Center Gaze (L/R Highlight & Clarity Symmetry)", gaze_dx=0.0, iris_scale=1.00)
    eye_zoom = Image.new("RGB", (1200, 420), (20, 22, 30))
    for idx, (canv, lbl) in enumerate([(c_eye_mid, "Center Symmetry"), (c_eye_r, "Extreme Right (+10px)"), (c_eye_l, "Extreme Left (-10px)")]):
        crop_e = canv.convert("RGB").crop((748, 355, 980, 495)).resize((384, 380), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(crop_e)
        dr.rectangle([(4, 4), (378, 28)], fill=(0, 0, 0))
        dr.text((10, 9), lbl, fill=(150, 255, 205))
        eye_zoom.paste(crop_e, (10 + idx * 395, 20))
    eye_zoom.save(os.path.join(SRC_DIR, "qa_head_neck_zoom.jpg"), quality=95)

    # Sheet 2: Coat Waist & Sleeve Outward Swing (+8 deg) + Greet Wave (+12 deg) + Akimbo Hands-on-Hips Zoom!
    c_swing, _ = render_qa_pose("Idle Arm Outward Swing (+8 deg, 0 Waist Step/Gap)", action_mode="idle", arm_wave_dx=8.0, coat_dx=-10.0)
    c_greet, _ = render_qa_pose("Greet Raised Hand Wave (+11 deg Wrist Wave)", action_mode="greet", arm_wave_dx=11.0)
    c_akimbo, _ = render_qa_pose("Akimbo Hands-on-Hips (Clean Elbow Triangles)", action_mode="akimbo")
    c_staff, _ = render_qa_pose("Staff Left Arm Outward (+7 deg, Smooth Coat)", action_mode="staff", arm_wave_dx=7.0)

    panel_w, panel_h = 460, 614
    sheet = Image.new("RGB", (panel_w * 2, panel_h * 2), (18, 20, 28))
    for idx, (canv, title) in enumerate([
        (c_greet, "1. Raised Hand Wave (Greet +11 deg)"),
        (c_akimbo, "2. Hands-on-Hips (Akimbo)"),
        (c_swing, "3. Outward Arm Swing (0 Coat Step/Gap)"),
        (c_staff, "4. Staff Pose (Smooth Coat Waist)"),
    ]):
        thumb = canv.convert("RGB").resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(thumb)
        dr.rectangle([(8, 8), (448, 32)], fill=(0, 0, 0))
        dr.text((14, 13), title, fill=(140, 255, 200))
        sheet.paste(thumb, ((idx % 2) * panel_w, (idx // 2) * panel_h))
    sheet.save(os.path.join(SRC_DIR, "qa_full_a17_states.jpg"), quality=94)

    # Sheet 3 (Guardrail 9): Sky-Blue (#9BBAD7) Underarm & Elbow Hollow Verification + Automated Zero-Ghost Assertion!
    sky_bg = (155, 186, 215, 255)
    c_sky_akimbo, _ = render_qa_pose("Sky-Blue Akimbo Elbow Hollow", action_mode="akimbo", bg_rgba=sky_bg)
    c_sky_greet, _ = render_qa_pose("Sky-Blue Greet Wave (+11 deg)", action_mode="greet", arm_wave_dx=11.0, bg_rgba=sky_bg)
    c_sky_staff, _ = render_qa_pose("Sky-Blue Staff (+7 deg Swing)", action_mode="staff", arm_wave_dx=7.0, bg_rgba=sky_bg)
    c_sky_flask, _ = render_qa_pose("Sky-Blue Flask Pose", action_mode="flask", bg_rgba=sky_bg)

    ak_arr = np.array(c_sky_akimbo.convert("RGB")).astype(np.float32)
    sky_ref = np.array([155.0, 186.0, 215.0], dtype=np.float32)
    # Probe interior of left & right open elbow triangles (x=650..686, y=782..855 and x=1042..1078, y=782..855)
    hole_l_diff = np.linalg.norm(ak_arr[782:855, 650:686] - sky_ref[None, None, :], axis=2)
    hole_r_diff = np.linalg.norm(ak_arr[782:855, 1042:1078] - sky_ref[None, None, :], axis=2)
    ghost_px_l = int((hole_l_diff > 1.5).sum())
    ghost_px_r = int((hole_r_diff > 1.5).sum())
    print(f"  [QA] Sky-blue akimbo elbow hollow ghost pixels: L={ghost_px_l}, R={ghost_px_r} (must be 0, 0)")
    assert ghost_px_l == 0 and ghost_px_r == 0, f"Akimbo elbow hollow still has ghost pixels: L={ghost_px_l}, R={ghost_px_r}!"

    sky_sheet = Image.new("RGB", (600 * 2, 540 * 2), (155, 186, 215))
    for idx, (canv, lbl) in enumerate([
        (c_sky_akimbo, "1. Akimbo on Sky-Blue (0 Teal Pillar / 0 White Rim)"),
        (c_sky_greet, "2. Greet Wave (+11 deg) on Sky-Blue"),
        (c_sky_staff, "3. Staff (+7 deg Swing) on Sky-Blue"),
        (c_sky_flask, "4. Flask Pose on Sky-Blue"),
    ]):
        # Zoom directly onto shoulders, underarms, elbows, waist & cuffs (x=420..1308, y=520..1320)
        z_crop = canv.convert("RGB").crop((420, 520, 1308, 1320)).resize((600, 540), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(z_crop)
        dr.rectangle([(8, 8), (588, 34)], fill=(18, 24, 34))
        dr.text((14, 14), lbl, fill=(140, 255, 205))
        sky_sheet.paste(z_crop, ((idx % 2) * 600, (idx // 2) * 540))
    sky_sheet.save(os.path.join(SRC_DIR, "qa_skyblue_underarm_check.jpg"), quality=95)

    # Sheet 4 (NOCO Head v2 Upgrade QA): Dark (#181A24) + Sky-Blue (#9BBAD7) Hair-Loop & 6-Expression Zoom + Hair-Loop Zero-Ghost Assertion!
    c_sky_head, _ = render_qa_pose("Sky-Blue Head & Right Hair Loops", action_mode="idle", bg_rgba=sky_bg)
    c_dark_head, _ = render_qa_pose("Dark Head & Right Hair Loops", action_mode="idle", bg_rgba=(24, 26, 36, 255))
    c_happy_head, _ = render_qa_pose("Happy Smile Open", action_mode="flask", happy=1.0, mouth_id="mouth_open", bg_rgba=sky_bg)
    c_cat_head, _ = render_qa_pose("Playful Half-Moon Cat", action_mode="behind", half_lid=0.88, mouth_id="mouth_cat", bg_rgba=sky_bg)
    c_pout_head, _ = render_qa_pose("Pout Teardrops Sweat", action_mode="akimbo", mouth_id="mouth_pout", teardrops=True, sweat_drop=True, blush_lines=True, bg_rgba=sky_bg)
    c_tilt_head, _ = render_qa_pose("Head Tilt (+14px) Collar Check", action_mode="idle", head_dx=14.0, gaze_dx=8.0, mouth_id="mouth_mid", bg_rgba=sky_bg)

    sky_h_arr = np.array(c_sky_head.convert("RGB")).astype(np.float32)
    # Probe inscribed centers of BOTH viewer-right NOCO thin hair loops (outer loop (1043,398) & inner loop (1042,441)) on sky-blue #9BBAD7!
    loop_outer_diff = np.linalg.norm(sky_h_arr[395:402, 1040:1047] - sky_ref[None, None, :], axis=2)
    loop_inner_diff = np.linalg.norm(sky_h_arr[438:445, 1039:1046] - sky_ref[None, None, :], axis=2)
    loop_ghost_px = int((loop_outer_diff > 1.5).sum() + (loop_inner_diff > 1.5).sum())
    print(f"  [QA] Sky-blue viewer-right NOCO double hair-loop hollow ghost pixels: {loop_ghost_px} (must be 0)")
    assert loop_ghost_px == 0, f"Viewer-right hair loop hollow still has {loop_ghost_px} ghost pixels!"

    head_v2_sheet = Image.new("RGB", (520 * 3, 500 * 2), (24, 28, 38))
    for idx, (canv, lbl) in enumerate([
        (c_dark_head, "1. Dark #181A24 (0 White Fringe)"),
        (c_sky_head, "2. Sky-Blue #9BBAD7 (0 Hair-Loop Ghost)"),
        (c_happy_head, "3. Happy Arch + Open Mouth"),
        (c_cat_head, "4. Half-Moon Lid + Cat ω Mouth"),
        (c_pout_head, "5. Pout + Teardrops + Sweat"),
        (c_tilt_head, "6. Head Shift (+14px) Collar Seam Check"),
    ]):
        hc = canv.convert("RGB").crop((535, 135, 1175, 750)).resize((520, 500), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(hc)
        dr.rectangle([(8, 8), (508, 34)], fill=(18, 24, 34))
        dr.text((14, 14), lbl, fill=(140, 255, 205))
        head_v2_sheet.paste(hc, ((idx % 3) * 520, (idx // 3) * 500))
    head_v2_sheet.save(os.path.join(HEAD_V2_DIR, "qa_head_v3_dark_and_skyblue.jpg"), quality=95)

    # Sheet 5: 3-Way Before (v1) vs NOCO Key Art vs After (Candidate C v3) Bust Comparison!
    v1_path = os.path.join(OLD_V2_DIR, "v1_before_bust.png")
    noco_path = os.path.join(WORKSPACE, "2d_portraits", "Sophie_A17_SQ.png")
    if os.path.exists(v1_path) and os.path.exists(noco_path):
        c_v2_light, _ = render_qa_pose("v3 NOCO Candidate C", action_mode="idle", bg_rgba=(235, 238, 244, 255))
        v1_im = Image.open(v1_path).convert("RGB").resize((540, 594), Image.Resampling.LANCZOS)
        noco_rgba = Image.open(noco_path).convert("RGBA")
        noco_bg = Image.new("RGBA", noco_rgba.size, (235, 238, 244, 255))
        noco_bg.alpha_composite(noco_rgba)
        noco_im = noco_bg.convert("RGB").crop((40, 0, 1384, 1344)).resize((540, 594), Image.Resampling.LANCZOS)
        v2_im = c_v2_light.convert("RGB").crop((450, 110, 1278, 1020)).resize((540, 594), Image.Resampling.LANCZOS)
        cmp_sheet = Image.new("RGB", (540 * 3, 594), (24, 28, 38))
        for idx, (im_p, lbl) in enumerate([
            (v1_im, "BEFORE: Stage 1A v1 Head (Long V-Chin / Helmet Bangs)"),
            (noco_im, "REFERENCE: NOCO Original Key Art (Sophie_A17_SQ)"),
            (v2_im, "AFTER: Nano Banana 3 NOCO Candidate C Head v3"),
        ]):
            dr = ImageDraw.Draw(im_p)
            dr.rectangle([(8, 8), (532, 34)], fill=(18, 24, 34))
            dr.text((14, 14), lbl, fill=(255, 230, 140) if idx == 1 else (140, 255, 205))
            cmp_sheet.paste(im_p, (idx * 540, 0))
        cmp_sheet.save(os.path.join(HEAD_V2_DIR, "qa_v1_vs_noco_vs_v3_compare.jpg"), quality=95)
    print("Saved Stage 1A.2 + NOCO Head v3 Sky-Blue & 3-Way Comparison QA sheets!")


if __name__ == "__main__":
    main()
