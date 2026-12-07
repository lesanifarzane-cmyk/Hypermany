"""Immutable raster contract for VIVA chart branding.

The small header mark has one production path only:

    @4x RGBA -> one LANCZOS resize to final pixels -> white composite -> RGB

Callers must place the returned pixels in an equally sized output-pixel axes
with ``interpolation='none'``.  This module adds no frame, padding or second
resize; the alpha-bounds crop is geometric removal of transparent source margin
(and is a no-op for the current edge-to-edge @4x asset).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np


HEADER_LOGO_HEIGHT_PX = 64


@lru_cache(maxsize=16)
def opaque_header_logo_rgb(source_path: str,
                           target_height_px: int = HEADER_LOGO_HEIGHT_PX) -> np.ndarray:
    """Return the final opaque RGB header mark under the one-resize contract."""
    from PIL import Image

    path = Path(source_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    height = max(8, int(round(target_height_px)))
    source = Image.open(path).convert("RGBA")
    alpha_bounds = source.getchannel("A").getbbox()
    if alpha_bounds:
        source = source.crop(alpha_bounds)
    width = max(1, int(round(source.width * height / max(1, source.height))))
    resampling = getattr(Image, "Resampling", Image)
    resized = source.resize((width, height), resampling.LANCZOS)
    white = Image.new("RGBA", resized.size, (255, 255, 255, 255))
    white.alpha_composite(resized)
    return np.asarray(white.convert("RGB"), dtype=np.uint8)
