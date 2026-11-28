import pytest

from app.formatting import format_rupiah, parse_rupiah


@pytest.mark.parametrize("text,expected", [
    ("50000", 50000), ("50.000", 50000), ("50,000", 50000), ("Rp 50.000", 50000),
    ("IDR 500,000.00", 500000), ("IDR 224,000.00", 224000), ("Rp 2,000,000.00", 2000000),
    ("Rp1.250.000,00", 1250000),
])
def test_parse_rupiah(text, expected):
    assert parse_rupiah(text) == expected


@pytest.mark.parametrize("bad", ["", "abc", "Rp", "12a"])
def test_parse_rupiah_rejects(bad):
    with pytest.raises(ValueError):
        parse_rupiah(bad)


def test_format_rupiah():
    assert format_rupiah(1250000) == "Rp 1.250.000"
