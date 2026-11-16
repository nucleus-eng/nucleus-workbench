"""Crop a rectangular field of view out of an OME-Zarr / OME-NGFF image,
apply given per-channel colors and contrast, draw a scale bar, and save a
PNG.

Prototyped here for Analyze's "export this region" action, run with
.venv-cdk's own interpreter (needs zarr, numpy, pillow, requests, all
already part of nucleus-cdk's own dependency set). Written to take no
nucleus-workbench-specific state, only plain values a caller already has, so
it can move into cdk.analysis.cell later with little more than a change of
import path: see VIZARR-SCOPE.md for why it stays here for now.

Adapted from nucleus-eng/devstudio-board's own
devnotes/devnote-20261011-ph-sensor-in-solution/general/render-microscopy-fovs.py,
which crops one well from a Vizarr/Viv viewer's own `target`/`zoom`, and
pools a computed contrast stretch across several wells for comparability.
This version takes an explicit bounding box instead, from an actual dragged
selection, and takes colors and contrast as given rather than computing
them, since Analyze already has them from the scientist's own live viewer.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import requests
import zarr
from PIL import Image, ImageDraw, ImageFont

_SESSION = requests.Session()
# Confirmed against a real store: a plain request with no User-Agent gets a
# 403, the same finding devstudio-board's own script already recorded.
_SESSION.headers["User-Agent"] = "Mozilla/5.0"

_SCALE_BAR_CHOICES_UM = (1, 2, 5, 10, 25, 50, 100, 200, 250, 500, 1000, 2000)
# Caps output size and render time. A crop wider than this downsamples by
# picking a coarser pyramid level first, rather than reading full resolution
# and shrinking afterward; matches devstudio-board's own OUT_PX default.
MAX_OUTPUT_PX = 1080
# Floors for a small crop: below MIN_OUTPUT_PX the image is enlarged so its
# scale bar and label stay readable, and no text is drawn smaller than
# MIN_FONT_PX.
MIN_OUTPUT_PX = 600
MIN_FONT_PX = 14

class CropError(ValueError):
    """A bad bbox, or an image_url that is not a single OME-NGFF image node
    (a plate's own root, say). Raised instead of letting zarr's or numpy's
    own error surface, so a caller can show a scientist a plain sentence.
    """


def _store_metadata(image_url: str) -> dict[str, Any]:
    response = _SESSION.get(f"{image_url}/zarr.json", timeout=30)
    response.raise_for_status()
    attrs = response.json().get("attributes", {})
    ome = attrs.get("ome", attrs)  # OME-NGFF 0.5 nests under "ome"; 0.4 does not.
    if "multiscales" not in ome:
        raise CropError(
            f"{image_url} has no multiscales block. This looks like a plate's own "
            "root, or some other non-image node, not a single well's own image path."
        )
    return ome


def _pick_level(scales: dict[str, float], crop_px: int) -> str:
    """The coarsest pyramid level that still has at least MAX_OUTPUT_PX
    samples across the crop, so the output downsamples rather than
    upscales -- the same choice devstudio-board's own render script makes.
    """
    base = scales["s0"]
    usable = [
        level
        for level in sorted(scales, key=lambda p: scales[p])
        if crop_px / (scales[level] / base) >= MAX_OUTPUT_PX
    ]
    return usable[-1] if usable else "s0"


def render_fov_crop(
    image_url: str,
    bbox: tuple[int, int, int, int],
    colors: list[str],
    contrast_limits: list[tuple[float, float]],
    output_path: str | Path,
    label: str | None = None,
    timepoint: int = 0,
    z_index: int = 0,
) -> dict[str, Any]:
    """Crop (x0, y0, x1, y1) out of `image_url`, an OME-Zarr image node such
    as one well's own `.../D/5/0`, never a plate's own root. The box is in
    that image's own full-resolution (s0) pixel coordinates, the same
    coordinate space vizarr's own `target` uses. One color and one
    (low, high) contrast pair per channel, in the store's own channel
    order. `timepoint` and `z_index` default to the first of each, since
    nothing here reads a live viewer's own slider positions yet.

    Assumes a (t, c, z, y, x) axis order, the OME-NGFF convention this
    project's own stores use. Writes a PNG to `output_path` and returns the
    render parameters actually used, for a caller to save alongside it, for
    exactly reproducing this same image later.
    """
    x0, y0, x1, y1 = bbox
    crop_w, crop_h = x1 - x0, y1 - y0
    if crop_w <= 0 or crop_h <= 0:
        raise CropError(f"bbox must have a positive width and height, got {bbox}")

    ome = _store_metadata(image_url)
    channel_labels = [c["label"] for c in ome["omero"]["channels"]]
    if len(colors) != len(channel_labels) or len(contrast_limits) != len(channel_labels):
        raise CropError(
            f"{image_url} has {len(channel_labels)} channels "
            f"({', '.join(channel_labels)}), but {len(colors)} colors and "
            f"{len(contrast_limits)} contrast pairs were given."
        )
    scales = {
        dataset["path"]: dataset["coordinateTransformations"][0]["scale"][-1]
        for dataset in ome["multiscales"][0]["datasets"]
    }
    base_scale = scales["s0"]

    level = _pick_level(scales, max(crop_w, crop_h))
    factor = scales[level] / base_scale
    level_x0, level_y0 = int(round(x0 / factor)), int(round(y0 / factor))
    level_x1, level_y1 = int(round(x1 / factor)), int(round(y1 / factor))

    array = zarr.open(f"{image_url}/{level}", mode="r")
    try:
        crop = np.asarray(
            array[timepoint, :, z_index, level_y0:level_y1, level_x0:level_x1]
        ).astype(np.float32)
    except IndexError as err:
        raise CropError(f"bbox {bbox} falls outside {image_url}'s own extent") from err

    rgb = np.zeros(crop.shape[1:] + (3,), np.float32)
    for channel_index in range(crop.shape[0]):
        low, high = contrast_limits[channel_index]
        color_hex = colors[channel_index].lstrip("#")
        color_rgb = np.array(
            [int(color_hex[i : i + 2], 16) for i in (0, 2, 4)], np.float32
        ) / 255
        normalized = np.clip((crop[channel_index] - low) / max(high - low, 1), 0, 1)
        rgb += normalized[..., None] * color_rgb

    image = Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8))
    # _pick_level only avoids reading MORE resolution than needed; the crop
    # at that level can still land above MAX_OUTPUT_PX (a 2048-level gap
    # between pyramid levels is common), confirmed live: an uncapped 3000x3000
    # crop saved as a 13.8 MB PNG, far too large for a gallery thumbnail.
    if max(image.size) > MAX_OUTPUT_PX:
        scale_down = MAX_OUTPUT_PX / max(image.size)
        new_size = (round(image.width * scale_down), round(image.height * scale_down))
        image = image.resize(new_size, Image.LANCZOS)
    # The reverse for a small crop: a region only ~100 px across would carry a
    # scale bar and label too small to read, so it is enlarged first.
    if max(image.size) < MIN_OUTPUT_PX:
        scale_up = MIN_OUTPUT_PX / max(image.size)
        new_size = (round(image.width * scale_up), round(image.height * scale_up))
        image = image.resize(new_size, Image.BICUBIC)
    um_per_output_px = (crop_w * base_scale) / image.width
    bar_um = _draw_scale_bar(image, um_per_output_px)
    if label:
        _draw_label(image, label)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path)

    return {
        "image_url": image_url,
        "bbox": [x0, y0, x1, y1],
        "timepoint": timepoint,
        "z_index": z_index,
        "pyramid_level": level,
        "channels": channel_labels,
        "colors": colors,
        "contrast_limits": [list(pair) for pair in contrast_limits],
        "um_per_output_px": um_per_output_px,
        "scale_bar_um": bar_um,
        "output_size": list(image.size),
    }


def _font(height_px: int) -> ImageFont.ImageFont:
    # A small crop makes a tiny font size, and FreeType rejects the tiniest
    # ones outright ("division by zero" in getbbox), so there is a floor.
    height_px = max(height_px, MIN_FONT_PX)
    try:
        return ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", height_px)
    except OSError:
        return ImageFont.load_default()


def _draw_scale_bar(image: Image.Image, um_per_px: float) -> float:
    width, height = image.size
    draw = ImageDraw.Draw(image)
    bar_um = min(_SCALE_BAR_CHOICES_UM, key=lambda v: abs(v - width * um_per_px / 5))
    bar_px = int(round(bar_um / um_per_px))
    margin = max(4, int(width * 0.04))
    bar_height = max(3, int(height * 0.01))
    font = _font(int(height * 0.045))
    draw.rectangle(
        [width - margin - bar_px, height - margin - bar_height, width - margin, height - margin],
        fill=(255, 255, 255),
    )
    text = f"{bar_um} µm"
    box = draw.textbbox((0, 0), text, font=font)
    draw.text(
        (
            width - margin - (box[2] - box[0]),
            height - margin - bar_height - (box[3] - box[1]) - int(height * 0.02),
        ),
        text,
        fill=(255, 255, 255),
        font=font,
    )
    return bar_um


def _draw_label(image: Image.Image, label: str) -> None:
    width, height = image.size
    margin = max(4, int(width * 0.04))
    ImageDraw.Draw(image).text((margin, margin), label, fill=(255, 255, 255), font=_font(int(height * 0.045)))
