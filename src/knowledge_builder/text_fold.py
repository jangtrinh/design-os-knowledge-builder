"""Shared Unicode folding for lexical search and near-duplicate checks."""

import unicodedata

_D_STROKE = str.maketrans({0x0111: "d", 0x0110: "D"})


def fold(text: str) -> str:
    """Normalize to NFC and map Vietnamese d-stroke (đ/Đ) to d/D."""
    return unicodedata.normalize("NFC", text).translate(_D_STROKE)


def fold_strict(text: str) -> str:
    """Fold d-stroke, strip combining marks (Mn) and format chars (Cf), and casefold."""
    decomposed = unicodedata.normalize("NFKD", fold(text))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) not in ("Mn", "Cf")).casefold()
