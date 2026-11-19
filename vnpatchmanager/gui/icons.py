"""Small monochrome icons drawn with Pillow so the Deck and the desktop match."""

import math
from typing import Dict, Tuple

from PIL import Image, ImageDraw
import customtkinter as ctk

_pil_cache: Dict[Tuple[str, int], Image.Image] = {}
_INK = (248, 250, 252, 255)


def icon(name: str, size: int = 20) -> ctk.CTkImage:
    """Return a CTkImage for the current Tk interpreter. PIL bitmaps are cached."""
    key = (name, size)
    image = _pil_cache.get(key)
    if image is None:
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        _draw(ImageDraw.Draw(image), name, size)
        _pil_cache[key] = image
    return ctk.CTkImage(light_image=image, dark_image=image, size=(size, size))


def _draw(draw: ImageDraw.ImageDraw, name: str, size: int) -> None:
    ink = _INK
    stroke = max(2, size // 10)
    pad = size * 0.18
    if name == "search":
        radius = size * 0.28
        draw.ellipse((pad, pad, pad + radius * 2, pad + radius * 2), outline=ink, width=stroke)
        draw.line((pad + radius * 1.7, pad + radius * 1.7, size - pad, size - pad), fill=ink, width=stroke)
    elif name == "scan":
        draw.arc((pad, pad, size - pad, size - pad), start=40, end=320, fill=ink, width=stroke)
        draw.polygon(
            [(size - pad, pad), (size - pad - size * 0.22, pad + size * 0.02), (size - pad, pad + size * 0.24)],
            fill=ink,
        )
    elif name == "plus":
        mid = size / 2
        draw.line((pad, mid, size - pad, mid), fill=ink, width=stroke)
        draw.line((mid, pad, mid, size - pad), fill=ink, width=stroke)
    elif name == "gear":
        mid = size / 2
        ring = size * 0.26
        hole = size * 0.10
        tip = size * 0.46
        half = max(size * 0.07, 1.4)
        for step in range(8):
            angle = math.radians(step * 45)
            ca, sa = math.cos(angle), math.sin(angle)
            px, py = -sa, ca
            base = ring * 0.92
            draw.polygon(
                [
                    (mid + ca * base + px * half, mid + sa * base + py * half),
                    (mid + ca * tip + px * half * 0.72, mid + sa * tip + py * half * 0.72),
                    (mid + ca * tip - px * half * 0.72, mid + sa * tip - py * half * 0.72),
                    (mid + ca * base - px * half, mid + sa * base - py * half),
                ],
                fill=ink,
            )
        draw.ellipse((mid - ring, mid - ring, mid + ring, mid + ring), outline=ink, width=stroke)
        draw.ellipse((mid - hole, mid - hole, mid + hole, mid + hole), outline=ink, width=stroke)
    elif name == "back":
        mid = size / 2
        draw.line((size * 0.62, pad, size * 0.32, mid), fill=ink, width=stroke)
        draw.line((size * 0.32, mid, size * 0.62, size - pad), fill=ink, width=stroke)
    elif name == "close":
        draw.line((pad, pad, size - pad, size - pad), fill=ink, width=stroke)
        draw.line((size - pad, pad, pad, size - pad), fill=ink, width=stroke)
    elif name == "grid":
        gap = size * 0.14
        cell = (size - pad * 2 - gap) / 2
        for row in (0, 1):
            for col in (0, 1):
                x0 = pad + col * (cell + gap)
                y0 = pad + row * (cell + gap)
                draw.rectangle((x0, y0, x0 + cell, y0 + cell), outline=ink, width=stroke)
    elif name == "list":
        for step in (0.28, 0.5, 0.72):
            y = size * step
            draw.line((pad, y, size - pad, y), fill=ink, width=stroke)
    elif name == "chevron":
        mid = size / 2
        draw.line((pad, size * 0.38, mid, size * 0.62), fill=ink, width=stroke)
        draw.line((mid, size * 0.62, size - pad, size * 0.38), fill=ink, width=stroke)
    else:
        draw.ellipse((pad, pad, size - pad, size - pad), outline=ink, width=stroke)
