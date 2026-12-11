#!/usr/bin/env python3
"""Turn a planned deck (deck.json + style.json + plan.json) into a static HTML deck.

Usage:
  python build_html.py WORK_DIR [--single-file] [--out DIR]

Reads WORK_DIR/deck.json, style.json, plan.json, assets/manifest.json and writes
WORK_DIR/out/index.html plus local assets. The layout geometry comes from layouts.py
(the pure geometry engine); this script only renders element dictionaries
as HTML/CSS/SVG. 13.333 x 7.5 inches map to 1280 x 720 CSS pixels at 96 px/inch.
"""
import argparse
import base64
import html
import json
import math
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from common import load_json, save_json, Style, CANVAS_W, CANVAS_H, hex_clean, mix, contrast  # noqa: E402
import layouts as L  # noqa: E402
from compile_styles import css_for, SLIDE_W, SLIDE_H, PX_PER_IN  # noqa: E402

PPI = PX_PER_IN


def px(v):
    return round(float(v) * PPI, 2)


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def style_of(work):
    return Style(load_json(work / "style.json"))


def resolve_color(style, token, default="text"):
    if token is None:
        token = default
    if isinstance(token, str) and token.startswith("#"):
        return "#" + hex_clean(token)
    if isinstance(token, str) and re.fullmatch(r"[A-Za-z_]\w*@[\d.]+", token):
        name, alpha = token.split("@")
        c = style.c(token)
        return "#" + hex_clean(c)
    return "#" + hex_clean(style.c(token, default))


def rgba_alpha(token):
    m = re.search(r"@([\d.]+)$", str(token or ""))
    return float(m.group(1)) if m else None


def load_assets(work):
    """id -> local path (relative to deck out dir where possible)."""
    manifest = work / "assets" / "manifest.json"
    if not manifest.exists():
        return {}
    data = load_json(manifest)
    if isinstance(data, dict):
        items = data.get("assets", data.get("items", []))
    else:
        items = data
    out = {}
    for it in items:
        if isinstance(it, dict) and it.get("id") and it.get("path"):
            out[it["id"]] = it["path"]
    return out


def copy_asset(work, out, path):
    """Copy an asset into out/assets and return a URL relative to out/index.html."""
    if not path:
        return ""
    p = Path(path)
    if not p.is_absolute():
        cand = work / p
        if cand.exists():
            p = cand
    if not p.exists():
        return ""
    assets = out / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", p.name)
    target = assets / name
    if not target.exists():
        try:
            shutil.copyfile(p, target)
        except Exception:
            return ""
    return "assets/" + name


def render_text(e, style):
    align = {"l": "left", "c": "center", "r": "right"}.get(e.get("align", "l"), "left")
    valign = {"t": "flex-start", "m": "center", "b": "flex-end"}.get(e.get("valign", "t"), "flex-start")
    size = float(e.get("size", 14))
    # 1 pt = 4/3 CSS px; PPI/72 = 96/72
    fs = size * PPI / 72
    ls = float(e.get("ls", 1.2))
    spc = float(e.get("spc", 0) or 0)
    font_role = e.get("font", "body")
    family = "var(--font-display)" if font_role == "display" else ("var(--font-heading)" if font_role == "heading" else "var(--font-body)")
    color = resolve_color(style, e.get("color", "text"))
    parts = str(e.get("text", "")).split("\n")
    inner = []
    for p in parts:
        inner.append(f'<div class="line">{text_runs(p, e, style)}</div>')
    style_attr = (
        f"left:{px(e['x'])}px;top:{px(e['y'])}px;width:{px(e['w'])}px;height:{px(e['h'])}px;"
        f"display:flex;flex-direction:column;justify-content:{valign};align-items:{align};text-align:{align};"
        f"font-family:{family};font-size:{fs:.2f}px;line-height:{ls:.2f};letter-spacing:{spc:.2f}px;color:{color};"
    )
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    role = f' data-role="{esc(e["role"])}"' if e.get("role") else ""
    return f'<div class="el text"{step}{role} style="{style_attr}">{"".join(inner)}</div>'


def text_runs(text, e, style):
    """Inline **emphasis** segments with the same color rules as build_deck.py."""
    base_bold = bool(e.get("bold", False))
    color = e.get("color", "text")
    on_dark = color in ("on_primary",) or str(color).startswith("primary@")
    emph_color = color if (on_dark or base_bold) else style.data.get("emphasis_color", "primary_dark")
    if base_bold and not on_dark and e.get("font") in ("heading", "display"):
        emph_color = style.data.get("title_emphasis_color", "highlight")
    serif = bool(style.decor.get("emphasis") == "serif" and e.get("font") in ("heading", "display"))
    out = []
    for seg in re.split(r"(\*\*.+?\*\*)", str(text)):
        if not seg:
            continue
        marked = seg.startswith("**") and seg.endswith("**") and len(seg) > 4
        body = seg[2:-2] if marked else seg
        c = resolve_color(style, emph_color if marked else color)
        weight = "700" if (marked or base_bold) else "400"
        cls = "emph serif" if (marked and serif) else ("emph" if marked else "")
        out.append(f'<span class="{cls}" style="color:{c};font-weight:{weight}">{esc(body)}</span>')
    return "".join(out) if out else "&nbsp;"


def render_rect(e, style):
    fill = resolve_color(style, e.get("fill"), "surface") if e.get("fill") else "transparent"
    alpha = float(e.get("alpha", 1.0))
    if alpha < 1 and e.get("fill"):
        fill_hex = fill.lstrip("#")
        r, g, b = (int(fill_hex[i:i+2], 16) for i in (0, 2, 4))
        fill = f"rgba({r},{g},{b},{alpha:.3f})"
    radius = px(e.get("radius") or 0)
    shape = e.get("shape")
    if shape == "diamond":
        radius = 0
    line = resolve_color(style, e.get("line"), "line") if e.get("line") else "transparent"
    lw = px(e.get("line_w", 0.75))
    shadow = "var(--card-shadow)" if e.get("shadow") and style.depth not in ("flat", "ring") else "none"
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    role = f' data-role="{esc(e["role"])}"' if e.get("role") else ""
    fill_attr = f' data-fill="{esc(e.get("fill") or "")}"' if e.get("fill") in ("primary", "tint", "surface") else ""
    line_attr = ' data-line="1"' if e.get("line") else ""
    st = (
        f"left:{px(e['x'])}px;top:{px(e['y'])}px;width:{px(e['w'])}px;height:{px(e['h'])}px;"
        f"background:{fill};border:{lw}px solid {line};border-radius:{radius}px;box-shadow:{shadow};"
    )
    return f'<div class="el rect"{step}{role}{fill_attr}{line_attr} style="{st}"></div>'


def render_ellipse(e, style):
    fill = resolve_color(style, e.get("fill"), "primary") if e.get("fill") else "transparent"
    line = resolve_color(style, e.get("line"), "line") if e.get("line") else "transparent"
    st = (
        f"left:{px(e['x'])}px;top:{px(e['y'])}px;width:{px(e['w'])}px;height:{px(e['h'])}px;"
        f"background:{fill};border:{px(e.get('line_w', 1.5))}px solid {line};border-radius:50%;"
    )
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    return f'<div class="el ellipse"{step} style="{st}"></div>'


def render_line(e, style):
    color = resolve_color(style, e.get("color", "line"))
    lw = px(e.get("lw", 1.5))
    dash = ' stroke-dasharray="6 5"' if e.get("dash") else ""
    arrow = '<marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="' + color + '"/></marker>' if e.get("arrow") else ""
    end = ' marker-end="url(#arrow)"' if e.get("arrow") else ""
    x1, y1, x2, y2 = px(e["x1"]), px(e["y1"]), px(e["x2"]), px(e["y2"])
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    return (
        f'<svg class="el line"{step} style="left:0;top:0;width:{SLIDE_W}px;height:{SLIDE_H}px" viewBox="0 0 {SLIDE_W} {SLIDE_H}">'
        f'{arrow}<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{lw}"{dash}{end}/></svg>'
    )


def render_image(e, out, asset_map, work, single=False, inline_cache=None):
    path = e.get("path") or ""
    url = asset_map.get(path, "")
    if not url and path:
        p = Path(path)
        if p.exists():
            rel = copy_asset(work, out, p)
            url = f"assets/{rel}" if rel else ""
    if not url:
        return ""
    if single and inline_cache is not None:
        p = out / url
        if p.exists():
            data = p.read_bytes()
            ext = p.suffix.lower().lstrip(".") or "png"
            mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "svg": "image/svg+xml", "webp": "image/webp"}.get(ext, f"image/{ext}")
            key = url
            if key not in inline_cache:
                inline_cache[key] = f"data:{mime};base64," + base64.b64encode(data).decode()
            url = inline_cache[key]
    fit = e.get("fit", "contain")
    obj = "cover" if fit in ("cover", "stretch", "fill") else "contain"
    role = f' data-role="{esc(e["role"])}"' if e.get("role") else ""
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    st = (
        f"left:{px(e['x'])}px;top:{px(e['y'])}px;width:{px(e['w'])}px;height:{px(e['h'])}px;"
        f"object-fit:{obj};object-position:{esc(e.get('align', 'center'))};"
    )
    return f'<img class="el image"{step}{role} src="{esc(url)}" style="{st}" alt="">'


def copy_asset(work, out, path):
    p = Path(path)
    if not p.is_absolute():
        cand = (work / p)
        if cand.exists():
            p = cand
    if not p.exists():
        return ""
    assets = out / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", p.name)
    target = assets / name
    if not target.exists():
        shutil.copyfile(p, target)
    return name


def render_icon(e, style):
    name = e.get("name", "check-circle")
    size = px(e.get("size", 0.4))
    color = resolve_color(style, e.get("color", "primary"))
    bg = resolve_color(style, e.get("bg", "tint")) if e.get("bg") else "transparent"
    atlas = load_json(ROOT / "assets" / "icons.json")
    pos = atlas.get("icons", {}).get(name)
    if not pos:
        return ""
    cell = int(atlas.get("cell", 256))
    x, y = int(pos[0]), int(pos[1])
    cols = max(1, 4096 // cell)
    st = (
        f"left:{px(e['x'])}px;top:{px(e['y'])}px;width:{size}px;height:{size}px;"
        f"background:{bg};border-radius:{'50%' if e.get('circle', True) else '0'};"
        f"-webkit-mask-image:url(assets/icons.png);mask-image:url(assets/icons.png);"
        f"-webkit-mask-size:{cols*cell}px auto;mask-size:{cols*cell}px auto;"
        f"-webkit-mask-position:-{x}px -{y}px;mask-position:-{x}px -{y}px;"
        f"background-color:{color};"
    )
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    return f'<div class="el icon"{step} style="{st}"></div>'


def render_table(e, style):
    cols = e.get("columns", [])
    rows = e.get("rows", [])
    widths = e.get("col_widths", [1] * len(cols))
    total = sum(widths) or 1
    size = float(e.get("size", 14)) * PPI / 72
    head = float(e.get("head_size", 15)) * PPI / 72
    hl = e.get("highlight_col")
    ths = "".join(
        f'<th style="width:{w/total*100:.2f}%">{esc(c)}</th>' for c, w in zip(cols, widths)
    )
    trs = []
    for ri, row in enumerate(rows):
        tds = []
        for ci, cell in enumerate(row):
            color = resolve_color(style, "on_primary" if ci == hl else "text")
            bg = resolve_color(style, "primary") if ci == hl else "transparent"
            tds.append(f'<td style="width:{widths[ci]/total*100:.2f}%;color:{color};background:{bg}">{esc(cell)}</td>')
        trs.append("<tr>" + "".join(tds) + "</tr>")
    st = (
        f"left:{px(e['x'])}px;top:{px(e['y'])}px;width:{px(e['w'])}px;height:{px(e['h'])}px;"
        f"font-family:var(--font-body);font-size:{size:.2f}px;"
    )
    step = f' data-step="{int(e["step"])}"' if e.get("step") is not None else ""
    return (
        f'<table class="el table"{step} style="{st}">'
        f'<thead><tr style="font-size:{head:.2f}px">{ths}</tr></thead>'
        f'<tbody>{"".join(trs)}</tbody></table>'
    )


def render_chart(e, style):
    spec = e.get("chart") or {}
    kind = spec.get("type", "column")
    cats = [str(c) for c in spec.get("categories", [])]
    series = spec.get("series", [])
    if not cats or not series:
        return ""
    series_cols = [resolve_color(style, c) for c in ("primary", "accent", "primary@0.45", "muted", "primary_dark", "accent@0.5")]
    brand = style.brand_series()
    if brand:
        series_cols = ["#" + hex_clean(c) for c in brand]
    w, h = px(e.get("w", 8)), px(e.get("h", 3))
    pad_l, pad_r, pad_t, pad_b = 30, 10, 10, 30
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b
    title = esc(spec.get("title", ""))
    grid = resolve_color(style, "line")
    txt = resolve_color(style, "muted")
    out = [f'<svg class="el chart" viewBox="0 0 {w} {h}" style="left:{px(e["x"])}px;top:{px(e["y"])}px;width:{w}px;height:{h}px">']
    out.append(f'<text x="{w/2}" y="{pad_t-2}" text-anchor="middle" font-size="{11*PPI/72:.1f}" fill="{txt}">{title}</text>')
    if kind in ("pie", "doughnut"):
        vals = [float(x) for x in series[0].get("values", [])]
        total = sum(vals) or 1
        cx, cy, r = w / 2, h / 2 + 4, min(plot_w, plot_h) / 2
        a0 = -math.pi / 2
        for i, v in enumerate(vals):
            a1 = a0 + 2 * math.pi * v / total
            color = resolve_color(style, "accent") if i == spec.get("highlight") else resolve_color(style, "primary") if i % 2 == 0 else mix(resolve_color(style, "primary").lstrip("#"), "FFFFFF", 0.35)
            color = "#" + hex_clean(color) if not color.startswith("#") else color
            x0, y0 = cx + r * math.cos(a0), cy + r * math.sin(a0)
            x1, y1 = cx + r * math.cos(a1), cy + r * math.sin(a1)
            large = 1 if a1 - a0 > math.pi else 0
            out.append(f'<path d="M{cx},{cy} L{x0:.1f},{y0:.1f} A{r},{r} 0 {large},1 {x1:.1f},{y1:.1f} Z" fill="{color}" stroke="#fff" stroke-width="1"/>')
            pct = v / total * 100
            lx, ly = cx + (r - 10) * math.cos((a0+a1)/2), cy + (r - 10) * math.sin((a0+a1)/2)
            out.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" font-size="{11*PPI/72:.1f}" fill="#fff">{pct:.0f}%</text>')
            a0 = a1
        if kind == "doughnut":
            out.append(f'<circle cx="{cx}" cy="{cy}" r="{r*0.58:.1f}" fill="{resolve_color(style, "surface")}"/>')
        legend_y = h - 6
        out.append(f'<text x="{pad_l}" y="{legend_y}" font-size="{10*PPI/72:.1f}" fill="{txt}">' + esc(" · ".join(cats)) + "</text>")
    else:
        maxv = max([abs(float(v)) for sr in series for v in sr.get("values", [])] + [1])
        n = len(cats)
        slot = plot_w / n
        out.append(f'<line x1="{pad_l}" y1="{h-pad_b}" x2="{w-pad_r}" y2="{h-pad_b}" stroke="{grid}" stroke-width="1"/>')
        if kind in ("column", "bar", "stacked"):
            bw = slot * (0.6 if len(series) == 1 else 0.28)
            for si, sr in enumerate(series):
                vals = sr.get("values", [])
                col = series_cols[si % len(series_cols)]
                for i, v in enumerate(vals):
                    vh = abs(float(v)) / maxv * plot_h
                    x = pad_l + i * slot + (slot - bw * len(series)) / 2 + si * bw
                    y = h - pad_b - vh
                    out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{vh:.1f}" fill="{col}" rx="2"/>')
                    label = str(v) + ("%" if sr.get("unit") == "%" else "")
                    out.append(f'<text x="{x+bw/2:.1f}" y="{y-3:.1f}" text-anchor="middle" font-size="{10*PPI/72:.1f}" fill="{resolve_color(style, "text")}">{esc(label)}</text>')
                out.append(f'<text x="{pad_l+n*slot/2:.1f}" y="{h-8}" text-anchor="middle" font-size="{10*PPI/72:.1f}" fill="{txt}">{esc(sr.get("name",""))}</text>')
            for i, c in enumerate(cats):
                out.append(f'<text x="{pad_l+i*slot+slot/2:.1f}" y="{h-8}" text-anchor="middle" font-size="{9*PPI/72:.1f}" fill="{txt}">{esc(c[:6])}</text>')
        elif kind == "line":
            for si, sr in enumerate(series):
                pts = []
                for i, v in enumerate(sr.get("values", [])):
                    x = pad_l + i * slot + slot / 2
                    y = h - pad_b - abs(float(v)) / maxv * plot_h
                    pts.append((x, y))
                col = series_cols[si % len(series_cols)]
                out.append('<polyline points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in pts) + f'" fill="none" stroke="{col}" stroke-width="2"/>')
                for x, y in pts:
                    out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{col}"/>')
                if len(series) > 1 and pts:
                    x, y = pts[-1]
                    out.append(f'<text x="{x+5:.1f}" y="{y:.1f}" font-size="{10*PPI/72:.1f}" fill="{col}">{esc(sr.get("values",[-1])[-1])}</text>')
            for i, c in enumerate(cats):
                out.append(f'<text x="{pad_l+i*slot+slot/2:.1f}" y="{h-8}" text-anchor="middle" font-size="{9*PPI/72:.1f}" fill="{txt}">{esc(c[:6])}</text>')
    out.append("</svg>")
    return "".join(out)


def render_elements(els, style, out, assets, work, single=False, inline_cache=None):
    html = []
    for e in els:
        t = e.get("t")
        if t == "text":
            html.append(render_text(e, style))
        elif t == "rect":
            html.append(render_rect(e, style))
        elif t == "ellipse":
            html.append(render_ellipse(e, style))
        elif t == "line":
            html.append(render_line(e, style))
        elif t == "image":
            html.append(render_image(e, out, assets, work, single, inline_cache))
        elif t == "icon":
            html.append(render_icon(e, style))
        elif t == "table":
            html.append(render_table(e, style))
        elif t == "chart":
            html.append(render_chart(e, style))
    return "\n".join(html)


def slide_elements(work, style, s, ps, assets, deck):
    """Run the layout engine + chrome to get element lists."""
    lname = ps.get("layout") or s.get("layout") or L.TYPE_TO_LAYOUTS.get(s.get("type"), ["list_icons"])[0]
    fn = L.LAYOUTS.get(lname)
    if not fn:
        print(f"WARN unknown layout {lname}, falling back to list_icons")
        lname = "list_icons"
        fn = L.LAYOUTS[lname]
    ctx = L.Ctx(style, deck.get("meta", {}), assets, ps)
    L.step_reset()
    els, info = fn(s, ctx)
    master = info.get("master", "content")
    bg = assets.get(f"bg_{master}") or assets.get("bg_content")
    if bg:
        els = [{"t": "image", "x": 0, "y": 0, "w": CANVAS_W, "h": CANVAS_H, "path": bg, "fit": "stretch", "role": "background"}] + els
    else:
        fill = "primary_dark" if master == "closing" else "bg_bottom"
        els = [{"t": "rect", "x": 0, "y": 0, "w": CANVAS_W, "h": CANVAS_H, "fill": fill, "role": "background"}] + els
    # chrome: series header, takeaway pill, footer, page number
    meta = deck.get("meta", {})
    if master == "content" and meta.get("series") and info.get("header", True) and style.decor.get("header", True):
        els.append(L.T(meta["series"], CANVAS_W / 2 - 2.5, 0.28, 5, 0.42, 14, "highlight", True, align="c", valign="m", spc=3))
    if master != "closing":
        page = s.get("page", "")
        if not page and meta.get("auto_page"):
            page = f"{s['n']:02d} / {meta.get('total') or len(deck.get('slides', [])):02d}"
        footer = meta.get("footer", "") if s.get("show_footer", master == "content") else ""
        meta_txt = "  ·  ".join([t for t in (footer, page) if t])
        tk = s.get("takeaway")
        if tk and not info.get("uses_takeaway"):
            x, y, w, h = L.MX, 6.33, L.CW, 0.74
            els.append(L.R(x, y, w, h, fill="surface", alpha=0.82, radius=h/2, shadow=True))
            els.append(L.ICON(ps.get("takeaway_icon", "globe"), x+0.13, y+0.12, h-0.24, color="on_primary", bg="primary"))
            els.append(L.T(tk, x+0.9, y+0.07, w-1.0, h-0.14, 14, "text", False, valign="m"))
            if meta_txt:
                els.append(L.T(meta_txt, x+w-3.0, y, 2.8, h, 11, "subtle", align="r", valign="m"))
        else:
            if footer:
                els.append(L.T(footer, L.MX, 6.85, 4, 0.3, 11, "subtle", valign="m"))
            if page:
                els.append(L.T(page, CANVAS_W-L.MX-2, 6.85, 2, 0.3, 11, "subtle", align="r", valign="m"))
    return els, lname


BASE_CSS = r'''
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; height: 100%; background: #0d1117; font-family: "Microsoft YaHei", "Noto Sans CJK SC", sans-serif; overflow: hidden; }
.deck { position: relative; width: 100vw; height: 100vh; display: flex; align-items: center; justify-content: center; --slide-w: 1280px; --slide-h: 720px; }
.stage { position: relative; width: var(--slide-w); height: var(--slide-h); transform-origin: center center; overflow: hidden; background: var(--c-bg-bottom, #fff); }
.slide { position: absolute; inset: 0; width: var(--slide-w); height: var(--slide-h); overflow: hidden; display: none; background: var(--c-bg-bottom, #fff); }
.slide.is-active { display: block; }
.bg { position: absolute; inset: 0; background: linear-gradient(160deg, var(--c-bg-top) 0%, var(--c-bg-bottom) 100%); z-index: 0; }
.slide[data-master="closing"] .bg { background: var(--c-primary_dark); }
.slide-content { position: absolute; inset: 0; z-index: 1; }
.el { position: absolute; }
.text { white-space: normal; word-break: break-word; }
.text .line { min-height: 1em; }
.text .emph { font-weight: 700; }
.text .serif { font-family: "Songti SC", Georgia, serif; }
.rect { pointer-events: none; }
.ellipse { pointer-events: none; }
.line { pointer-events: none; overflow: visible; }
.image { display: block; }
.table { border-collapse: collapse; table-layout: fixed; }
.table th { background: var(--c-primary); color: var(--c-on_primary); padding: 6px 8px; text-align: left; font-weight: 600; }
.table td { padding: 5px 8px; border-bottom: 1px solid var(--c-line); vertical-align: middle; }
.chart { overflow: visible; }
.progress-bar { position: fixed; left: 0; bottom: 0; height: 3px; background: var(--c-primary); z-index: 100; transition: width .2s; }
.slide-number { position: fixed; right: 16px; bottom: 12px; color: #889; font-size: 12px; z-index: 100; }
.notes-overlay { position: fixed; left: 0; right: 0; bottom: 0; max-height: 40vh; overflow: auto; background: rgba(10,14,20,.94); color: #e8e8e8; padding: 18px 24px; font-size: 15px; line-height: 1.7; display: none; z-index: 200; }
.notes-overlay.open { display: block; }
.overview { position: fixed; inset: 0; background: rgba(8,12,18,.95); overflow: auto; display: none; z-index: 300; padding: 24px; }
.overview.open { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 16px; }
.thumb { position: relative; width: 100%; aspect-ratio: 16/9; border: 2px solid #333; cursor: pointer; overflow: hidden; }
.thumb.is-active { border-color: var(--c-primary); }
.thumb iframe { width: 1280px; height: 720px; border: 0; transform: scale(.1875); transform-origin: top left; pointer-events: none; }
[data-step] { opacity: 0; transition: opacity .35s ease; }
[data-step].shown { opacity: 1; }
body.anim-click [data-step] { opacity: 0; }
body.anim-click [data-step].shown { opacity: 1; }
@media print { html,body{overflow:visible;background:#fff;} .deck{display:block;width:auto;height:auto;} .stage{transform:none!important;position:static;} .slide{display:block!important;position:relative;page-break-after:always;} .progress-bar,.slide-number,.notes-overlay,.overview{display:none!important;} }
'''

RUNTIME_JS = r'''
(function(){
  const deck=document.querySelector('.deck'); if(!deck) return;
  const slides=[...document.querySelectorAll('.slide')];
  const stage=deck.querySelector('.stage');
  let idx=0, steps=0, maxSteps=0;
  const themeLinks=[...document.querySelectorAll('link[data-theme]')];
  let themeIdx=0;
  const revealAll = new URLSearchParams(location.search).has('all');
  function fit(){ if(!stage) return; const s=Math.min(innerWidth/1280,innerHeight/720); stage.style.transform='scale('+s+')'; }
  function show(n){
    idx=(n+slides.length)%slides.length;
    slides.forEach((s,i)=>s.classList.toggle('is-active',i===idx));
    steps=0; maxSteps=slides[idx].querySelectorAll('[data-step]').length;
    refresh(); buildSteps();
  }
  function refresh(){
    const bar=deck.querySelector('.progress-bar'); if(bar) bar.style.width=((idx+1)/slides.length*100)+'%';
    const num=deck.querySelector('.slide-number'); if(num) num.textContent=(idx+1)+' / '+slides.length;
    document.querySelectorAll('.thumb').forEach((t,i)=>t.classList.toggle('is-active',i===idx));
  }
  function buildSteps(){
    const auto=document.body.classList.contains('anim-auto');
    slides[idx].querySelectorAll('[data-step]').forEach(el=>{
      const st=parseInt(el.dataset.step||'0',10);
      el.classList.toggle('shown', revealAll || auto || st<=steps);
    });
  }
  function next(){
    if(!document.body.classList.contains('anim-click')) return go(idx+1);
    const els=[...slides[idx].querySelectorAll('[data-step]')];
    const cur=Math.max(...els.filter(e=>e.classList.contains('shown')).map(e=>parseInt(e.dataset.step||'0',10)),-1);
    const max=Math.max(...els.map(e=>parseInt(e.dataset.step||'0',10)),-1);
    if(cur<max){ steps=cur+1; buildSteps(); } else go(idx+1);
  }
  function go(n){ show(n); }
  function notes(){ const o=deck.querySelector('.notes-overlay'); if(!o) return; o.classList.toggle('open'); o.innerHTML=slides[idx].querySelector('.notes')?.innerHTML||'<i>本页无口播备注</i>'; }
  function overview(){ const o=deck.querySelector('.overview'); if(!o) return; o.classList.toggle('open'); }
  function theme(){ if(!themeLinks.length) return; themeIdx=(themeIdx+1)%themeLinks.length; themeLinks.forEach((l,i)=>l.disabled=(i!==themeIdx)); }
  function readHash(){ const m=location.hash.match(/#\/(\d+)/); return m?Math.max(0,parseInt(m[1],10)-1):0; }
  addEventListener('hashchange',()=>show(readHash()));
  addEventListener('resize',fit); fit(); show(readHash());
  document.addEventListener('keydown',e=>{
    if(['ArrowRight','PageDown',' ','Enter'].includes(e.key)){e.preventDefault();next();}
    else if(['ArrowLeft','PageUp'].includes(e.key)){e.preventDefault();go(idx-1);}
    else if(e.key==='Home'){go(0);} else if(e.key==='End'){go(slides.length-1);}
    else if(e.key==='n'||e.key==='N'){notes();}
    else if(e.key==='o'||e.key==='O'){overview();}
    else if(e.key==='t'||e.key==='T'){theme();}
    else if(e.key==='f'||e.key==='F'){document.documentElement.requestFullscreen?.();}
    else if(e.key==='Escape'){document.querySelectorAll('.open').forEach(x=>x.classList.remove('open'));}
  });
  window.__deck={go,show,next,get index(){return idx;},get count(){return slides.length;}};
})();
'''


def build_deck(work, out, single=False):
    work, out = Path(work), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    deck = load_json(work / "deck.json")
    style = style_of(work)
    plans = load_json(work / "plan.json") if (work / "plan.json").exists() else {"slides": []}
    plan_by = {int(p.get("n", 0)): p for p in plans.get("slides", [])}
    assets = load_assets(work)

    # copy local runtime assets
    assets_dir = out / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "assets" / "icons.png", assets_dir / "icons.png")
    (out / "runtime.js").write_text(RUNTIME_JS, encoding="utf-8")
    (out / "base.css").write_text(BASE_CSS, encoding="utf-8")

    # compile active theme
    themes_dir = out / "themes"
    themes_dir.mkdir(parents=True, exist_ok=True)
    (themes_dir / "deck.css").write_text(css_for(style.data, "deck"), encoding="utf-8")
    theme_files = []
    for css in sorted((ROOT / "themes").glob("*.css")):
        shutil.copyfile(css, themes_dir / css.name)
        theme_files.append("themes/" + css.name)

    inline_cache = {}
    slides_html = []
    layout_counts = {}
    for s in deck.get("slides", []):
        n = int(s.get("n", len(slides_html) + 1))
        ps = plan_by.get(n, {})
        els, lname = slide_elements(work, style, s, ps, assets, deck)
        layout_counts[lname] = layout_counts.get(lname, 0) + 1
        body = render_elements(els, style, out, assets, work, single, inline_cache)
        notes = s.get("notes", "")
        notes_html = f'<div class="notes">{text_markup_safe(notes)}</div>' if notes else ""
        master = "closing" if lname == "closing" else ("cover" if lname.startswith("cover") else "content")
        slides_html.append(
            f'<section class="slide" data-n="{n}" data-layout="{esc(lname)}" data-master="{master}">'
            f'<div class="bg"></div><div class="slide-content">{body}</div>{notes_html}</section>'
        )

    anim = (deck.get("meta", {}).get("animation") or "click")
    body_cls = {"none": "", "transition": "", "auto": "anim-auto", "click": "anim-click"}.get(anim, "anim-click")
    theme_links = "\n".join(
        f'<link rel="stylesheet" data-theme="{esc(Path(f).stem)}" href="{esc(f)}"' + (' disabled' if i else '') + '>'
        for i, f in enumerate(theme_files)
    )
    # put the active deck theme first and enabled
    theme_links = f'<link rel="stylesheet" data-theme="deck" href="themes/deck.css">' + "\n" + "\n".join(
        f'<link rel="stylesheet" data-theme="{esc(Path(f).stem)}" href="{esc(f)}" disabled>'
        for f in theme_files
    )

    index = f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(deck.get('meta', {}).get('title', 'HTML Deck'))}</title>
<link rel="stylesheet" href="base.css">
{theme_links}
</head><body class="{body_cls}">
<div class="deck"><div class="stage">
{''.join(slides_html)}
</div></div>
<div class="progress-bar"></div><div class="slide-number"></div>
<div class="notes-overlay"></div><div class="overview"></div>
<script src="runtime.js"></script>
</body></html>'''
    index_path = out / "index.html"
    index_path.write_text(index, encoding="utf-8")

    save_json({"slides": len(slides_html), "layouts": layout_counts, "anim": anim, "single": single}, out / "build_manifest.json")

    if single:
        single_html = index
        single_html = re.sub(r'<link rel="stylesheet" href="base.css">', lambda _: f'<style>{BASE_CSS}</style>', single_html)
        single_html = re.sub(r'<link rel="stylesheet" data-theme="deck" href="themes/deck.css">', lambda _: f'<style>{css_for(style.data, "deck")}</style>', single_html)
        single_html = re.sub(r'<link rel="stylesheet" data-theme="[^"]*" href="[^"]*" disabled>', '', single_html)
        single_html = re.sub(r'<script src="runtime.js"></script>', lambda _: f'<script>{RUNTIME_JS}</script>', single_html)
        (out / "index.single.html").write_text(single_html, encoding="utf-8")
    print(f"built {len(slides_html)} slides -> {index_path}")
    return index_path


def text_markup_safe(text):
    out = []
    for para in str(text or "").split("\n"):
        parts = re.split(r"(\*\*.+?\*\*)", para)
        inner = []
        for seg in parts:
            if seg.startswith("**") and seg.endswith("**") and len(seg) > 4:
                inner.append("<strong>" + esc(seg[2:-2]) + "</strong>")
            else:
                inner.append(esc(seg))
        out.append("".join(inner))
    return "<br>".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work")
    ap.add_argument("--single-file", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    work = Path(a.work)
    out = Path(a.out) if a.out else work / "out"
    build_deck(work, out, single=a.single_file)


if __name__ == "__main__":
    main()
