#!/usr/bin/env python3
"""Compile a style preset into a token CSS theme for the HTML deck.

Usage:
  python compile_styles.py WORK_DIR                 # compile WORK_DIR/style.json -> out/themes/deck.css
  python compile_styles.py --all            # compile all 14 presets -> themes/*.css + manifest
  python compile_styles.py SOURCE.json DEST.css    # single file

The CSS exposes the resolved palette as --c-* variables. build_html.py emits inline
`var(--c-role)` references so a deck can switch theme at runtime with the T key.
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from common import load_json, save_json, Style, hex_clean, mix, contrast, CANVAS_W, CANVAS_H  # noqa: E402

# Canvas is 13.333 x 7.5 in mapped to 1280 x 720 CSS px (96 px/inch).
PX_PER_IN = 96
SLIDE_W = round(CANVAS_W * PX_PER_IN)
SLIDE_H = round(CANVAS_H * PX_PER_IN)


def esc(value):
    return str(value).replace('"', '\\"')


def font_stack(value, is_ea=True):
    if not value:
        return "sans-serif"
    faces = [f.strip() for f in str(value).split(",") if f.strip()]
    quoted = ['"' + f + '"' if " " in f else f for f in faces]
    return ", ".join(quoted + (["sans-serif"] if is_ea else []))


def css_for(style_data, theme_id="deck"):
    style = Style(style_data)
    pal = style.palette
    f = style.fonts
    shape = style.shape
    radius_in = float(shape.get("radius") or 0.1)
    radius_px = max(0, min(radius_in * PX_PER_IN, 60))
    depth = style.depth
    type_scale = style_data.get("type_scale")
    scale = ",".join(str(float(x)) for x in type_scale) if type_scale else ""
    decor = style.decor

    # Shadow presets mirror shape.depth: flat / ring / whisper / shadow.
    if depth == "flat":
        shadow = "none"
        border = "0"
    elif depth == "ring":
        shadow = "none"
        border = "1px"
    elif depth == "whisper":
        shadow = "0 6px 22px rgba(15,32,54,.10)"
        border = "1px"
    else:
        shadow = "0 10px 30px rgba(15,32,54,.16)"
        border = "0"

    lines = [
        f"/* theme: {esc(style_data.get('label') or style_data.get('name') or theme_id)} */",
        ".deck {",
        f"  --slide-w: {SLIDE_W}px; --slide-h: {SLIDE_H}px;",
        f"  --px-per-in: {PX_PER_IN};",
    ]
    for key, value in pal.items():
        lines.append(f"  --c-{key}: #{hex_clean(value)};")
    # aliases used by templates
    lines += [
        f"  --c-bg-top: #{hex_clean(pal.get('bg_top', 'FFFFFF'))};",
        f"  --c-bg-bottom: #{hex_clean(pal.get('bg_bottom', 'F8FAFE'))};",
        f"  --font-heading: {font_stack(f.get('heading_ea'))};",
        f"  --font-body: {font_stack(f.get('body_ea'))};",
        f"  --font-display: {font_stack(f.get('display_latin') or f.get('heading_latin'), False)};",
        f"  --font-latin: {font_stack(f.get('body_latin'), False)};",
        f"  --radius-card: {radius_px:.0f}px;",
        f"  --card-alpha: {float(shape.get('card_alpha', 0.92)):.2f};",
        f"  --card-shadow: {shadow};",
        f"  --card-border-width: {border};",
        f"  --decor-header: {'1' if decor.get('header', True) else '0'};",
        f"  --decor-leaf: {'1' if decor.get('leaf', True) else '0'};",
        f"  --decor-brush: {'1' if decor.get('brush', True) else '0'};",
        f"  --decor-title-mark: {'1' if decor.get('title_mark', True) else '0'};",
        f"  --decor-emphasis: {esc(decor.get('emphasis', 'color'))};",
        f"  --decor-bullet: {esc(decor.get('bullet', 'icon'))};",
        f"  --chrome: {esc(decor.get('chrome', 'standard'))};",
        f"  --closing-dark: {'1' if decor.get('closing_dark', True) else '0'};",
    ]
    if scale:
        lines.append(f"  --type-scale: {scale};")
    lines += [
        "}",
        "",
        "/* derived surfaces */",
        ".el[data-fill-primary] { background: var(--c-primary); }",
        ".el[data-fill-tint] { background: var(--c-tint); }",
        ".el[data-fill-surface] { background: var(--c-surface); }",
        ".el[data-line] { border: 1px solid var(--c-line); }",
        "",
    ]
    return "\n".join(lines)


def build_manifest():
    idx = load_json(HERE.parent / "references" / "styles" / "index.json")
    out = []
    for s in idx.get("styles", []):
        sid = s["id"]
        path = HERE.parent / "references" / "styles" / f"{sid}.json"
        if not path.exists():
            continue
        data = load_json(path)
        out.append({
            "id": sid,
            "name": s.get("name", sid),
            "file": f"themes/{sid}.css",
            "texture": s.get("texture"),
            "mood": s.get("mood"),
            "typography": s.get("typography"),
            "density": s.get("density"),
            "scheme": s.get("scheme"),
            "formality": s.get("formality"),
            "best_for": s.get("best_for"),
            "avoid_for": s.get("avoid_for"),
            "keywords": s.get("keywords", []),
            "imagery": s.get("imagery"),
        })
    return {"styles": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", nargs="?")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("dest", nargs="?")
    a = ap.parse_args()
    if a.all:
        manifest = build_manifest()
        save_json(manifest, ROOT / "themes" / "theme-manifest.json")
        for s in manifest["styles"]:
            data = load_json(ROOT / "references" / "styles" / f"{s['id']}.json")
            (ROOT / "themes" / f"{s['id']}.css").write_text(css_for(data, s["id"]), encoding="utf-8")
        print(f"compiled {len(manifest['styles'])} themes -> themes/")
        return
    if a.work and a.dest:
        data = load_json(a.work) if str(a.work).endswith(".json") else load_json(Path(a.work) / "style.json")
        Path(a.dest).write_text(css_for(data), encoding="utf-8")
        print(f"compiled {a.work} -> {a.dest}")
        return
    work = Path(a.work or ".")
    data = load_json(work / "style.json")
    dest = work / "out" / "themes" / "deck.css"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(css_for(data), encoding="utf-8")
    print(f"compiled style.json -> {dest}")


if __name__ == "__main__":
    main()
