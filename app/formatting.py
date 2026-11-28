import re


def parse_rupiah(text: str) -> int:
    """Parse user-typed or bank-formatted amounts into whole rupiah.

    Accepts "50000", "50.000", "50,000", "Rp 50.000", "IDR 500,000.00", "Rp 2,000,000.00".
    A trailing 2-digit decimal part (",00" / ".00") is treated as sen and dropped.
    """
    s = re.sub(r"(?i)^\s*(rp|idr)\.?", "", text).strip().replace(" ", "")
    if not s:
        raise ValueError("empty amount")
    s = re.sub(r"[.,]\d{2}$", "", s)  # drop sen
    digits = re.sub(r"[.,]", "", s)
    if not digits.isdigit():
        raise ValueError(f"not an amount: {text!r}")
    return int(digits)


def format_rupiah(amount: int | None) -> str:
    if amount is None:
        return ""
    return "Rp " + f"{amount:,}".replace(",", ".")
