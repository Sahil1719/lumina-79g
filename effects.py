"""Stage 2: Single-clock animation engine with phase accumulators.

Supports five lighting modes:
  1. Rainbow Breathing        (default — smooth HSV rainbow + sinusoidal breath)
  2. Single Colour Breathing  (user RGB + sinusoidal breath)
  3. Static Colour            (constant user RGB scaled by max brightness)
  4. Smooth Rainbow           (continuous HSV 0..360 sweep at max brightness)
  5. Colour Cycle             (smooth eased transitions through spectrum stops)

Using incremental phase accumulators (digital NCO / DDS pattern) ensures that
changing breathing speed or colour transition speed live NEVER causes a jump in
brightness or hue.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from color_math import (
    DEFAULT_LUMINANCE_CAP,
    RGB,
    breathing_brightness,
    breathing_wave,
    clamp01,
    ease_in_out_cosine,
    hsv_to_rgb_balanced,
    lerp_rgb,
    scale_rgb,
)


class Mode(str, Enum):
    RAINBOW_BREATHING = "Rainbow Breathing"
    SINGLE_BREATHING = "Single Colour Breathing"
    STATIC = "Static Colour"
    SMOOTH_RAINBOW = "Smooth Rainbow"
    COLOUR_CYCLE = "Colour Cycle"


# Vivid spectrum stops for Colour Cycle mode:
# Red -> Orange -> Yellow -> Green -> Cyan -> Blue -> Purple -> Magenta (-> Red)
SPECTRUM_STOPS: tuple[tuple[str, RGB], ...] = (
    ("Red", RGB(255, 0, 0)),
    ("Orange", RGB(255, 110, 0)),
    ("Yellow", RGB(255, 220, 0)),
    ("Green", RGB(0, 255, 0)),
    ("Cyan", RGB(0, 255, 255)),
    ("Blue", RGB(0, 0, 255)),
    ("Purple", RGB(140, 0, 255)),
    ("Magenta", RGB(255, 0, 170)),
)


@dataclass(frozen=True)
class EffectParams:
    """Thread-safe immutable snapshot of user animation controls."""

    mode: Mode = Mode.SMOOTH_RAINBOW
    base_color: RGB = RGB(255, 0, 0)
    breath_period_s: float = 8.0       # Full inhale + exhale cycle duration (s)
    color_period_s: float = 24.0       # Full 360° rainbow / cycle duration (s)
    min_brightness: float = 0.03       # Floor prevents harsh cutoff near zero
    max_brightness: float = 0.73       # Peak brightness scalar (0..1)
    saturation: float = 1.00           # HSV saturation (0..1)
    luminance_balance: bool = True     # Rec. 709 perceived brightness balancing
    luminance_cap: float = DEFAULT_LUMINANCE_CAP

    def sanitized(self) -> EffectParams:
        lo = clamp01(self.min_brightness)
        hi = clamp01(self.max_brightness)
        if hi < 0.05:
            hi = 0.05
        if lo > hi:
            lo = hi
        return EffectParams(
            mode=self.mode if isinstance(self.mode, Mode) else Mode(self.mode),
            base_color=self.base_color,
            breath_period_s=max(1.0, min(float(self.breath_period_s), 20.0)),
            color_period_s=max(2.0, min(float(self.color_period_s), 120.0)),
            min_brightness=lo,
            max_brightness=hi,
            saturation=clamp01(self.saturation),
            luminance_balance=bool(self.luminance_balance),
            luminance_cap=max(0.0, min(float(self.luminance_cap), 1.0)),
        )


@dataclass(frozen=True)
class FrameState:
    """Computed output for one animation tick."""

    rgb: RGB
    hue_deg: float
    brightness: float
    breath_wave: float
    elapsed_s: float
    mode: Mode


class AnimationEngine:
    """Deterministic single-clock animation engine with smooth phase accumulators."""

    MAX_DT_S = 0.25  # Prevent wild jumps after OS sleep/pause

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._elapsed_s = 0.0
        self._breath_phase = 0.0  # [0, 1): 0 = trough (dim), 0.5 = crest (bright)
        self._hue_phase = 0.0     # [0, 1): 0 = 0° Red -> 1 = 360° Red

    @property
    def elapsed_s(self) -> float:
        return self._elapsed_s

    @property
    def breath_phase(self) -> float:
        return self._breath_phase

    @property
    def hue_phase(self) -> float:
        return self._hue_phase

    def _compute_colour_cycle(self, phase: float, params: EffectParams) -> tuple[RGB, float]:
        """Step through SPECTRUM_STOPS with gentle hold (35%) + cosine fade (65%)."""
        n = len(SPECTRUM_STOPS)
        scaled = (phase % 1.0) * n
        idx = int(scaled) % n
        frac = scaled - int(scaled)

        hold_fraction = 0.35
        if frac <= hold_fraction:
            color = SPECTRUM_STOPS[idx][1]
            hue_deg = (idx / n) * 360.0
        else:
            blend_t = (frac - hold_fraction) / (1.0 - hold_fraction)
            k = ease_in_out_cosine(blend_t)
            color = lerp_rgb(SPECTRUM_STOPS[idx][1], SPECTRUM_STOPS[(idx + 1) % n][1], k)
            hue_deg = ((idx + k) / n) * 360.0

        # Apply luminance balancing proportionally if enabled
        if params.luminance_balance and params.luminance_cap > 0.0:
            from color_math import apply_luminance_balance

            rf, gf, bf = apply_luminance_balance(
                color.r / 255.0,
                color.g / 255.0,
                color.b / 255.0,
                cap=params.luminance_cap,
            )
            color = RGB(
                max(0, min(255, int(round(rf * 255.0)))),
                max(0, min(255, int(round(gf * 255.0)))),
                max(0, min(255, int(round(bf * 255.0)))),
            )

        return scale_rgb(color, params.max_brightness), hue_deg % 360.0

    def advance(self, dt: float, raw_params: EffectParams) -> FrameState:
        """Advance phases by `dt` seconds and render the resulting RGB frame."""
        params = raw_params.sanitized()
        clamped_dt = max(0.0, min(float(dt), self.MAX_DT_S))

        self._elapsed_s += clamped_dt
        self._breath_phase = (self._breath_phase + clamped_dt / params.breath_period_s) % 1.0
        self._hue_phase = (self._hue_phase + clamped_dt / params.color_period_s) % 1.0

        wave = breathing_wave(self._breath_phase)
        hue_deg = self._hue_phase * 360.0

        if params.mode is Mode.RAINBOW_BREATHING:
            brightness = breathing_brightness(
                self._breath_phase,
                min_brightness=params.min_brightness,
                max_brightness=params.max_brightness,
            )
            rgb = hsv_to_rgb_balanced(
                hue_norm=self._hue_phase,
                saturation=params.saturation,
                value=brightness,
                luminance_balance=params.luminance_balance,
                luminance_cap=params.luminance_cap,
            )
        elif params.mode is Mode.SINGLE_BREATHING:
            brightness = breathing_brightness(
                self._breath_phase,
                min_brightness=params.min_brightness,
                max_brightness=params.max_brightness,
            )
            rgb = scale_rgb(params.base_color, brightness)
            hue_deg = 0.0
        elif params.mode is Mode.STATIC:
            brightness = params.max_brightness
            rgb = scale_rgb(params.base_color, brightness)
            wave = 1.0
            hue_deg = 0.0
        elif params.mode is Mode.SMOOTH_RAINBOW:
            brightness = params.max_brightness
            rgb = hsv_to_rgb_balanced(
                hue_norm=self._hue_phase,
                saturation=params.saturation,
                value=brightness,
                luminance_balance=params.luminance_balance,
                luminance_cap=params.luminance_cap,
            )
            wave = 1.0
        elif params.mode is Mode.COLOUR_CYCLE:
            brightness = params.max_brightness
            rgb, hue_deg = self._compute_colour_cycle(self._hue_phase, params)
            wave = 1.0
        else:
            raise ValueError(f"Unsupported lighting mode: {params.mode}")

        return FrameState(
            rgb=rgb,
            hue_deg=hue_deg,
            brightness=brightness,
            breath_wave=wave,
            elapsed_s=self._elapsed_s,
            mode=params.mode,
        )
