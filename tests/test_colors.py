import pytest

from app.colors import DARK_L_MAX, DARK_L_MIN, cat_vars, dark_variant, hex_to_oklch, oklch_to_hex


def test_validated_steps_used_verbatim():
    assert dark_variant("#2448E5") == "#4a6cf0" and dark_variant("#e3a008") == "#c99006"


@pytest.mark.parametrize("color", ["#000080", "#ffeb3b", "#111111", "#f2a600", "#ee7fac", "#008a17"])
def test_any_colour_lands_in_dark_band(color):
    L, _, _ = hex_to_oklch(dark_variant(color))
    assert DARK_L_MIN - 0.01 <= L <= DARK_L_MAX + 0.01


def test_roundtrip_and_bad_input():
    assert oklch_to_hex(*hex_to_oklch("#3a5ce6")) == "#3a5ce6"
    assert cat_vars("not-a-colour") == "--c:#808080;--cd:#808080"
