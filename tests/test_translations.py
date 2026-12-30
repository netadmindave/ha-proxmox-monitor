"""Every locale must match strings.json: same keys, same placeholders, plain text only."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

COMPONENT = Path(__file__).parent.parent / "custom_components" / "proxmox_monitor"
STRINGS = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
LOCALES = sorted((COMPONENT / "translations").glob("*.json"))
PLACEHOLDER = re.compile(r"\{\w+\}")
# Markup or links that a translation could use to inject content into the UI
FORBIDDEN = re.compile(r"<[a-zA-Z/!]|\]\(|javascript:|data:|\{\{|\{%|www\.", re.I)
INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def _flatten(data: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            out.update(_flatten(value, f"{prefix}{key}."))
        else:
            out[f"{prefix}{key}"] = value
    return out


REFERENCE = _flatten(STRINGS)


def test_english_matches_strings() -> None:
    assert (
        json.loads((COMPONENT / "translations" / "en.json").read_text("utf-8"))
        == STRINGS
    )


@pytest.mark.parametrize("path", LOCALES, ids=lambda p: p.stem)
def test_locale(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    assert not INVISIBLE.search(raw), "invisible or bidi control characters"
    flat = _flatten(json.loads(raw))
    assert set(flat) == set(REFERENCE), {
        "missing": sorted(set(REFERENCE) - set(flat)),
        "extra": sorted(set(flat) - set(REFERENCE)),
    }
    for key, english in REFERENCE.items():
        text = flat[key]
        assert isinstance(text, str) and text.strip(), key
        assert set(PLACEHOLDER.findall(text)) == set(PLACEHOLDER.findall(english)), key
        if not FORBIDDEN.search(english):
            assert not FORBIDDEN.search(text), f"{key}: markup or link not in English"
