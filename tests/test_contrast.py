"""Every text/background pair in static/app.css meets WCAG AA (4.5:1).
Print the table with:  python tests/test_contrast.py"""
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parent.parent / "static" / "app.css").read_text(encoding="utf-8")
VAR = dict(re.findall(r"--(\w+):\s*(#[0-9a-f]{6})", CSS))
VAR["white"] = "#ffffff"
PAIRS = [  # text, background, where
    ("ink", "card", "body text on cards"), ("ink", "bg", "body text on the page"), ("ink", "zebra", "striped rows"),
    ("ink", "tint", "selected / hovered rows, hovered tabs"), ("muted", "card", "hints"), ("muted", "bg", "footer, empty label"),
    ("muted", "tint", "hints on tinted rows"), ("accent", "card", "links, errors, outline buttons"),
    ("accent", "bg", "links on the page"), ("accent", "tint", "links on selected rows"), ("dark", "card", "link hover"),
    ("dark", "tint", "table headers, tinted labels"), ("white", "accent", "active tab, primary button, card header"),
    ("white", "dark", "primary button hover"),
]


def _luminance(colour):
    out = []
    for i in (1, 3, 5):
        c = int(colour[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def ratio(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_text_pairs_meet_wcag_aa():
    bad = [(t, b, round(ratio(VAR[t], VAR[b]), 2)) for t, b, _ in PAIRS if ratio(VAR[t], VAR[b]) < 4.5]
    assert not bad


def test_only_red_and_neutral_greys():
    for colour in re.findall(r"#[0-9a-fA-F]{3,6}\b", CSS):
        h = colour[1:] if len(colour) == 7 else "".join(c * 2 for c in colour[1:])
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        assert (r == g == b) or (r > g and r > b), colour


def test_css_is_small():
    assert len(CSS.encode()) < 30 * 1024


if __name__ == "__main__":
    for text, back, where in PAIRS:
        print(f"{ratio(VAR[text], VAR[back]):5.2f}:1  {VAR[text]} on {VAR[back]}  {where}")
