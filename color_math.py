"""Stage 1: Pure HSV colour space, sinusoidal breathing, and luminance math.

Zero hardware dependencies — completely unit-testable offline.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass
import math
import re

# Rec. 709 perceived luminance weights (human eye sensitivity: green >> red > blue).
REC709_R = 0.2126
REC709_G = 0.7152
REC709_B = 0.0722

DEFAULT_LUMINANCE_CAP = 0.75
_HEX_RE = re.compile(r"^[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class RGB:
    """8-bit RGB colour triple (each channel 0..255)."""

    r: int
    g: int
    b: int

    def __post_init__(self) -> None:
        for name, val in (("r", self.r), ("g", self.g), ("b", self.b)):
            if not isinstance(val, int) or isinstance(val, bool):
                raise TypeError(f"{name} must be int, got {type(val).__name__}")
            if not (0 <= val <= 255):
                raise ValueError(f"{name} must be in 0..255, got {val}")

    def to_hex(self) -> str:
        return f"#{self.r:02X}{self.g:02X}{self.b:02X}"

    def to_tuple(self) -> tuple[int, int, int]:
        return (self.r, self.g, self.b)

    @classmethod
    def from_hex(cls, value: str) -> RGB:
        """Parse '#RRGGBB', 'RRGGBB', '0xRRGGBB', or shorthand '#RGB'."""
        s = value.strip()
        if s.startswith("#"):
            s = s[1:]
        elif s.lower().startswith("0x"):
            s = s[2:]
        if len(s) == 3 and all(c in "0123456789abcdefABCDEF" for c in s):
            s = "".join(c * 2 for c in s)
        if not _HEX_RE.match(s):
            raise ValueError(f"Invalid hex colour '{value}' (expected #RRGGBB)")
        return cls(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def breathing_wave(phase: float) -> float:
    """Smooth sinusoidal breathing wave in [0.0, 1.0] for normalized phase in [0, 1).

    Equivalent to:
        brightness = (1 - cos(2 * pi * t / period)) / 2
    where phase = (t / period) mod 1.0.
    Starts at 0.0 (phase=0.0), peaks at 1.0 (phase=0.5), returns to 0.0 (phase=1.0).
    """
    return 0.5 * (1.0 - math.cos(2.0 * math.pi * (phase % 1.0)))


def breathing_brightness(
    phase: float,
    min_brightness: float = 0.03,
    max_brightness: float = 1.0,
) -> float:
    """Map the sinusoidal breathing wave into [min_brightness, max_brightness]."""
    lo = clamp01(min_brightness)
    hi = clamp01(max_brightness)
    if lo > hi:
        lo = hi
    wave = breathing_wave(phase)
    return lo + (hi - lo) * wave


def apply_luminance_balance(
    rf: float,
    gf: float,
    bf: float,
    cap: float = DEFAULT_LUMINANCE_CAP,
) -> tuple[float, float, float]:
    """Scale down overly bright hues (e.g. yellow/cyan/green) using Rec. 709 luminance.

    Scaling all three channels by the same factor preserves hue angle while
    preventing perceived brightness jumps around the rainbow wheel.
    """
    if cap <= 0.0:
        return (rf, gf, bf)
    lum = REC709_R * rf + REC709_G * gf + REC709_B * bf
    if lum > cap:
        scale = cap / lum
        return (rf * scale, gf * scale, bf * scale)
    return (rf, gf, bf)


def hsv_to_rgb_balanced(
    hue_norm: float,
    saturation: float = 1.0,
    value: float = 1.0,
    luminance_balance: bool = True,
    luminance_cap: float = DEFAULT_LUMINANCE_CAP,
) -> RGB:
    """Convert normalized HSV (each 0..1) into an 8-bit RGB colour.

    Luminance balancing is applied at unit value BEFORE multiplying by `value`
    so the breathing envelope stays smooth and proportional for every hue.
    """
    h = hue_norm % 1.0
    s = clamp01(saturation)
    v = clamp01(value)
    rf, gf, bf = colorsys.hsv_to_rgb(h, s, 1.0)
    if luminance_balance:
        rf, gf, bf = apply_luminance_balance(rf, gf, bf, cap=luminance_cap)
    r = max(0, min(255, int(round(rf * v * 255.0))))
    g = max(0, min(255, int(round(gf * v * 255.0))))
    b = max(0, min(255, int(round(bf * v * 255.0))))
    return RGB(r, g, b)


def lerp_rgb(a: RGB, b: RGB, k: float) -> RGB:
    """Linearly interpolate between two RGB colours for k in [0.0, 1.0]."""
    t = clamp01(k)
    return RGB(
        max(0, min(255, int(round(a.r + (b.r - a.r) * t)))),
        max(0, min(255, int(round(a.g + (b.g - a.g) * t)))),
        max(0, min(255, int(round(a.b + (b.b - a.b) * t)))),
    )


def scale_rgb(color: RGB, factor: float) -> RGB:
    """Scale an RGB colour by a scalar brightness factor in [0.0, 1.0]."""
    v = clamp01(factor)
    return RGB(
        max(0, min(255, int(round(color.r * v)))),
        max(0, min(255, int(round(color.g * v)))),
        max(0, min(255, int(round(color.b * v)))),
    )


def ease_in_out_cosine(k: float) -> float:
    """Smooth zero-derivative ease in/out curve on [0, 1]."""
    t = clamp01(k)
    return 0.5 * (1.0 - math.cos(math.pi * t))
