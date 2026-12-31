import os
import cv2
import numpy as np
from PIL import Image, ImageDraw

WORKSPACE = r"e:\Sophie Neuenmuller"
SRC_PATH = os.path.join(WORKSPACE, "2d_portraits", "Sophie_A17_SQ.png")
TMP_DIR = os.path.join(WORKSPACE, "build_tmp")
os.makedirs(TMP_DIR, exist_ok=True)


def clean_white_halo(rgba: np.ndarray) -> np.ndarray:
    """
    Remove white paper background matting halo from Sophie_A17_SQ.png while
    preserving NOCO's dark line-art and fine hair strands.
    """
    out = rgba.astype(np.float32).copy()
    rgb = out[:, :, :3]
    alpha = out[:, :, 3] / 255.0

    # 1. Estimate distance from transparent background (alpha < 0.08)
    fg_mask = (alpha >= 0.08).astype(np.uint8)
    # Remove tiny isolated 1-2px dust islands outside character
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
    clean_fg = np.zeros_like(fg_mask)
    for lbl in range(1, num_labels):
        if stats[lbl, cv2.CC_STAT_AREA] >= 25:
            clean_fg[labels == lbl] = 1

    dist_inside = cv2.distanceTransform(clean_fg, cv2.DIST_L2, 5)

    # 2. Identify white-contaminated rim pixels (within 3.2px of outer boundary)
    # Many rim pixels have alpha=1.0 but RGB ~ [248, 246, 246] from white background magic-wand cut.
    brightness = rgb.min(axis=2)  # high min(R,G,B) means near-white/neutral bright
    saturation = rgb.max(axis=2) - rgb.min(axis=2)

    # Propagate interior clean colors outward by 4px using morphological erosion of RGB
    # (since NOCO's outer contour lines are dark/colored just 1-2px inside the white halo)
    kernel3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    eroded_rgb_1 = cv2.erode(rgb, kernel3, iterations=1)
    eroded_rgb_2 = cv2.erode(rgb, kernel3, iterations=2)

    # On outer 3.0px band, compute how much 'white background [250,248,248]' leaked into pixel
    rim_band = (clean_fg > 0) & (dist_inside <= 3.2)
    # Compare pixel brightness against interior 2px eroded neighbor
    interior_bright = eroded_rgb_2.mean(axis=2)
    cur_bright = rgb.mean(axis=2)

    # White contamination score: bright neutral pixel on the very rim whose interior neighbor is noticeably darker
    white_excess = np.clip((brightness - 205.0) / 45.0, 0.0, 1.0) * np.clip((35.0 - saturation) / 35.0, 0.0, 1.0)
    # Protect regions where the interior itself is genuinely bright cream/white (e.g. headscarf highlight or white sleeve)
    interior_is_dark_edge = np.clip((232.0 - interior_bright) / 45.0, 0.15, 1.0)
    halo_strength = np.where(rim_band, white_excess * interior_is_dark_edge, 0.0)

    # Softly pull alpha down on pure-white outer 1.8px fringe & replace RGB with clean interior line color
    outer_fringe = (clean_fg > 0) & (dist_inside <= 2.2)
    alpha_cut = np.where(outer_fringe, halo_strength * np.clip((2.3 - dist_inside) / 1.8, 0.0, 1.0), 0.0)
    new_alpha = alpha * clean_fg * (1.0 - 0.92 * alpha_cut)

    # Smooth staircase jaggedness on alpha contour slightly while keeping interior 100% opaque
    blurred_alpha = cv2.GaussianBlur(new_alpha, (3, 3), 0.65)
    new_alpha = np.where(dist_inside <= 2.0, blurred_alpha, new_alpha)
    new_alpha = np.clip((new_alpha - 0.06) / 0.94, 0.0, 1.0)

    # Color decontamination on rim band (blend toward interior clean color so semi-transparent edges don't glow white)
    decontam_weight = np.where(dist_inside <= 3.5, np.clip(halo_strength * 1.15 + np.clip(1.6 - dist_inside, 0.0, 1.0) * 0.55, 0.0, 1.0), 0.0)
    ref_rgb = np.where(dist_inside[:, :, None] <= 1.8, eroded_rgb_2, eroded_rgb_1)
    clean_rgb = rgb * (1.0 - decontam_weight[:, :, None]) + ref_rgb * decontam_weight[:, :, None]

    out[:, :, :3] = np.clip(clean_rgb, 0, 255)
    out[:, :, 3] = np.clip(new_alpha * 255.0, 0, 255)
    return out.astype(np.uint8)


def main():
    im = Image.open(SRC_PATH).convert("RGBA")
    arr = np.array(im)
    cleaned_arr = clean_white_halo(arr)
    cleaned_im = Image.fromarray(cleaned_arr)
    cleaned_path = os.path.join(TMP_DIR, "cleaned_base.png")
    cleaned_im.save(cleaned_path)

    # Check rim stats after cleaning
    a = cleaned_arr[:, :, 3]
    mask = (a > 20).astype(np.uint8)
    eroded = cv2.erode(mask, np.ones((3, 3), np.uint8), iterations=1)
    rim = (mask > 0) & (eroded == 0)
    rim_rgb = cleaned_arr[rim][:, :3]
    print("After clean - Rim mean RGB:", rim_rgb.mean(axis=0), "Rim bright (>235) ratio:", np.mean(np.all(rim_rgb > 235, axis=1)))

    # 1. Save side-by-side edge comparison crop on dark slate background
    comp = Image.new("RGBA", (1200, 600), (22, 24, 31, 255))
    # Crop around hair strands + headscarf ear (x: 40..640, y: 120..720)
    c_raw = Image.new("RGBA", (600, 600), (22, 24, 31, 255))
    c_raw.alpha_composite(im.crop((40, 120, 640, 720)))
    c_cln = Image.new("RGBA", (600, 600), (22, 24, 31, 255))
    c_cln.alpha_composite(cleaned_im.crop((40, 120, 640, 720)))
    comp.paste(c_raw, (0, 0))
    comp.paste(c_cln, (600, 0))
    d_comp = ImageDraw.Draw(comp)
    d_comp.line([(600, 0), (600, 600)], fill=(255, 200, 80, 200), width=2)
    d_comp.text((16, 14), "BEFORE (Raw Wiki PNG on Dark BG)", fill=(255, 120, 120, 255))
    d_comp.text((616, 14), "AFTER (Halo Cleaned on Dark BG)", fill=(120, 255, 160, 255))
    comp.save(os.path.join(TMP_DIR, "compare_halo_clean.png"))

    # 2. Full dark grid
    w, h = cleaned_im.size
    bg = Image.new("RGBA", (w, h), (22, 24, 31, 255))
    bg.alpha_composite(cleaned_im)
    draw = ImageDraw.Draw(bg)
    for x in range(0, w, 100):
        draw.line([(x, 0), (x, h)], fill=(0, 255, 180, 85), width=1)
        draw.text((x + 3, 4), str(x), fill=(0, 255, 180, 255))
    for y in range(0, h, 100):
        draw.line([(0, y), (w, y)], fill=(0, 255, 180, 85), width=1)
        draw.text((4, y + 3), str(y), fill=(0, 255, 180, 255))
    bg.save(os.path.join(TMP_DIR, "grid_full_dark.png"))

    # 3. Zoomed face grid (x: 420..1060, y: 300..900) with 25px fine grid
    x0, y0, x1, y1 = 420, 300, 1060, 900
    fc = Image.new("RGBA", (x1 - x0, y1 - y0), (22, 24, 31, 255))
    fc.alpha_composite(cleaned_im.crop((x0, y0, x1, y1)))
    fdraw = ImageDraw.Draw(fc)
    for x in range(x0, x1, 25):
        lx = x - x0
        is_major = (x % 50 == 0)
        col = (255, 225, 0, 130 if is_major else 55)
        fdraw.line([(lx, 0), (lx, y1 - y0)], fill=col, width=1)
        if is_major:
            fdraw.text((lx + 2, 2), str(x), fill=(255, 225, 0, 255))
            fdraw.text((lx + 2, y1 - y0 - 14), str(x), fill=(255, 225, 0, 255))
    for y in range(y0, y1, 25):
        ly = y - y0
        is_major = (y % 50 == 0)
        col = (255, 225, 0, 130 if is_major else 55)
        fdraw.line([(0, ly), (x1 - x0, ly)], fill=col, width=1)
        if is_major:
            fdraw.text((2, ly + 2), str(y), fill=(255, 225, 0, 255))
    fc.save(os.path.join(TMP_DIR, "grid_face.png"))
    print("All diagnostic images saved to", TMP_DIR)


if __name__ == "__main__":
    main()
