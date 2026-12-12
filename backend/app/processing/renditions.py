"""Pillow renditions: crop, thumbnail, annotation, contact sheet, timeline."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.core.config import get_settings

settings = get_settings()


def load_font(size: int = 24) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ):
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def render_derived_images(
    middle_frame: Path,
    frame_paths: list[Path],
    timestamps: list[float],
    work: Path,
) -> dict[str, Any]:
    image = Image.open(middle_frame).convert("RGB")
    width, height = image.size
    crop_width = max(1, int(width * 0.72))
    crop_height = max(1, int(height * 0.72))
    left = max(0, (width - crop_width) // 2)
    top = max(0, (height - crop_height) // 2)
    box = (left, top, left + crop_width, top + crop_height)

    crop_path = work / "center-crop.jpg"
    crop = image.crop(box)
    crop.save(crop_path, quality=92)

    thumbnail_path = work / "thumbnail.webp"
    thumb = ImageOps.fit(
        crop,
        (settings.processing_thumbnail_width, settings.processing_thumbnail_height),
        method=Image.Resampling.LANCZOS,
    )
    thumb.save(thumbnail_path, "WEBP", quality=84, method=6)

    annotated_path = work / "annotated-frame.jpg"
    annotated = image.copy()
    draw = ImageDraw.Draw(annotated)
    line_width = max(3, width // 240)
    draw.rectangle(box, outline=(255, 76, 76), width=line_width)
    label = "Auto preview crop"
    font = load_font(max(16, width // 48))
    text_box = draw.textbbox((0, 0), label, font=font)
    label_height = text_box[3] - text_box[1] + 14
    draw.rectangle((left, max(0, top - label_height), left + text_box[2] + 20, top), fill=(12, 18, 32))
    draw.text((left + 10, max(2, top - label_height + 7)), label, fill=(255, 255, 255), font=font)
    annotated.save(annotated_path, quality=90)

    sheet_path = work / "contact-sheet.jpg"
    thumbs: list[Image.Image] = []
    cell_w, cell_h = 420, 250
    for frame_path, timestamp in zip(frame_paths, timestamps, strict=True):
        frame = Image.open(frame_path).convert("RGB")
        frame = ImageOps.fit(frame, (cell_w, cell_h - 36), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (cell_w, cell_h), (15, 23, 42))
        canvas.paste(frame, (0, 0))
        ImageDraw.Draw(canvas).text(
            (12, cell_h - 29),
            f"t = {timestamp:.2f}s",
            fill=(230, 238, 250),
            font=load_font(18),
        )
        thumbs.append(canvas)
    columns = 2
    rows = math.ceil(len(thumbs) / columns)
    sheet = Image.new("RGB", (columns * cell_w, rows * cell_h), (8, 13, 24))
    for index, thumb_item in enumerate(thumbs):
        sheet.paste(thumb_item, ((index % columns) * cell_w, (index // columns) * cell_h))
    sheet.save(sheet_path, quality=88)

    return {
        "crop": crop_path,
        "thumbnail": thumbnail_path,
        "annotated": annotated_path,
        "contact_sheet": sheet_path,
        "crop_box": box,
    }


def render_timeline(
    destination: Path,
    duration: float,
    timestamps: list[float],
    derived_count: int,
) -> None:
    width, height = 1200, 300
    image = Image.new("RGB", (width, height), (8, 13, 24))
    draw = ImageDraw.Draw(image)
    title_font = load_font(30)
    body_font = load_font(20)
    draw.text((48, 30), "Media derivation timeline", fill=(244, 247, 255), font=title_font)
    draw.text(
        (48, 78),
        f"{duration:.2f}s source · {derived_count} derived assets",
        fill=(155, 170, 200),
        font=body_font,
    )
    line_y = 190
    left, right = 70, width - 70
    draw.line((left, line_y, right, line_y), fill=(79, 112, 255), width=8)
    effective_duration = max(duration, 1.0)
    for index, timestamp in enumerate(timestamps, start=1):
        x = int(left + (timestamp / effective_duration) * (right - left))
        draw.ellipse((x - 12, line_y - 12, x + 12, line_y + 12), fill=(93, 223, 179))
        draw.text((x - 35, line_y + 28), f"F{index}", fill=(226, 235, 250), font=body_font)
        draw.text((x - 40, line_y - 52), f"{timestamp:.1f}s", fill=(155, 170, 200), font=body_font)
    image.save(destination, "PNG")

