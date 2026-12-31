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
    # Estimate true background color from top corners
    corners = np.concatenate([
        rgb_f[:40, :40].reshape(-1, 3),
        rgb_f[:40, -40:].reshape(-1, 3),
        rgb_f[-40:, :40].reshape(-1, 3),
        rgb_f[-40:, -40:].reshape(-1, 3),
    ], axis=0)
    bg = np.median(corners, axis=0)

    dist = np.linalg.norm(rgb_f - bg[None, None, :], axis=2)
    cool_bias = rgb_f[:, :, 2] - rgb_f[:, :, 0]  # bg has B - R ~ +11

    # Candidate background pixels for flood fill from image borders
    bg_cand = (dist < 17.5) & (cool_bias > 2.0)
    bg_u8 = bg_cand.astype(np.uint8)
    nl, lbls = cv2.connectedComponents(bg_u8, connectivity=8)

    border_labels = set()
    border_labels.update(np.unique(lbls[0, :]).tolist())
    border_labels.update(np.unique(lbls[-1, :]).tolist())
    border_labels.update(np.unique(lbls[:, 0]).tolist())
    border_labels.update(np.unique(lbls[:, -1]).tolist())
    border_labels.discard(0)

    is_bg = np.isin(lbls, list(border_labels))

    yy, xx = np.mgrid[0:h, 0:w]
    if punch_hair_holes:
        # Enclosed #E2E6EC background pockets between side-ponytail hair strands & cheek hair loops
        hair_pocket = (yy >= 290) & (yy <= 560) & (xx >= 540) & (xx <= 1060) & (dist < 11.5) & (cool_bias > 5.5)
        is_bg = is_bg | hair_pocket

    if punch_staff_holes:
        # Enclosed #E2E6EC pockets strictly inside lower golden staff handle filigree (below rainbow orb & wings y>445!)
        staff_pocket = (xx >= 1255) & (xx <= 1385) & (yy >= 448) & (yy <= 695) & (dist < 8.5) & (cool_bias > 7.5)
        is_bg = is_bg | staff_pocket

    # Smooth continuous alpha at the 1.5px boundary around is_bg
    bg_dil1 = cv2.dilate(is_bg.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1) > 0
    bg_dil2 = cv2.dilate(is_bg.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
    rim_zone = bg_dil2 & (~is_bg)

    raw_a = (~is_bg).astype(np.float32)
    rim_ramp = np.clip((dist - 6.5) / 22.0, 0.0, 1.0)
    alpha = np.where(rim_zone, np.minimum(raw_a, rim_ramp), raw_a)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.52)
    alpha = np.where(is_bg & (dist < 9.0), 0.0, alpha)

    # De-contaminate #E2E6EC background bleed along outer 2px rim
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


def main():
    print("1. Loading & ECC-aligning full-body variants...")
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

    print("2. Loading & ECC-aligning 4K 1024x1024 head patches...")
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

    # Fuse 4K head seamlessly into master_2x (covering headscarf, side ponytail, face, neck, collar, whale pendant)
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

    print("3. Running background de-fringing & hidden-RGB sanitization...")
    base_rgb, base_a = extract_clean_fg(master_fused, punch_hair_holes=True)
    peel1_rgb, peel1_a = extract_clean_fg(peel1_2x, punch_hair_holes=True)
    peel2_rgb, peel2_a = extract_clean_fg(peel2_2x, punch_hair_holes=True)
    staff_rgb, staff_a = extract_clean_fg(staff_2x, punch_hair_holes=True, punch_staff_holes=True)
    book_rgb, book_a = extract_clean_fg(book_2x, punch_hair_holes=True)

    occl_rgb = fill_transparent_rgb_nearest(occl_full_raw, base_a)
    blink_rgb = fill_transparent_rgb_nearest(blink_full_raw, base_a)
    happy_rgb = fill_transparent_rgb_nearest(happy_full_raw, base_a)

    # Check outer rim bright halo ratio on base_rgb/base_a
    fg_u8 = (base_a > 0.5).astype(np.uint8) * 255
    outer_rim = (fg_u8 > 0) & (cv2.erode(fg_u8, np.ones((3, 3), np.uint8), iterations=1) == 0)
    bright_rim = outer_rim & (base_rgb.mean(axis=2) > 220)
    print(f"  Outer rim bright>220 pixel ratio: {100.0 * bright_rim.sum() / max(1, outer_rim.sum()):.2f}%")

    yy, xx = np.mgrid[0:FULL_H, 0:FULL_W]
    kernel3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    kernel5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    kernel9 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

    r_f = base_rgb[:, :, 0].astype(np.float32)
    g_f = base_rgb[:, :, 1].astype(np.float32)
    b_f = base_rgb[:, :, 2].astype(np.float32)
    wine_score = (r_f - g_f) - 0.65 * np.maximum(0.0, g_f - b_f)

    manifest_layers = []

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

    # Extend ponytail root 24px rightward behind left cheek hair lock so big head turns never split a gap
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
    # LAYER 2: HEAD SILHOUETTE (Unified Headscarf + Hair + Bare Face + Sclera, z=30)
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
    # True cyan-teal coat collar has G > R + 8 and B > R + 18, whereas violet-plum inner hair shadow under ears has R > G + 12!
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

    hs_bin = (head_silhouette_a > 0.15).astype(np.uint8)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(hs_bin, 8)
    hs_keep = np.zeros_like(hs_bin)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 600:
            hs_keep[lbls == i] = 1
    head_silhouette_a = cv2.GaussianBlur(head_silhouette_a * hs_keep, (3, 3), 0.45) * base_a

    # =========================================================================
    # LAYER 3: LEGS & BOOTS (from Peel 2 skirtless bloomers + thighs + boots, z=12)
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
    # LAYER 4: SKIRT RED & SKIRT CAST SHADOW ON THIGHS (from Peel 1, z=14 & z=16)
    # =========================================================================
    # Corset V-bottom sits around y=915 at sides -> y=975 at center V-points; skirt runs y=905..1380
    corset_bottom_poly = [
        (730, 500),
        (1000, 500),
        (985, 922),
        (912, 976),
        (864, 945),
        (816, 976),
        (743, 922),
    ]
    corset_region = poly_mask((FULL_H, FULL_W), corset_bottom_poly, feather=1.5)

    # Skirt mask on Peel 1: from y=890..1385 excluding bare legs below skirt frill hem!
    # Notice on Peel 1 vs Peel 2: skirt pixels differ strongly from bare legs / white bloomers, or lie above leg skin y~1365
    p1_r = peel1_rgb[:, :, 0].astype(np.float32)
    p1_g = peel1_rgb[:, :, 1].astype(np.float32)
    p1_b = peel1_rgb[:, :, 2].astype(np.float32)
    is_red_pleat = (p1_r - p1_g > 38.0) & (yy >= 885) & (yy <= 1330)
    # Skirt frill hem sits directly below red pleats down to ~y=1375 where leg skin begins!
    # Leg skin on Peel 1 below y=1325 has warm pink-peach skin closely matching Peel 2 leg skin!
    p1_p2_diff = np.linalg.norm(peel1_rgb.astype(np.float32) - peel2_rgb.astype(np.float32), axis=2)
    skirt_raw = (peel1_a > 0.2) & (yy >= 895) & (yy <= 1385) & (
        is_red_pleat | (p1_p2_diff > 15.0) | ((yy <= 1295) & (peel1_a > 0.5))
    )
    # Keep tiny upward tuck (18px) under corset hem so waist bend never reveals a seam, while trimming above y=895
    skirt_u8 = cv2.morphologyEx(skirt_raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel5)
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(skirt_u8, 8)
    skirt_clean = np.zeros_like(skirt_u8)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 2500:
            skirt_clean[lbls == i] = 255
    skirt_a = cv2.GaussianBlur(skirt_clean.astype(np.float32) / 255.0, (3, 3), 0.6) * peel1_a

    manifest_layers.append(
        save_trimmed_layer(
            "skirt_red",
            np.dstack([peel1_rgb, np.clip(skirt_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=16,
            group="skirt",
            pivot=(864, 925),
        )
    )

    # KYS Step 4: Dynamic semi-transparent cast shadow of skirt hem onto upper thighs (z=14)
    M_drop = np.float32([[1, 0, 0], [0, 1, 22]])
    shifted_skirt = cv2.warpAffine(skirt_a, M_drop, (FULL_W, FULL_H))
    thigh_shadow_a = cv2.GaussianBlur(shifted_skirt, (21, 21), 6.0) * legs_a * (1.0 - skirt_a * 0.85) * 0.24
    thigh_shadow_Zone = ((yy >= 1290) & (yy <= 1435)).astype(np.float32)
    thigh_shadow_a *= cv2.GaussianBlur(thigh_shadow_Zone, (15, 15), 4.0)
    shadow_plum_rgb = np.full((FULL_H, FULL_W, 3), [88, 52, 64], dtype=np.uint8)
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
    # Extract golden whale pendant + turquoise gem + lower cord from master_fused (x:808..924, y:544..622)
    pendant_zone = poly_mask(
        (FULL_H, FULL_W),
        [(816, 540), (912, 540), (925, 592), (915, 622), (812, 622), (806, 588)],
        feather=1.0,
    )
    # Skin tone on chest around pendant is bright warm porcelain (R>238, G>216, B>210)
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

    # Build torso_inner from Peel 1 (corset + white blouse) + master's authentic neck & burgundy upper choker!
    # Why blend master's neck/choker (y: 505..620) onto Peel 1? Because Peel 1 removed the burgundy neck choker,
    # whereas master has the crisp burgundy choker band at y=528! And we inpaint out ONLY the floating whale pendant from chest skin!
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

    # Guardrail 1: Shave 14px across chin boundary and extend authentic rose-pink shaded neck skin upward (0 white V-ghost!)
    neck_sample = base_rgb[515:525, 836:890].reshape(-1, 3).astype(np.float32)
    neck_median = np.median(neck_sample, axis=0)  # authentic rose-pink shaded neck skin!
    chin_shave = cv2.dilate((head_silhouette_a > 0.04).astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21)), iterations=1) > 0
    upper_neck_box = (xx >= 818) & (xx <= 908) & (yy >= 482) & (yy <= 526)
    need_neck_fill = upper_neck_box & (chin_shave | (peel1_a < 0.5))
    shade_grad = 1.0 - 0.09 * np.clip((522.0 - yy) / 42.0, 0.0, 1.0)
    synth_neck_rgb = np.clip(neck_median[None, None, :] * shade_grad[:, :, None], 0, 255).astype(np.uint8)
    torso_rgb = np.where(need_neck_fill[:, :, None], synth_neck_rgb, torso_rgb)
    seam_neck = cv2.dilate(need_neck_fill.astype(np.uint8) * 255, kernel3, iterations=1) & (~need_neck_fill) & (yy >= 505) & (yy <= 532)
    torso_rgb = cv2.inpaint(torso_rgb, seam_neck.astype(np.uint8) * 255, 5, cv2.INPAINT_TELEA)

    # Trim ONLY the outer bare off-shoulder ruffle puffs on Peel 1 (above y=715 outside x=728..1000) so they tuck inside coat shoulders,
    # while keeping 100% of Peel 1's full waist/corset width below y=715 so swaying coat lapels NEVER expose a dark gap sliver!
    torso_keep_poly = poly_mask(
        (FULL_H, FULL_W),
        [
            (822, 484),
            (904, 484),
            (914, 545),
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
            (814, 545),
        ],
        feather=2.5,
    )
    neck_ext_a = poly_mask((FULL_H, FULL_W), [(824, 485), (902, 485), (906, 535), (820, 535)], feather=3.0)
    torso_a = np.maximum(peel1_a * torso_keep_poly, neck_ext_a * 0.99)
    # Remove any head overlap above y=484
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
    # LAYER 6: COAT FRONT PANELS, COAT BACK HEM & ARMS (Idle / Staff / Book)
    # =========================================================================
    # Clean anatomical shoulder-armhole seam curves separating High A-Pose sleeves from the coat lapels & brown backpack straps!
    left_arm_poly = [
        (280, 560),
        (696, 578),
        (704, 650),
        (698, 760),
        (691, 855),
        (668, 920),
        (642, 980),
        (612, 1045),
        (583, 1110),
        (555, 1190),
        (280, 1190),
    ]
    right_arm_poly = [
        (1032, 578),
        (1448, 560),
        (1448, 1190),
        (1173, 1190),
        (1145, 1110),
        (1115, 1045),
        (1084, 980),
        (1060, 920),
        (1035, 855),
        (1028, 760),
        (1024, 650),
    ]
    left_arm_zone = poly_mask((FULL_H, FULL_W), left_arm_poly, feather=1.0)
    right_arm_zone = poly_mask((FULL_H, FULL_W), right_arm_poly, feather=1.0)

    # Extract Idle Left & Right Arms (with 18px inward shoulder-tab tucked underneath backpack strap so arm rotation never shows a gap!)
    def build_arm_with_shoulder_tab(src_rgb, src_a, zone_mask, is_left: bool):
        vis_a = src_a * zone_mask
        sx0, sx1 = (686, 722) if is_left else (1006, 1042)
        tab_poly = poly_mask(
            (FULL_H, FULL_W),
            [(sx0, 586), (sx1, 594), (sx1, 795), (sx0, 795)],
            feather=4.5,
        )
        # Fill tab with clean teal sleeve fabric color sampled from upper sleeve
        sample_box = src_rgb[650:730, 635:675] if is_left else src_rgb[650:730, 1052:1092]
        teal_med = np.median(sample_box.reshape(-1, 3).astype(np.float32), axis=0).astype(np.uint8)
        arm_rgb = np.where((vis_a[:, :, None] < 0.45) & (tab_poly[:, :, None] > 0.05), teal_med[None, None, :], src_rgb)
        total_a = np.maximum(vis_a, tab_poly * 0.96 * (src_a > 0.2).astype(np.float32))
        return np.dstack([arm_rgb, np.clip(total_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(
        save_trimmed_layer(
            "arm_idle_left",
            build_arm_with_shoulder_tab(base_rgb, base_a, left_arm_zone, is_left=True),
            z_index=22,
            group="arm_l",
            pivot=(702, 608),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "arm_idle_right",
            build_arm_with_shoulder_tab(base_rgb, base_a, right_arm_zone, is_left=False),
            z_index=23,
            group="arm_r",
            pivot=(1026, 608),
        )
    )

    # Extract Action 1 (Waving Winged Alchemy Staff):
    # - arm_staff_left (gracefully lowered left arm)
    # - arm_staff_right (raised right arm + complete winged rainbow-crystal alchemy staff!)
    staff_left_zone = poly_mask(
        (FULL_H, FULL_W),
        [(280, 560), (696, 578), (704, 650), (696, 760), (686, 875), (650, 960), (612, 1045), (578, 1120), (545, 1190), (280, 1190)],
        feather=1.0,
    )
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

    staff_right_poly = [
        (1022, 40),
        (1710, 40),
        (1710, 1850),
        (1375, 1850),
        (1375, 980),
        (1140, 980),
        (1042, 885),
        (1022, 815),
        (1024, 650),
        (1032, 578),
    ]
    staff_right_zone = poly_mask((FULL_H, FULL_W), staff_right_poly, feather=1.0)
    manifest_layers.append(
        save_trimmed_layer(
            "arm_staff_right",
            build_arm_with_shoulder_tab(staff_rgb, staff_a, staff_right_zone, is_left=False),
            z_index=24,
            group="arm_r_staff",
            pivot=(1026, 612),
            extra={"actionMode": "staff", "orbTipX": 1306.0, "orbTipY": 314.0, "wristX": 1352.0, "wristY": 736.0},
        )
    )

    # Extract Action 2 (Reading Mysterious Alchemy Recipe Book):
    # Compare book_rgb vs master_fused (inside x: 545..1180, y: 575..1035) + include both bent sleeves from shoulders!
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
    # Book central rectangle + hands + bent cuffs/sleeves
    book_center_poly = poly_mask(
        (FULL_H, FULL_W),
        [(678, 692), (864, 736), (1048, 692), (1035, 922), (864, 956), (692, 922)],
        feather=1.2,
    )
    book_outer_sleeves = (book_upper_sleeves > 0.3) & (book_a > 0.25) & (
        (diff_book_master > 15.0)
        | (xx < 706)
        | (xx > 1022)
        | (book_center_poly > 0.35)
    )
    book_u8 = cv2.morphologyEx(book_outer_sleeves.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel9)
    # Fill book + hands interior cleanly, while preserving any true background holes outside book_a
    nl, lbls, stats, _ = cv2.connectedComponentsWithStats(book_u8, 8)
    book_clean = np.zeros_like(book_u8)
    for i in range(1, nl):
        if stats[i, cv2.CC_STAT_AREA] > 2000:
            book_clean[lbls == i] = 255
    book_layer_a = cv2.GaussianBlur(book_clean.astype(np.float32) / 255.0, (3, 3), 0.65) * book_a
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

    # Extract Outer Teal-Blue Coat Front Left & Right Panels + Coat Back Hem!
    # Notice: book_rgb has NO outer A-Pose sleeves sticking out below y=1025, giving super crisp lower coat outer edges!
    # Combine master_fused (y: 495..1645) minus Head, minus A-Pose sleeves, minus inner dress/legs!
    head_shave_coat = cv2.dilate((head_silhouette_a > 0.05).astype(np.uint8) * 255, kernel5, iterations=1) > 0
    arms_union = np.clip(left_arm_zone + right_arm_zone, 0.0, 1.0)
    coat_armless_a = base_a * (1.0 - arms_union) * (~head_shave_coat).astype(np.float32) * ((yy >= 498) & (yy <= 1648)).astype(np.float32)

    # Where is the inner opening of the coat front lapels?
    # Look at master_fused: the gold-trimmed inner edge of the left coat lapel runs cleanly from collar (824, 520) -> (750, 620) -> (735, 850) -> (675, 1200) -> (622, 1626)!
    # And the right coat lapel runs symmetrically from (902, 520) -> (978, 620) -> (993, 850) -> (1053, 1200) -> (1106, 1626)!
    # Between those two inner lapel lines (x: 622..1106, y: 1280..1460) sits the recessed beige COAT BACK HEM behind her thighs!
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

    cfl_a = coat_armless_a * coat_front_left_inner
    cfr_a = coat_armless_a * coat_front_right_inner

    # Clean small isolated specks
    def keep_largest_cc(alpha_f, min_area=1500):
        u8 = (alpha_f > 0.15).astype(np.uint8)
        nl, lbls, stats, _ = cv2.connectedComponentsWithStats(u8, 8)
        keep = np.zeros_like(u8)
        for i in range(1, nl):
            if stats[i, cv2.CC_STAT_AREA] >= min_area:
                keep[lbls == i] = 1
        return cv2.GaussianBlur(alpha_f * keep, (3, 3), 0.45)

    cfl_a = keep_largest_cc(cfl_a)
    cfr_a = keep_largest_cc(cfr_a)

    manifest_layers.append(
        save_trimmed_layer(
            "coat_front_left",
            np.dstack([base_rgb, np.clip(cfl_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=25,
            group="coat_l",
            pivot=(755, 585),
        )
    )
    manifest_layers.append(
        save_trimmed_layer(
            "coat_front_right",
            np.dstack([base_rgb, np.clip(cfr_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=26,
            group="coat_r",
            pivot=(973, 585),
        )
    )

    # KYS Step 4: Dynamic Coat Lapel Cast Shadow onto Inner Corset & Red Skirt (z=20)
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

    # Coat Back Hem Lining (z=5, behind legs & skirt so coat flare looks 3D wrap-around!)
    # Synthesize a clean continuous back inner coat skirt shape spanning x: 585..1143, y: 1180..1445 using the exact warm-beige lining & dark-navy bottom border sampled from master!
    beige_lining_med = np.median(base_rgb[1355:1395, 650:685].reshape(-1, 3).astype(np.float32), axis=0)
    navy_border_med = np.median(base_rgb[1415:1430, 645:685].reshape(-1, 3).astype(np.float32), axis=0)
    back_hem_poly = poly_mask(
        (FULL_H, FULL_W),
        [(625, 1150), (1103, 1150), (1135, 1435), (864, 1446), (593, 1435)],
        feather=2.0,
    )
    is_bottom_trim = np.clip((yy - 1404.0) / 8.0, 0.0, 1.0)[:, :, None]
    # Add subtle vertical fold shading so back lining looks richly painted
    fold_wave = (0.92 + 0.08 * np.cos((xx - 864.0) / 42.0))[:, :, None]
    synth_back_rgb = np.clip(
        (beige_lining_med[None, None, :] * (1.0 - is_bottom_trim) + navy_border_med[None, None, :] * is_bottom_trim) * fold_wave,
        0,
        255,
    ).astype(np.uint8)
    # Keep real master pixels where visible between legs/coat, and seamless synth_back_rgb behind legs/skirt!
    vis_back = (yy >= 1310) & (yy <= 1455) & (base_a > 0.5) & (peel1_a < 0.25) & (cfl_a < 0.25) & (cfr_a < 0.25)
    back_rgb = np.where(vis_back[:, :, None], base_rgb, synth_back_rgb)
    back_a = np.maximum(back_hem_poly * 0.98, vis_back.astype(np.float32) * base_a)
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
    # LAYER 7: 4K HEAD BASE, EYE SOCKETS, IRISES, HIGHLIGHTS, LASHES, LIDS, MOUTHS & BANGS
    # =========================================================================
    head_rgb = base_rgb.copy()

    # Forehead reveal zone (strictly above upper eyelashes y~376, inside face skin x:756..968)
    forehead_poly = [
        (764, 252),
        (815, 236),
        (864, 234),
        (915, 238),
        (960, 258),
        (966, 336),
        (958, 369),
        (890, 372),
        (864, 378),
        (835, 372),
        (766, 369),
        (758, 336),
    ]
    forehead_blend = poly_mask((FULL_H, FULL_W), forehead_poly, feather=7.0)
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - forehead_blend[:, :, None])
        + occl_rgb.astype(np.float32) * forehead_blend[:, :, None]
    ).astype(np.uint8)

    # Eye socket sclera & clipping masks (measured on diag_head_grid.jpg: Left=(795, 411), Right=(928, 411))
    occl_gray = cv2.cvtColor(occl_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    occl_sat = occl_rgb.max(axis=2).astype(np.float32) - occl_rgb.min(axis=2).astype(np.float32)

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

    socket_left = extract_eye_socket(795.0, 411.0, 44.0, 34.0)
    socket_right = extract_eye_socket(928.0, 411.0, 44.0, 34.0)
    eye_socket_union = np.clip(socket_left + socket_right, 0.0, 1.0)

    sclera_replace = cv2.GaussianBlur(
        cv2.dilate((eye_socket_union > 0.25).astype(np.uint8) * 255, kernel5, iterations=1).astype(np.float32) / 255.0,
        (7, 7),
        1.5,
    )
    head_rgb = (
        head_rgb.astype(np.float32) * (1.0 - sclera_replace[:, :, None])
        + occl_rgb.astype(np.float32) * sclera_replace[:, :, None]
    ).astype(np.uint8)

    # Erase closed mouth line from head_rgb & extract mouth_closed
    mouth_closed_box = poly_mask((FULL_H, FULL_W), [(832, 469), (894, 469), (894, 488), (832, 488)], feather=1.8)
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

    # Auto-detect main specular catchlights & extract Irises + Highlights
    def extract_iris_and_highlight(cx: float, cy: float, rx: float, ry: float):
        in_eye = (((xx - cx) / (rx * 0.92)) ** 2 + ((yy - cy) / (ry * 0.92)) ** 2) <= 1.0
        # Specular white catchlights inside iris (high luminance, low saturation, upper/side of iris)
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

        ir_rgb, ir_diff_a = unpremultiply_against_bg(iris_filled, occl_rgb, min_diff=12.0, full_diff=45.0)
        core_ell = (((xx - cx) / (rx * 0.78)) ** 2 + ((yy - cy) / (ry * 0.78)) ** 2) <= 1.0
        ir_a = np.maximum(ir_diff_a, core_ell.astype(np.float32) * 0.96) * iris_ell
        lash_cut_y = cy - ry * 0.72
        ir_a *= np.clip((yy - lash_cut_y) / 5.5, 0.0, 1.0)
        ir_rgba = np.dstack([ir_rgb, np.clip(ir_a * 255.0, 0, 255).astype(np.uint8)])
        return ir_rgba, hl_rgba, (hx, hy)

    iris_l, hl_l, hl_piv_l = extract_iris_and_highlight(796.0, 411.0, 31.0, 28.0)
    iris_r, hl_r, hl_piv_r = extract_iris_and_highlight(928.0, 411.0, 31.0, 28.0)
    manifest_layers.append(save_trimmed_layer("iris_left", iris_l, z_index=34, group="iris_l", pivot=(796, 411)))
    manifest_layers.append(save_trimmed_layer("iris_right", iris_r, z_index=35, group="iris_r", pivot=(928, 411)))
    manifest_layers.append(save_trimmed_layer("highlight_left", hl_l, z_index=36, group="hl_l", pivot=hl_piv_l))
    manifest_layers.append(save_trimmed_layer("highlight_right", hl_r, z_index=37, group="hl_r", pivot=hl_piv_r))

    # Upper Eyelashes (z=40, 41)
    lash_l_zone = poly_mask((FULL_H, FULL_W), [(748, 372), (842, 374), (840, 415), (816, 396), (775, 396), (748, 418)], feather=1.5)
    lash_r_zone = poly_mask((FULL_H, FULL_W), [(884, 374), (978, 372), (978, 418), (950, 396), (910, 396), (886, 415)], feather=1.5)

    def extract_upper_lash(zone):
        dark_score = np.clip((202.0 - base_rgb.min(axis=2).astype(np.float32)) / 56.0, 0.0, 1.0)
        la = cv2.GaussianBlur(dark_score, (3, 3), 0.45) * zone * (1.0 - np.clip((eye_socket_union - 0.55) * 2.5, 0.0, 1.0))
        return np.dstack([base_rgb, np.clip(la * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("upper_lash_left", extract_upper_lash(lash_l_zone), z_index=40, group="lash_l", pivot=(795, 390)))
    manifest_layers.append(save_trimmed_layer("upper_lash_right", extract_upper_lash(lash_r_zone), z_index=41, group="lash_r", pivot=(929, 390)))

    # Expression Eyelids (Blink & Happy ^ ^, z=45..48)
    # Keep eyelid skin polygon strictly inside temple hair (x: 760..966) so porcelain eyelid patches never overwrite outer wine-red temple hair!
    temple_hair = ((wine_score > 24.0) & (g_f < 145.0) & ((xx < 766) | (xx > 960))).astype(np.float32)
    not_temple_hair = 1.0 - cv2.GaussianBlur(temple_hair, (5, 5), 1.0)
    left_lid_poly = [(760, 375), (796, 368), (842, 374), (844, 434), (826, 450), (766, 450), (756, 428)]
    right_lid_poly = [(884, 374), (928, 368), (966, 375), (970, 428), (960, 450), (900, 450), (882, 434)]
    lid_mask_l = poly_mask((FULL_H, FULL_W), left_lid_poly, feather=4.0) * head_silhouette_a * not_temple_hair
    lid_mask_r = poly_mask((FULL_H, FULL_W), right_lid_poly, feather=4.0) * head_silhouette_a * not_temple_hair

    # Guardrail 4: Clean ONLY central forehead bang tips above y=384 (x: 778..948), never touching temple hair or happy-eye dark arch!
    blink_w_score = (blink_rgb[:, :, 0].astype(np.float32) - blink_rgb[:, :, 1].astype(np.float32)) - 0.65 * np.maximum(0.0, blink_rgb[:, :, 1].astype(np.float32) - blink_rgb[:, :, 2].astype(np.float32))
    true_bang_on_face = (blink_w_score > 28.0) & (blink_rgb[:, :, 1] < 140) & (xx >= 778) & (xx <= 948) & (yy < 383)
    bang_lid_u8 = cv2.dilate(true_bang_on_face.astype(np.uint8) * 255, kernel3, iterations=1)
    blink_clean = cv2.inpaint(blink_rgb, bang_lid_u8, 5, cv2.INPAINT_TELEA)
    happy_clean = cv2.inpaint(happy_rgb, bang_lid_u8, 5, cv2.INPAINT_TELEA)

    manifest_layers.append(save_trimmed_layer("blink_left", np.dstack([blink_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=45, group="lid_blink_l", pivot=(795, 412)))
    manifest_layers.append(save_trimmed_layer("blink_right", np.dstack([blink_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=46, group="lid_blink_r", pivot=(929, 412)))
    manifest_layers.append(save_trimmed_layer("happy_eye_left", np.dstack([happy_clean, np.clip(lid_mask_l * 255.0, 0, 255).astype(np.uint8)]), z_index=47, group="lid_happy_l", pivot=(795, 410)))
    manifest_layers.append(save_trimmed_layer("happy_eye_right", np.dstack([happy_clean, np.clip(lid_mask_r * 255.0, 0, 255).astype(np.uint8)]), z_index=48, group="lid_happy_r", pivot=(929, 410)))

    # Three-Stage Mouth Layers: mouth_closed (z=50), mouth_mid (from blink_rgb, z=51), mouth_open (from happy_rgb, z=52)
    manifest_layers.append(
        save_trimmed_layer("mouth_closed", np.dstack([mc_rgb, np.clip(mc_a * 255.0, 0, 255).astype(np.uint8)]), z_index=50, group="mouth_closed", pivot=(863, 478))
    )

    open_mouth_zone = poly_mask((FULL_H, FULL_W), [(822, 462), (904, 462), (904, 508), (822, 508)], feather=2.0)

    def extract_open_mouth(src_patch_rgb):
        # Extract strictly the compact lip outline + coral inner mouth shape (zero surrounding cheek/chin box bleed!)
        m_core = (open_mouth_zone > 0.4) & (
            ((src_patch_rgb[:, :, 0].astype(np.float32) - src_patch_rgb[:, :, 1].astype(np.float32)) > 20.0)
            | (src_patch_rgb.min(axis=2) < 215)
        )
        m_closed = cv2.morphologyEx(m_core.astype(np.uint8) * 255, cv2.MORPH_CLOSE, kernel9)
        contours, _ = cv2.findContours(m_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        m_filled = np.zeros_like(m_closed)
        for cnt in contours:
            if cv2.contourArea(cnt) > 80:
                cv2.drawContours(m_filled, [cnt], -1, 255, thickness=cv2.FILLED)
        m_dil = cv2.dilate(m_filled, kernel3, iterations=1)
        final_a = cv2.GaussianBlur(m_dil.astype(np.float32) / 255.0, (5, 5), 0.85) * open_mouth_zone
        clean_rgb = fill_transparent_rgb_nearest(src_patch_rgb, final_a)
        return np.dstack([clean_rgb, np.clip(final_a * 255.0, 0, 255).astype(np.uint8)])

    manifest_layers.append(save_trimmed_layer("mouth_mid", extract_open_mouth(blink_clean), z_index=51, group="mouth_mid", pivot=(863, 474)))
    manifest_layers.append(save_trimmed_layer("mouth_open", extract_open_mouth(happy_clean), z_index=52, group="mouth_open", pivot=(863, 473)))

    # Front Bangs + Bangs Forehead Cast Shadow (z=58 & z=60)
    bangs_crown_poly = [
        (742, 224),
        (790, 198),
        (864, 194),
        (938, 198),
        (978, 228),
        (974, 378),
        (936, 374),
        (890, 388),
        (845, 392),
        (792, 376),
        (748, 378),
        (736, 310),
    ]
    bangs_outer_zone = poly_mask((FULL_H, FULL_W), bangs_crown_poly, feather=2.5)
    raw_bang_hair = ((wine_score > 28.0) & (g_f < 142.0)) | ((yy < 285) & (wine_score > 18.0))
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

    bangs_unp_rgb, bangs_forehead_a = unpremultiply_against_bg(base_rgb, occl_rgb, min_diff=16.0, full_diff=52.0)
    bangs_core_f = cv2.GaussianBlur((bangs_wine_main > 0).astype(np.float32), (3, 3), 0.55)
    bangs_tip_a = np.maximum(bangs_core_f, bangs_forehead_a * within_2px_of_wine.astype(np.float32)) * not_upper_lash

    crown_solid_zone = poly_mask(
        (FULL_H, FULL_W),
        [(752, 226), (795, 204), (864, 198), (932, 204), (968, 230), (968, 268), (752, 268)],
        feather=10.0,
    )
    bangs_final_a = np.maximum(bangs_tip_a * bangs_outer_zone, crown_solid_zone * (bangs_wine_main > 0).astype(np.float32)) * head_silhouette_a
    bangs_final_rgb = np.where((forehead_blend[:, :, None] > 0.2) & (bangs_final_a[:, :, None] < 0.9), bangs_unp_rgb, base_rgb)

    manifest_layers.append(
        save_trimmed_layer(
            "front_bangs",
            np.dstack([bangs_final_rgb, np.clip(bangs_final_a * 255.0, 0, 255).astype(np.uint8)]),
            z_index=60,
            group="bangs",
            pivot=(864, 220),
        )
    )

    # KYS Step 4: Dynamic Bangs Cast Shadow onto Forehead (z=58)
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

    # =========================================================================
    # STEP 5: PROCESS & EXTRAPOLATE FULL-BODY 2.5D GRAYSCALE DEPTH MAP
    # =========================================================================
    print("4. Processing 1:1 grayscale 2.5D depth map...")
    dep_raw = np.array(Image.open(os.path.join(SRC_DIR, "02_full_depth_map.jpg")).convert("L"))
    dep_2x = cv2.resize(dep_raw, (FULL_W, FULL_H), interpolation=cv2.INTER_LANCZOS4).astype(np.float32)
    # Erode silhouette slightly so black #000000 background border never creates steep cliff artifacts, then extrapolate outward!
    dep_valid = cv2.erode(((dep_2x > 16.0) & (base_a > 0.5)).astype(np.uint8) * 255, kernel9, iterations=1) > 0
    _, dep_idx = distance_transform_edt(~dep_valid, return_indices=True)
    dep_extrap = dep_2x[dep_idx[0], dep_idx[1]]
    dep_smooth = cv2.GaussianBlur(dep_extrap, (25, 25), 6.0)
    # Save compact 576x768 smooth heightmap PNG (~120KB) for instant browser load
    Image.fromarray(np.clip(dep_smooth, 0, 255).astype(np.uint8)).resize((576, 768), Image.Resampling.LANCZOS).save(DEPTH_OUT_PATH)

    # =========================================================================
    # WRITE MANIFEST.JSON
    # =========================================================================
    manifest = {
        "id": "sophie_a17_full",
        "era": "a17_novice",
        "name": "苏菲·诺伊恩缪勒（初代 A17 经典蓝外套 · 等比全身 2.5D）",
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
            "staffWrist": [1352.0, 736.0],
        },
        "eyeSockets": {
            "left": {"cx": 796.0, "cy": 411.0, "rx": 34.0, "ry": 30.0},
            "right": {"cx": 928.0, "cy": 411.0, "rx": 34.0, "ry": 30.0},
        },
        "mouth": {"cx": 863.0, "cy": 478.0, "upperLipY": 470.0},
        "layers": sorted(manifest_layers, key=lambda x: x["zIndex"]),
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"Exported {len(manifest_layers)} full-body layers to {SKIN_DIR}")

    # =========================================================================
    # OFFLINE 4-POSE STRESS-TEST QA SHEET + 2.5x HEAD/NECK/SHOULDER ZOOM
    # =========================================================================
    print("5. Rendering offline 4-pose QA composite & head/neck zoom...")
    loaded = {
        m["id"]: (m, Image.open(os.path.join(WORKSPACE, "web_25d", m["file"])).convert("RGBA"))
        for m in manifest["layers"]
    }

    def render_qa_pose(title, action_mode="idle", head_dx=0, head_dy=0, gaze_dx=0, gaze_dy=0, coat_dx=0, skirt_dx=0, blink_l=0.0, blink_r=0.0, happy_l=0.0, happy_r=0.0, mouth_stage="closed"):
        canvas = Image.new("RGBA", (FULL_W, FULL_H), (22, 24, 34, 255))

        def paste(lid, dx=0.0, dy=0.0, opacity=1.0, clip_eyes=False):
            if opacity <= 0.01 or lid not in loaded:
                return
            meta, lim = loaded[lid]
            if opacity < 0.999:
                arr = np.array(lim)
                arr[:, :, 3] = (arr[:, :, 3].astype(np.float32) * opacity).astype(np.uint8)
                lim = Image.fromarray(arr)
            temp = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
            temp.paste(lim, (int(round(meta["x"] + dx)), int(round(meta["y"] + dy))))
            if clip_eyes:
                em_meta, em_im = loaded["eye_clip_mask"]
                em_full = Image.new("RGBA", (FULL_W, FULL_H), (0, 0, 0, 0))
                em_full.paste(em_im, (int(round(em_meta["x"] + head_dx)), int(round(em_meta["y"] + head_dy))))
                t_arr = np.array(temp)
                e_arr = np.array(em_full)[:, :, 3].astype(np.float32) / 255.0
                t_arr[:, :, 3] = (t_arr[:, :, 3].astype(np.float32) * e_arr).astype(np.uint8)
                temp = Image.fromarray(t_arr)
            canvas.alpha_composite(temp)

        paste("coat_back_hem", -coat_dx * 0.4, 0)
        paste("back_hair_left", head_dx * 0.85 - head_dx * 0.4, head_dy)
        paste("legs_and_boots", 0, 0)
        paste("skirt_cast_shadow", skirt_dx * 0.5, 0)
        paste("skirt_red", skirt_dx, 0)
        paste("torso_inner", head_dx * 0.3, 0)
        paste("coat_shadow_inner", coat_dx * 0.5, 0)
        paste("whale_pendant", head_dx * 0.45, 0)

        if action_mode == "idle":
            paste("arm_idle_left", -coat_dx * 0.3, 0)
            paste("arm_idle_right", coat_dx * 0.3, 0)
        elif action_mode == "staff":
            paste("arm_staff_left", -coat_dx * 0.2, 0)
            paste("arm_staff_right", coat_dx * 0.2, 0)

        paste("coat_front_left", -coat_dx, 0)
        paste("coat_front_right", coat_dx, 0)

        if action_mode == "book":
            paste("arms_reading_book", head_dx * 0.2, 0)

        paste("head_base", head_dx, head_dy)

        open_l = 1.0 - max(blink_l, happy_l)
        open_r = 1.0 - max(blink_r, happy_r)
        if open_l > 0.02:
            paste("iris_left", head_dx + gaze_dx, head_dy + gaze_dy, opacity=open_l, clip_eyes=True)
            paste("highlight_left", head_dx + gaze_dx * 0.65, head_dy + gaze_dy * 0.65, opacity=open_l, clip_eyes=True)
            paste("upper_lash_left", head_dx, head_dy, opacity=open_l)
        if open_r > 0.02:
            paste("iris_right", head_dx + gaze_dx, head_dy + gaze_dy, opacity=open_r, clip_eyes=True)
            paste("highlight_right", head_dx + gaze_dx * 0.65, head_dy + gaze_dy * 0.65, opacity=open_r, clip_eyes=True)
            paste("upper_lash_right", head_dx, head_dy, opacity=open_r)

        paste("blink_left", head_dx, head_dy, opacity=blink_l)
        paste("blink_right", head_dx, head_dy, opacity=blink_r)
        paste("happy_eye_left", head_dx, head_dy, opacity=happy_l)
        paste("happy_eye_right", head_dx, head_dy, opacity=happy_r)

        if mouth_stage == "closed":
            paste("mouth_closed", head_dx, head_dy)
        elif mouth_stage == "mid":
            paste("mouth_mid", head_dx, head_dy)
        elif mouth_stage == "open":
            paste("mouth_open", head_dx, head_dy)

        paste("bangs_shadow", head_dx * 1.12, head_dy)
        paste("front_bangs", head_dx * 1.15, head_dy)
        return canvas, title

    c1, t1 = render_qa_pose("1. Idle Full-Body (Dark Halo Check)")
    c2, t2 = render_qa_pose("2. Coat/Skirt Sway + Gaze Left + Mid Mouth", head_dx=-8, gaze_dx=-8, coat_dx=14, skirt_dx=-10, mouth_stage="mid")
    c3, t3 = render_qa_pose("3. Action: Waving Alchemy Staff + Happy Open", action_mode="staff", head_dx=6, coat_dx=8, happy_l=1.0, happy_r=1.0, mouth_stage="open")
    c4, t4 = render_qa_pose("4. Action: Reading Alchemy Book + Calm Blink", action_mode="book", head_dx=0, head_dy=6, blink_l=1.0, blink_r=1.0, mouth_stage="closed")

    panel_w, panel_h = 460, 614
    sheet = Image.new("RGB", (panel_w * 2, panel_h * 2), (18, 20, 28))
    for idx, (canv, title) in enumerate([(c1, t1), (c2, t2), (c3, t3), (c4, t4)]):
        thumb = canv.convert("RGB").resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(thumb)
        dr.rectangle([(8, 8), (390, 32)], fill=(0, 0, 0))
        dr.text((14, 13), title, fill=(140, 255, 200))
        sheet.paste(thumb, ((idx % 2) * panel_w, (idx // 2) * panel_h))
    sheet.save(os.path.join(SRC_DIR, "qa_full_a17_states.jpg"), quality=92)

    # Also save 1:1 crop zoom of head + neck + shoulders across the 4 poses!
    zoom_sheet = Image.new("RGB", (1100, 560), (18, 20, 28))
    for idx, canv in enumerate([c1, c2, c3, c4]):
        zcrop = canv.convert("RGB").crop((660, 200, 1080, 960)).resize((265, 480), Image.Resampling.LANCZOS)
        zoom_sheet.paste(zcrop, (10 + idx * 272, 40))
    zoom_sheet.save(os.path.join(SRC_DIR, "qa_head_neck_zoom.jpg"), quality=92)
    print("Saved qa_full_a17_states.jpg and qa_head_neck_zoom.jpg")


if __name__ == "__main__":
    main()
