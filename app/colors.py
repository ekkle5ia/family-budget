"""Category colours for light and dark themes.

Dark mode is *selected*, not inverted: the default palette has hand-validated dark steps
(checked for colour-blind separation and 3:1 contrast on the dark surface). Any other colour a
user picks is moved into the same OKLCH lightness band (0.50-0.70) so it stays visible on dark.
"""
import math
import re

# Light step -> validated dark step (Statement palette, slots 1-5).
VALIDATED_DARK = {
    "#2448e5": "#4a6cf0",
    "#f05a28": "#e8602e",
    "#00a383": "#00a383",
    "#e3a008": "#c99006",
    "#8b3fd9": "#9a5ce6",
}
DARK_L_MIN, DARK_L_MAX = 0.50, 0.70


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    c = min(1.0, max(0.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def hex_to_oklch(hex_color: str) -> tuple[float, float, float]:
    r, g, b = (_srgb_to_linear(int(hex_color[i:i + 2], 16) / 255) for i in (1, 3, 5))
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return L, math.hypot(a, bb), math.atan2(bb, a)


def oklch_to_hex(L: float, C: float, h: float) -> str:
    a, b = C * math.cos(h), C * math.sin(h)
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    g = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    bl = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    return "#" + "".join(f"{round(_linear_to_srgb(v) * 255):02x}" for v in (r, g, bl))


def valid_hex(color: str) -> str:
    return color.lower() if re.fullmatch(r"#[0-9a-fA-F]{6}", color or "") else "#808080"


def dark_variant(color: str) -> str:
    color = valid_hex(color)
    if color in VALIDATED_DARK:
        return VALIDATED_DARK[color]
    L, C, h = hex_to_oklch(color)
    return oklch_to_hex(min(DARK_L_MAX, max(DARK_L_MIN, L)), C, h)


def cat_vars(color: str) -> str:
    """Inline CSS custom properties for a category swatch: light and dark colour."""
    color = valid_hex(color)
    return f"--c:{color};--cd:{dark_variant(color)}"
