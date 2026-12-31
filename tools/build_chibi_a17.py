import json
import os
import cv2
import numpy as np
from PIL import Image
from scipy.ndimage import distance_transform_edt

WORKSPACE = r"e:\Sophie Neuenmuller"
SRC_DIR = os.path.join(WORKSPACE, "build_tmp", "a17_chibi")
SKIN_DIR = os.path.join(WORKSPACE, "web_25d", "assets", "skins", "sophie_a17_chibi")
LAYERS_DIR = os.path.join(SKIN_DIR, "layers")
MANIFEST_PATH = os.path.join(SKIN_DIR, "manifest.json")

os.makedirs(LAYERS_DIR, exist_ok=True)
for old_f in os.listdir(LAYERS_DIR):
    if old_f.endswith(".png"):
        os.remove(os.path.join(LAYERS_DIR, old_f))

CANVAS_W, CANVAS_H = 1024, 1024


def load_rgb(filename: str) -> np.ndarray:
    path = os.path.join(SRC_DIR, filename)
    bgr = cv2.imread(path, cv2.IMREAD_COLOR)
    if bgr is None:
        raise FileNotFoundError(f"Missing chibi source plate: {path}")
    if bgr.shape[:2] != (CANVAS_H, CANVAS_W):
        bgr = cv2.resize(bgr, (CANVAS_W, CANVAS_H), interpolation=cv2.INTER_LANCZOS4)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def align_euclidean(target_rgb: np.ndarray, ref_rgb: np.ndarray, mask: np.ndarray = None) -> tuple[np.ndarray, float]:
    ref_g = cv2.cvtColor(ref_rgb, cv2.COLOR_RGB2GRAY)
    tgt_g = cv2.cvtColor(target_rgb, cv2.COLOR_RGB2GRAY)
    warp = np.eye(2, 3, dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 120, 1e-6)
    cc, warp = cv2.findTransformECC(ref_g, tgt_g, warp, cv2.MOTION_EUCLIDEAN, criteria, mask)
    corners = np.vstack([
        target_rgb[:25, :25].reshape(-1, 3),
        target_rgb[:25, -25:].reshape(-1, 3),
        target_rgb[-25:, :25].reshape(-1, 3),
        target_rgb[-25:, -25:].reshape(-1, 3),
    ])
    border_val = tuple(int(v) for v in np.median(corners, axis=0))
    aligned = cv2.warpAffine(
        target_rgb,
        warp,
        (CANVAS_W, CANVAS_H),
        flags=cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )
    return aligned, float(cc)


def fill_transparent_rgb_nearest(rgb: np.ndarray, alpha_f: np.ndarray) -> np.ndarray:
    valid = alpha_f > 0.35
    if not np.any(valid):
        return rgb
    _, indices = distance_transform_edt(~valid, return_indices=True)
    filled = rgb[indices[0], indices[1]]
    return np.where(valid[:, :, None], rgb, filled)


def extract_clean_chibi_fg(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    Zero-halo foreground extraction from flat #E2E6EC background:
    1. Border-connected flood background + enclosed hair/underarm cool-gray background pockets.
    2. Anti-aliased sub-pixel alpha ramp + RGB foreground decontamination.
    3. Nearest-opaque hidden RGB fill for zero dark/white premultiplied fringes.
    """
    h, w = rgb.shape[:2]
    rgb_f = rgb.astype(np.float32)
    corners = np.concatenate(
        [
            rgb_f[:35, :35].reshape(-1, 3),
            rgb_f[:35, -35:].reshape(-1, 3),
            rgb_f[-35:, :35].reshape(-1, 3),
            rgb_f[-35:, -35:].reshape(-1, 3),
        ],
        axis=0,
    )
    bg = np.median(corners, axis=0)

    dist = np.linalg.norm(rgb_f - bg[None, None, :], axis=2)
    cool_bias = rgb_f[:, :, 2] - rgb_f[:, :, 0]  # #E2E6EC has B - R ~ +10..+11

    bg_cand = (dist < 17.5) & (cool_bias > 2.0)
    _, lbls = cv2.connectedComponents(bg_cand.astype(np.uint8), connectivity=8)

    border_labels = set()
    border_labels.update(np.unique(lbls[0, :]).tolist())
    border_labels.update(np.unique(lbls[-1, :]).tolist())
    border_labels.update(np.unique(lbls[:, 0]).tolist())
    border_labels.update(np.unique(lbls[:, -1]).tolist())
    border_labels.discard(0)

    is_bg = np.isin(lbls, list(border_labels))

    # Punch enclosed cool-gray #E2E6EC pockets inside hair strands and underarms/legs
    # Note: Chibi sclera white is inside x=395..615, y=315..385 and has R>210, B-R < 8; exclude face core!
    yy, xx = np.mgrid[0:h, 0:w]
    in_face_core = (xx >= 385) & (xx <= 630) & (yy >= 260) & (yy <= 455)
    enclosed_pocket = (~in_face_core) & (dist < 12.0) & (cool_bias > 5.5)
    is_bg = is_bg | enclosed_pocket

    bg_dil = cv2.dilate(is_bg.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
    rim_zone = bg_dil & (~is_bg)

    raw_a = (~is_bg).astype(np.float32)
    rim_ramp = np.clip((dist - 6.0) / 21.0, 0.0, 1.0)
    alpha = np.where(rim_zone, np.minimum(raw_a, rim_ramp), raw_a)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.48)
    alpha = np.where(is_bg & (dist < 8.8), 0.0, alpha)

    fg_bin = (alpha > 0.76).astype(np.uint8) * 255
    eroded = cv2.erode(fg_bin, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
    _, nearest_idx = distance_transform_edt(~eroded, return_indices=True)
    interior_rgb = rgb_f[nearest_idx[0], nearest_idx[1]]

    safe_a = np.maximum(alpha[:, :, None], 0.25)
    unpremult = np.clip((rgb_f - (1.0 - alpha[:, :, None]) * bg[None, None, :]) / safe_a, 0.0, 255.0)
    clean_rim_rgb = 0.52 * unpremult + 0.48 * interior_rgb

    decontam_rgb = np.where((alpha[:, :, None] > 0.01) & (alpha[:, :, None] < 0.94), clean_rim_rgb, rgb_f)
    decontam_u8 = np.clip(decontam_rgb, 0, 255).astype(np.uint8)
    clean_rgb = fill_transparent_rgb_nearest(decontam_u8, alpha)
    return clean_rgb, alpha


def check_rim_halo(name: str, rgb: np.ndarray, alpha: np.ndarray) -> float:
    rim = (alpha > 0.08) & (alpha < 0.85)
    if np.sum(rim) == 0:
        return 0.0
    bright_cool = rim & (rgb.min(axis=2) > 220) & ((rgb[:, :, 2].astype(int) - rgb[:, :, 0].astype(int)) > 4)
    ratio = float(np.sum(bright_cool)) / float(np.sum(rim))
    print(f"  [QA] {name:22s} outer cool-bright>220 rim ratio = {ratio * 100:.2f}%")
    assert ratio < 0.05, f"Halo QA failed on {name}: {ratio * 100:.2f}%"
    return ratio


def poly_mask(shape_hw, pts, feather=2.0) -> np.ndarray:
    m = np.zeros(shape_hw, dtype=np.uint8)
    cv2.fillPoly(m, [np.array(pts, dtype=np.int32)], 255)
    mf = m.astype(np.float32) / 255.0
    if feather > 0:
        k = int(max(3, round(feather * 4) | 1))
        mf = cv2.GaussianBlur(mf, (k, k), feather)
    return np.clip(mf, 0.0, 1.0)


def erase_default_mouth_to_skin(rgb: np.ndarray, radius_x=31.0, radius_y=14.5, cy=417.0) -> np.ndarray:
    """Cleanly inpaint the mouth area around (511, cy) using surrounding porcelain skin."""
    out = rgb.copy()
    ring_mask = np.zeros((CANVAS_H, CANVAS_W), dtype=bool)
    ring_mask[392:448, 456:566] = True
    ring_mask[int(cy - radius_y - 2):int(cy + radius_y + 3), int(511 - radius_x - 2):int(511 + radius_x + 3)] = False
    skin_med = np.median(out[ring_mask], axis=0).astype(np.float32)

    yy, xx = np.mgrid[0:CANVAS_H, 0:CANVAS_W]
    r_norm = np.sqrt(((xx - 511.0) / radius_x) ** 2 + ((yy - cy) / radius_y) ** 2)
    blend = np.clip((1.15 - r_norm) / 0.32, 0.0, 1.0)
    out_f = out.astype(np.float32) * (1.0 - blend[:, :, None]) + skin_med[None, None, :] * blend[:, :, None]
    return np.clip(out_f, 0, 255).astype(np.uint8)


def extract_mouth_cutout(
    src_rgb: np.ndarray,
    skin_ref_rgb: np.ndarray,
    keep_single_cc=True,
    min_diff=12.0,
    full_diff=42.0,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Extract crisp mouth ink/interior strictly above chin jawline (y <= 448; chin is at y=462).
    """
    yy, xx = np.mgrid[0:CANVAS_H, 0:CANVAS_W]
    # Safe elliptical search window centered at (511, 420), max y = 448 (14px above chin!)
    zone = (((xx - 511.0) / 38.0) ** 2 + ((yy - 420.0) / 25.0) ** 2 <= 1.0) & (yy >= 393) & (yy <= 448)

    src_f = src_rgb.astype(np.float32)
    ref_f = skin_ref_rgb.astype(np.float32)
    dist = np.linalg.norm(src_f - ref_f, axis=2)
    darkness = np.maximum(0.0, ref_f.mean(axis=2) - src_f.mean(axis=2))
    score = 0.62 * dist + 0.58 * darkness
    alpha = np.where(zone, np.clip((score - min_diff) / (full_diff - min_diff), 0.0, 1.0), 0.0)

    if keep_single_cc:
        bin_m = (alpha > 0.10).astype(np.uint8)
        num_lbl, lbls, stats, centroids = cv2.connectedComponentsWithStats(bin_m, connectivity=8)
        if num_lbl > 1:
            best_lbl = -1
            best_score = -1e9
            for l_idx in range(1, num_lbl):
                area = stats[l_idx, cv2.CC_STAT_AREA]
                cx, cy = centroids[l_idx]
                d_center = np.hypot(cx - 511.0, cy - 418.0)
                sc = area - 4.0 * d_center
                if sc > best_score:
                    best_score = sc
                    best_lbl = l_idx
            keep = cv2.dilate((lbls == best_lbl).astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1) > 0
            alpha = np.where(keep, alpha, 0.0)

    alpha = cv2.GaussianBlur(alpha, (3, 3), 0.42)
    alpha = np.where(yy > 449, 0.0, alpha)

    safe_a = np.maximum(alpha[:, :, None], 0.24)
    unpremult = np.clip((src_f - (1.0 - alpha[:, :, None]) * ref_f) / safe_a, 0.0, 255.0)
    out_rgb = np.where(alpha[:, :, None] < 0.92, unpremult, src_f).astype(np.uint8)
    out_rgb = fill_transparent_rgb_nearest(out_rgb, alpha)
    return out_rgb, alpha


def save_trimmed_layer(
    layers_meta: list,
    layer_id: str,
    rgb: np.ndarray,
    alpha_f: np.ndarray,
    role: str,
    z_index: int,
    extra: dict = None,
):
    alpha_u8 = np.clip(np.round(alpha_f * 255.0), 0, 255).astype(np.uint8)
    ys, xs = np.where(alpha_u8 > 2)
    if len(xs) == 0:
        raise ValueError(f"Layer {layer_id} is completely empty!")
    pad = 4
    x0 = max(0, int(xs.min()) - pad)
    y0 = max(0, int(ys.min()) - pad)
    x1 = min(CANVAS_W, int(xs.max()) + 1 + pad)
    y1 = min(CANVAS_H, int(ys.max()) + 1 + pad)

    crop_rgb = fill_transparent_rgb_nearest(rgb[y0:y1, x0:x1], alpha_f[y0:y1, x0:x1])
    crop_a = alpha_u8[y0:y1, x0:x1]
    rgba = np.dstack([crop_rgb, crop_a])

    fname = f"{layer_id}.png"
    Image.fromarray(rgba, mode="RGBA").save(os.path.join(LAYERS_DIR, fname), optimize=True)

    entry = {
        "id": layer_id,
        "file": f"layers/{fname}",
        "role": role,
        "z": z_index,
        "bbox": [x0, y0, x1 - x0, y1 - y0],
    }
    if extra:
        entry.update(extra)
    layers_meta.append(entry)
    return rgba, (x0, y0, x1, y1)


def main():
    print("=== Building Stage 1B Sophie A17 Chibi Asset Package ===")
    idle_raw = load_rgb("00_chibi_idle_master.jpg")

    # Mask out face interior when aligning facial expression plates & perch pose
    outer_head_mask = np.ones((CANVAS_H, CANVAS_W), dtype=np.uint8) * 255
    outer_head_mask[258:462, 365:645] = 0

    blink_open_raw, cc_blink = align_euclidean(load_rgb("01_face_blink_open.jpg"), idle_raw, outer_head_mask)
    happy_cat_raw, cc_happy = align_euclidean(load_rgb("01_face_happy_cat.jpg"), idle_raw, outer_head_mask)
    starry_mid_raw, cc_starry = align_euclidean(load_rgb("01_face_starry_mid.jpg"), idle_raw, outer_head_mask)
    halfmoon_pout_raw, cc_pout = align_euclidean(load_rgb("01_face_halfmoon_pout.jpg"), idle_raw, outer_head_mask)

    perch_mask = outer_head_mask.copy()
    perch_mask[455:, :] = 0
    perch_raw, cc_perch = align_euclidean(load_rgb("02_pose_perch.jpg"), idle_raw, perch_mask)

    print(
        f"  [ECC] blink={cc_blink:.5f}, happy={cc_happy:.5f}, starry={cc_starry:.5f}, "
        f"pout={cc_pout:.5f}, perch_head={cc_perch:.5f}"
    )
    assert min(cc_blink, cc_happy, cc_starry, cc_pout, cc_perch) > 0.998, "ECC alignment below 0.998!"

    drag_raw = load_rgb("02_pose_drag.jpg")
    # Align side_peek head (left of raised right hand x<635, y<450) to idle_raw so all eye/mouth layers fit 1:1!
    peek_head_mask = outer_head_mask.copy()
    peek_head_mask[450:, :] = 0
    peek_head_mask[:, 635:] = 0
    side_peek_raw, cc_peek = align_euclidean(load_rgb("02_pose_side_peek.jpg"), idle_raw, peek_head_mask)
    print(f"  [ECC] side_peek_head vs idle = {cc_peek:.5f}")
    assert cc_peek > 0.996, f"side_peek head alignment too low: {cc_peek}"
    sleep_raw = load_rgb("02_pose_sleep.jpg")

    layers_meta = []

    # 1. Extract 5 clean halo-free Chibi pose silhouettes (idle, perch, side_peek all share modular face!)
    idle_clean_rgb, idle_alpha = extract_clean_chibi_fg(idle_raw)
    check_rim_halo("pose_idle_base", idle_clean_rgb, idle_alpha)
    idle_mouthless_rgb = erase_default_mouth_to_skin(idle_clean_rgb)

    perch_clean_rgb, perch_alpha = extract_clean_chibi_fg(perch_raw)
    check_rim_halo("pose_perch_base", perch_clean_rgb, perch_alpha)
    perch_mouthless_rgb = erase_default_mouth_to_skin(perch_clean_rgb)

    drag_clean_rgb, drag_alpha = extract_clean_chibi_fg(drag_raw)
    check_rim_halo("pose_drag", drag_clean_rgb, drag_alpha)

    peek_clean_rgb, peek_alpha = extract_clean_chibi_fg(side_peek_raw)
    check_rim_halo("pose_side_peek_base", peek_clean_rgb, peek_alpha)
    peek_mouthless_rgb = erase_default_mouth_to_skin(peek_clean_rgb, radius_x=33.0, radius_y=24.5, cy=420.0)

    sleep_clean_rgb, sleep_alpha = extract_clean_chibi_fg(sleep_raw)
    check_rim_halo("pose_sleep", sleep_clean_rgb, sleep_alpha)

    save_trimmed_layer(layers_meta, "pose_idle_base", idle_mouthless_rgb, idle_alpha, "pose_base", 10, {"pose": "idle"})
    save_trimmed_layer(layers_meta, "pose_perch_base", perch_mouthless_rgb, perch_alpha, "pose_base", 10, {"pose": "perch", "seatY": 738})
    save_trimmed_layer(layers_meta, "pose_side_peek_base", peek_mouthless_rgb, peek_alpha, "pose_base", 10, {"pose": "side_peek"})
    save_trimmed_layer(layers_meta, "pose_drag", drag_clean_rgb, drag_alpha, "pose_full", 10, {"pose": "drag", "grabPivot": [506, 455]})
    save_trimmed_layer(layers_meta, "pose_sleep", sleep_clean_rgb, sleep_alpha, "pose_full", 10, {"pose": "sleep"})

    # 2. Extract 4 Upper-Face Eye Expression Patches (shared seamlessly by idle & perch!)
    # Smooth rounded mask covering both eyes & brows (x=384..636, y=270..388), strictly above mouth & cheek blush
    eye_patch_pts = [
        (392, 274), (511, 266), (630, 274),
        (638, 330), (632, 382), (576, 389),
        (511, 385), (446, 389), (390, 382), (384, 330),
    ]
    eye_patch_mask = poly_mask((CANVAS_H, CANVAS_W), eye_patch_pts, feather=4.5) * idle_alpha

    for eye_id, plate_rgb in [
        ("eyes_blink", blink_open_raw),
        ("eyes_happy", happy_cat_raw),
        ("eyes_starry", starry_mid_raw),
        ("eyes_halfmoon", halfmoon_pout_raw),
    ]:
        p_clean = fill_transparent_rgb_nearest(plate_rgb.copy(), eye_patch_mask)
        save_trimmed_layer(layers_meta, eye_id, p_clean, eye_patch_mask, "eyes_overlay", 20)

    # 3. Extract 5 Clean Zero-Chin-Halo Mouth Layers (closed, cat, pout, mid, open)
    m_closed_rgb, m_closed_a = extract_mouth_cutout(idle_clean_rgb, idle_mouthless_rgb, keep_single_cc=False, min_diff=9.0, full_diff=36.0)
    m_cat_rgb, m_cat_a = extract_mouth_cutout(happy_cat_raw, idle_mouthless_rgb, keep_single_cc=True, min_diff=9.0, full_diff=36.0)
    m_pout_rgb, m_pout_a = extract_mouth_cutout(halfmoon_pout_raw, idle_mouthless_rgb, keep_single_cc=True, min_diff=9.0, full_diff=36.0)
    m_open_rgb, m_open_a = extract_mouth_cutout(blink_open_raw, idle_mouthless_rgb, keep_single_cc=True, min_diff=11.0, full_diff=38.0)

    # Synthesize crisp 58% vertical-opening intermediate mouth_mid from m_open around upper lip y=402
    M_mid = np.array([[1.0, 0.0, 0.0], [0.0, 0.58, 402.0 * (1.0 - 0.58)]], dtype=np.float32)
    m_mid_rgb = cv2.warpAffine(m_open_rgb, M_mid, (CANVAS_W, CANVAS_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    m_mid_a = cv2.warpAffine(m_open_a, M_mid, (CANVAS_W, CANVAS_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
    m_mid_rgb = fill_transparent_rgb_nearest(m_mid_rgb, m_mid_a)

    # Assert single connected component and strictly 0 pixels near chin (y >= 452)
    for m_name, m_rgb, m_a in [
        ("mouth_closed", m_closed_rgb, m_closed_a),
        ("mouth_cat", m_cat_rgb, m_cat_a),
        ("mouth_pout", m_pout_rgb, m_pout_a),
        ("mouth_mid", m_mid_rgb, m_mid_a),
        ("mouth_open", m_open_rgb, m_open_a),
    ]:
        chin_leak = int(np.sum(m_a[452:, :] > 0.02))
        num_cc, _ = cv2.connectedComponents((m_a > 0.12).astype(np.uint8))
        print(f"  [QA] {m_name:15s} connected_components={num_cc - 1}, chin_leak(y>=452)={chin_leak}")
        assert chin_leak == 0, f"Mouth {m_name} leaked toward chin!"
        if m_name in ("mouth_mid", "mouth_open"):
            assert (num_cc - 1) == 1, f"Mouth {m_name} must be 1 connected component!"
        save_trimmed_layer(layers_meta, m_name, m_rgb, m_a, "mouth", 22)

    # 4. Crisp Anime Blush Lines + Rosy Cheek Glow Decal & Temple Sweatdrop Decal
    blush_canvas = np.zeros((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)
    blush_alpha = np.zeros((CANVAS_H, CANVAS_W), dtype=np.float32)
    yy, xx = np.mgrid[0:CANVAS_H, 0:CANVAS_W]
    for cx, cy in [(420.0, 392.0), (598.0, 392.0)]:
        d = np.sqrt(((xx - cx) / 36.0) ** 2 + ((yy - cy) / 18.0) ** 2)
        glow = np.clip(1.0 - d, 0.0, 1.0) ** 1.5 * 0.36
        blush_alpha = np.maximum(blush_alpha, glow)
    blush_canvas[:, :] = np.array([244, 118, 134], dtype=np.uint8)

    # Add 4 crisp anti-aliased coral //// strokes on each chubby cheek (4x supersampled)
    ss = 4
    stroke_hi = np.zeros((CANVAS_H * ss, CANVAS_W * ss), dtype=np.uint8)
    for cx_base in [404, 582]:
        for i in range(4):
            sx0 = int((cx_base + i * 9.5 + 4.5) * ss)
            sy0 = int(384 * ss)
            sx1 = int((cx_base + i * 9.5) * ss)
            sy1 = int(400 * ss)
            cv2.line(stroke_hi, (sx0, sy0), (sx1, sy1), 255, thickness=int(2.1 * ss), lineType=cv2.LINE_AA)
    stroke_a = cv2.resize(stroke_hi, (CANVAS_W, CANVAS_H), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0 * 0.78
    total_blush_a = np.clip(blush_alpha + stroke_a, 0.0, 1.0) * idle_alpha
    blush_rgb = np.where(stroke_a[:, :, None] > 0.15, np.array([228, 92, 110], dtype=np.uint8), blush_canvas)
    blush_rgb = fill_transparent_rgb_nearest(blush_rgb, total_blush_a)
    save_trimmed_layer(layers_meta, "decal_blush_lines", blush_rgb, total_blush_a, "decal", 24)

    # Temple sweatdrop decal from halfmoon_pout_raw (around x=612..656, y=268..330)
    sweat_zone = (xx >= 610) & (xx <= 660) & (yy >= 266) & (yy <= 332)
    sweat_diff = np.linalg.norm(halfmoon_pout_raw.astype(np.float32) - idle_raw.astype(np.float32), axis=2)
    sweat_a = np.where(sweat_zone, np.clip((sweat_diff - 18.0) / 36.0, 0.0, 1.0), 0.0)
    sweat_a = cv2.GaussianBlur(sweat_a, (3, 3), 0.45) * idle_alpha
    sweat_rgb = fill_transparent_rgb_nearest(halfmoon_pout_raw.copy(), sweat_a)
    save_trimmed_layer(layers_meta, "decal_sweatdrop", sweat_rgb, sweat_a, "decal", 25)

    manifest = {
        "skinId": "sophie_a17_chibi",
        "eraId": "sophie_1_novice",
        "form": "chibi",
        "version": "1B.0",
        "canvasSize": [CANVAS_W, CANVAS_H],
        "anchors": {
            "center": [508, 540],
            "headCenter": [511, 315],
            "neckPivot": [511, 456],
            "feetY": 990,
            "perchSeatY": 738,
            "dragGrabPivot": [508, 452],
            "sidePeekEdgeX": 308,
            "ponytailPivot": [348, 316],
        },
        "hitZones": [
            {"id": "headtop", "label": "Q版头顶头巾（摸头顺毛）", "ellipse": [511, 175, 175, 92]},
            {"id": "face", "label": "Q版软萌小脸（戳脸害羞）", "ellipse": [511, 355, 142, 104]},
            {"id": "ponytail", "label": "Q版侧边小马尾（拨弄发梢）", "ellipse": [282, 375, 86, 95]},
            {"id": "belly", "label": "Q版小肚子束腰（戳肚子躲痒）", "ellipse": [511, 585, 95, 110]},
            {"id": "pouch", "label": "薄荷蝴蝶结炼金小袋（冒星屑）", "ellipse": [511, 715, 215, 88]},
            {"id": "boots", "label": "Q版小短靴（果冻蹦跳）", "ellipse": [511, 905, 130, 92]},
        ],
        "layers": layers_meta,
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"  [OK] Wrote {len(layers_meta)} layers and manifest -> {MANIFEST_PATH}")

    # 5. Render Offline Dark-Background QA Contact Sheet (poses + expressions + 2.4x face zoom)
    def comp_on_dark(layers_to_draw):
        canvas = np.zeros((CANVAS_H, CANVAS_W, 3), dtype=np.float32)
        canvas[:, :] = np.array([21.0, 24.0, 34.0])  # #151822 dark night bg
        for l_id in layers_to_draw:
            meta = next(m for m in layers_meta if m["id"] == l_id)
            x, y, w, h = meta["bbox"]
            rgba = np.array(Image.open(os.path.join(SKIN_DIR, meta["file"])))
            a = rgba[:, :, 3:4].astype(np.float32) / 255.0
            rgb = rgba[:, :, :3].astype(np.float32)
            roi = canvas[y:y + h, x:x + w]
            canvas[y:y + h, x:x + w] = roi * (1.0 - a) + rgb * a
        return np.clip(canvas, 0, 255).astype(np.uint8)

    c_idle_norm = comp_on_dark(["pose_idle_base", "mouth_closed"])
    c_idle_happy = comp_on_dark(["pose_idle_base", "eyes_happy", "mouth_cat", "decal_blush_lines"])
    c_idle_starry = comp_on_dark(["pose_idle_base", "eyes_starry", "mouth_open", "decal_blush_lines"])
    c_idle_mid = comp_on_dark(["pose_idle_base", "eyes_blink", "mouth_mid"])
    c_perch_pout = comp_on_dark(["pose_perch_base", "eyes_halfmoon", "mouth_pout", "decal_sweatdrop"])
    c_drag = comp_on_dark(["pose_drag"])
    c_peek_cat = comp_on_dark(["pose_side_peek_base", "mouth_cat", "decal_blush_lines"])
    c_peek_wave = comp_on_dark(["pose_side_peek_base", "eyes_happy", "mouth_open", "decal_blush_lines"])
    c_sleep = comp_on_dark(["pose_sleep"])

    tiles = [
        ("Idle Normal", c_idle_norm),
        ("Idle Happy Cat", c_idle_happy),
        ("Idle Starry Open", c_idle_starry),
        ("Idle Blink Mid-Mouth", c_idle_mid),
        ("Perch Halfmoon Pout", c_perch_pout),
        ("Drag Flailing", c_drag),
        ("SidePeek Cat", c_peek_cat),
        ("SidePeek Wave", c_peek_wave),
        ("Sleep Book", c_sleep),
    ]
    cell = 420
    grid = np.zeros((cell * 3, cell * 3, 3), dtype=np.uint8)
    for idx, (title, im) in enumerate(tiles):
        r, c = divmod(idx, 3)
        thumb = cv2.resize(im, (cell, cell), interpolation=cv2.INTER_AREA)
        cv2.putText(thumb, title, (14, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (240, 205, 130), 2, cv2.LINE_AA)
        grid[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell] = thumb

    qa_sheet_path = os.path.join(SRC_DIR, "qa_chibi_a17_sheet.jpg")
    cv2.imwrite(qa_sheet_path, cv2.cvtColor(grid, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 93])

    # Face 2.5x closeup QA strip
    face_crops = [
        im[220:490, 340:680]
        for _, im in [
            ("norm", c_idle_norm),
            ("happy", c_idle_happy),
            ("starry", c_idle_starry),
            ("mid", c_idle_mid),
            ("pout", c_perch_pout),
        ]
    ]
    face_strip = np.hstack([cv2.resize(fc, (420, 334), interpolation=cv2.INTER_CUBIC) for fc in face_crops])
    qa_face_path = os.path.join(SRC_DIR, "qa_chibi_face_zoom.jpg")
    cv2.imwrite(qa_face_path, cv2.cvtColor(face_strip, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 94])
    print(f"  [OK] QA sheets saved -> {qa_sheet_path} & {qa_face_path}")


if __name__ == "__main__":
    main()
