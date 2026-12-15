#!/usr/bin/env python3
"""Suppress bottom-type halftone fills in a DNR survey-sheet overlay.

The 1949 Upper Crooked sheet shades marl/peat bottom with dense halftone
that the alpha-ink warp turned into solid black blobs covering the deep
basins (contours inside them were invisible). This pass scales alpha down
where local ink density is high (solid fill -> light tint) and leaves
sparse ink (contour/shoreline lines, soundings, text) at full strength.
Run ONCE per freshly georeferenced overlay; re-running suppresses further.
Usage: clean_sheet_overlay.py overlay.png [more.png ...]
"""
import sys
import cv2
import numpy as np

for path in sys.argv[1:]:
    im = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if im is None or im.shape[2] != 4:
        raise SystemExit(f"{path}: not an RGBA PNG")
    alpha = im[:, :, 3].astype(np.float32) / 255.0
    ink = (alpha > 0.27).astype(np.float32)
    density = cv2.blur(ink, (31, 31))
    factor = np.clip(1.15 - 1.55 * density, 0.16, 1.0)
    new = (alpha * factor * 255).astype(np.uint8)
    print(f"{path}: mean alpha {alpha.mean():.3f} -> {new.mean()/255:.3f}, "
          f"strong-ink fraction {(new > 70).mean():.3f}")
    im[:, :, 3] = new
    cv2.imwrite(path, im)
