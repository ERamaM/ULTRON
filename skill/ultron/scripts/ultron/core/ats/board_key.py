"""Resolve watch board identifiers from supported ATS URLs or vendor keys."""

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, get_vendor_spec


def resolve_board_key(raw: str) -> tuple[str, str, str] | None:
    """Resolve a URL or vendor key to its ledger key, company and optional case-sensitive locator."""
    text = str(raw or "").strip()
    if "://" in text:
        seed = extract_seed_from_url(text, "")
        if seed is None:
            return None
        return _resolved_board(seed.ats, seed.board_identifier, seed.company)
    vendor, sep, board = text.partition(":")
    if not sep or not board.strip() or get_vendor_spec(vendor.strip().lower()) is None:
        return None
    return _resolved_board(vendor, board, "")


def _resolved_board(vendor: str, board: str, company: str) -> tuple[str, str, str]:
    clean_board = board.strip().strip("/")
    vendor, canonical_board = seed_identity(vendor, clean_board)
    locator = clean_board if vendor == "lever" and clean_board != canonical_board else ""
    return f"{vendor}:{canonical_board}", company, locator
