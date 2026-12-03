#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
svg2drawio - SVG to Draw.io (and Draw.io Editable SVG) Converter
===============================================================

Converts SVG architecture diagrams/flowcharts either individually or
in batches into native, editable Draw.io files (.drawio and .drawio.svg).

Key features:
1. 100% Native Vector Element Extraction: Supports rectangular cards,
   rounded corners, labels/logos, text blocks, connectors, and both
   open and closed arrowheads.

2. Dual-Page Structure:

  - Page 1: Native, editable vector layer (text, shapes, and
    connectors can be freely modified via double-click).
  - Page 2: Original design reference (locked layer, provided
    for 1:1 visual comparison).

3. Automatic .drawio.svg generation: produces official,
   editable SVGs with embedded `mxfile` models by leveraging the
   local Draw.io desktop application.

4. Offline, zero-Dependency: relies exclusively on Python's
   standard library (ElementTree, re, html, base64, subprocess) with
   no third-party Python packages required.
"""

import os
import sys
import re
import html
import base64
import glob
import shutil
import argparse
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET

# Ensure proper Chinese character output in Windows consoles
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def find_drawio_executable(custom_path=None):
    """Automatically locate the local installation path of draw.io.exe."""
    if custom_path and os.path.isfile(custom_path):
        return custom_path

    env_path = os.environ.get("DRAWIO_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path

    # PATH Environment Variable Check
    which_drawio = shutil.which("draw.io") or shutil.which("drawio")
    if which_drawio:
        return which_drawio

    # Common default installation paths on Windows
    candidates = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(os.path.join(local_app_data, "Programs", "draw.io", "draw.io.exe"))

    prog_files = os.environ.get("ProgramFiles")
    if prog_files:
        candidates.append(os.path.join(prog_files, "draw.io", "draw.io.exe"))

    prog_files_x86 = os.environ.get("ProgramFiles(x86)")
    if prog_files_x86:
        candidates.append(os.path.join(prog_files_x86, "draw.io", "draw.io.exe"))

    for c in candidates:
        if os.path.isfile(c):
            return c

    return None


def parse_svg_color(val, css_vars=None):
    """Normalize the parsing of SVG color values."""
    if not val or val == "none":
        return "none"
    val = val.strip()
    if val.startswith("url("):
        return "none"
    if val.lower() == "white":
        return "#FFFFFF"
    if val.lower() == "black":
        return "#000000"
    if val.startswith("var(") and css_vars:
        var_name = val[4:-1].strip()
        return css_vars.get(var_name, "#000000")
    return val


def parse_font_size(fs_str, default=14.0, base_em=14.0, min_size=11.0):
    """
Standardizes the parsing of font sizes, with support for units
including px, pt, em, rem, and %; also enables font size
calibration for engineering software (such as Visio) and
prevents the occurrence of "invisible" text."""
    if not fs_str:
        return default
    fs_str = str(fs_str).strip()
    m = re.search(r'([\d.]+)\s*(em|rem|pt|px|%)?', fs_str, re.I)
    if not m:
        return default
    num = float(m.group(1))
    unit = m.group(2).lower() if m.group(2) else ''
    if unit in ('em', 'rem'):
        val = num * base_em
    elif unit == 'pt':
        val = num * 1.333
    elif unit == '%':
        val = (num / 100.0) * base_em
    else:
        val = num
    # Ensure the font size is never smaller than `min_size` pixels,
    # preventing text from becoming invisible due to a 0px or
    # extremely small font size.
    return max(min_size, val)


def extract_svg_text_lines(elem):
    """
Extract the text from each line within an SVG `text` node,
accurately identifying line breaks defined by `tspan`
elements as well as the text contained within those lines."""
    tspans = list(elem.findall('tspan'))
    if not tspans:
        raw = "".join(elem.itertext()).strip()
        if not raw or raw == "Text is not SVG - cannot display":
            return []
        return [raw]

    lines = []
    if elem.text and elem.text.strip():
        lines.append(elem.text.strip())

    for ts in tspans:
        txt = "".join(ts.itertext()).strip()
        if not txt:
            continue
        # If a `tspan` specifies `dy` or `y`, or is the first line,
        # it is treated as a new line; otherwise, it is appended to
        # the current line.
        if ts.attrib.get('dy') or ts.attrib.get('y') or not lines:
            lines.append(txt)
        else:
            lines[-1] = f"{lines[-1]} {txt}" if lines else txt

        if ts.tail and ts.tail.strip():
            lines.append(ts.tail.strip())

    return [l for l in lines if l and l != "Text is not SVG - cannot display"]



def parse_transform(transform_str):
    """Parses SVG transformations (supports translate(dx, dy))."""
    if not transform_str:
        return 0.0, 0.0
    dx, dy = 0.0, 0.0
    m = re.search(r'translate\(\s*([-\d.]+)(?:[,\s]+([-\d.]+))?\s*\)', transform_str)
    if m:
        dx = float(m.group(1))
        dy = float(m.group(2)) if m.group(2) else 0.0
    return dx, dy


def parse_path_points(d_str, dx=0.0, dy=0.0):
    """
Extract a sequence of control points from a
piecewise linear path (supports M, L, H, V, Z)."""
    tokens = re.findall(r'([a-zA-Z])|([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?)', d_str)
    stream = []
    for cmd, num in tokens:
        if cmd:
            stream.append(cmd)
        elif num:
            stream.append(float(num))

    points = []
    i = 0
    cur_x, cur_y = 0.0, 0.0
    while i < len(stream):
        token = stream[i]
        if isinstance(token, str):
            cmd = token
            i += 1
            if cmd == 'M':
                if i + 1 < len(stream):
                    cur_x = stream[i] + dx
                    cur_y = stream[i + 1] + dy
                    points.append((cur_x, cur_y))
                    i += 2
                    while i + 1 < len(stream) and isinstance(stream[i], (int, float)) and isinstance(stream[i + 1], (int, float)):
                        cur_x = stream[i] + dx
                        cur_y = stream[i + 1] + dy
                        points.append((cur_x, cur_y))
                        i += 2
            elif cmd == 'L':
                while i + 1 < len(stream) and isinstance(stream[i], (int, float)) and isinstance(stream[i + 1], (int, float)):
                    cur_x = stream[i] + dx
                    cur_y = stream[i + 1] + dy
                    points.append((cur_x, cur_y))
                    i += 2
            elif cmd == 'H':
                while i < len(stream) and isinstance(stream[i], (int, float)):
                    cur_x = stream[i] + dx
                    points.append((cur_x, cur_y))
                    i += 1
            elif cmd == 'V':
                while i < len(stream) and isinstance(stream[i], (int, float)):
                    cur_y = stream[i] + dy
                    points.append((cur_x, cur_y))
                    i += 1
            elif cmd in ('z', 'Z'):
                pass
            else:
                i += 1
        else:
            i += 1
    return points


def parse_inline_styles(style_str):
    """Parse a style string into a dictionary of key-value pairs."""
    res = {}
    if not style_str:
        return res
    parts = style_str.split(';')
    for p in parts:
        if ':' in p:
            k, v = p.split(':', 1)
            res[k.strip()] = v.strip()
    return res


def get_attr(elem, attr_name, css_dict=None, default=None):
    """Retrieve attribute values using a combined approach
(prioritizing XML attributes, followed by `style` attributes,
and finally CSS class selectors)."""
    if attr_name in elem.attrib:
        return elem.attrib[attr_name]
    style_attr = elem.attrib.get('style', '')
    if style_attr:
        styles = parse_inline_styles(style_attr)
        if attr_name in styles:
            return styles[attr_name]
    elem_class = elem.attrib.get('class', '')
    if elem_class and css_dict:
        for c in elem_class.split():
            rule_key = f".{c}"
            if rule_key in css_dict and attr_name in css_dict[rule_key]:
                return css_dict[rule_key][attr_name]
    return default


def parse_svg_to_drawio_xml(svg_path, include_ref_page=True):
    """Parse an individual SVG file and construct it
into a standard Draw.io XML string."""
    with open(svg_path, 'rb') as f:
        svg_bytes = f.read()

    tree = ET.fromstring(svg_bytes)

    # Remove namespace prefix
    for elem in tree.iter():
        if '}' in elem.tag:
            elem.tag = elem.tag.split('}', 1)[1]

    # Parsing Canvas Dimensions
    width_str = tree.attrib.get('width', '')
    height_str = tree.attrib.get('height', '')
    viewbox = tree.attrib.get('viewBox', '')

    canvas_w, canvas_h = 1600.0, 1000.0
    if viewbox:
        parts = [float(p) for p in re.split(r'[,\s]+', viewbox.strip()) if p]
        if len(parts) >= 4:
            canvas_w, canvas_h = parts[2], parts[3]
    elif width_str and height_str:
        m_w = re.search(r'([\d.]+)', width_str)
        m_h = re.search(r'([\d.]+)', height_str)
        if m_w and m_h:
            canvas_w, canvas_h = float(m_w.group(1)), float(m_h.group(1))

    title_elem = tree.find('title')
    title_text = title_elem.text if title_elem is not None and title_elem.text else os.path.splitext(os.path.basename(svg_path))[0]

    # Parsing CSS Style Definitions
    css_dict = {}
    for style_tag in tree.iter('style'):
        if style_tag.text:
            matches = re.findall(r'([.#\w-]+)\s*\{([^}]+)\}', style_tag.text)
            for sel, decl in matches:
                css_dict[sel.strip()] = parse_inline_styles(decl)

    # Analyzing Arrow Marker Definitions
    marker_types = {}
    for marker in tree.iter('marker'):
        m_id = marker.attrib.get('id', '')
        m_path = marker.find('path')
        if m_path is not None:
            m_fill = m_path.attrib.get('fill', '')
            m_d = m_path.attrib.get('d', '')
            if m_fill == 'none' or 'L8 5' in m_d or 'L 8 5' in m_d:
                marker_types[m_id] = 'open'
            else:
                marker_types[m_id] = 'block'

    # Automatically detect whether the file was exported from Visio,
    # in order to calibrate the font size baseline
    # (in Visio, 1em = 12pt/12px, whereas standard SVGs typically default to 14-16)
    is_visio = (b'schemas.microsoft.com/visio' in svg_bytes or b'Generated by Microsoft Visio' in svg_bytes)
    base_em = 12.0 if is_visio else 14.0
    min_size = 8.0 if is_visio else 10.0
    # 0. Check whether the file is an SVG containing an embedded Draw.io
    # diagram model (i.e., an "editable SVG" exported via the official Draw.io tool)
    content_attr = tree.attrib.get('content', '')
    if content_attr:
        try:
            decoded = content_attr
            if decoded.strip().startswith('%3C') or decoded.strip().startswith('%3c'):
                decoded = urllib.parse.unquote(decoded)
            if "<mxfile" in decoded:
                return decoded, decoded.count("<mxCell")
            elif "<mxGraphModel" in decoded:
                wrapped = (
                    f'<mxfile host="Electron" agent="svg2drawio" pages="1">\n'
                    f'  <diagram id="editable" name="{html.escape(title_text)}(Editable)">\n'
                    f'{decoded}\n'
                    f'  </diagram>\n'
                    f'</mxfile>'
                )
                return wrapped, wrapped.count("<mxCell")
        except Exception:
            pass

    # Collect in layers to ensure that text is always at the
    # top and avoids being obscured by rectangular cards
    shape_cells = []
    edge_cells = []
    text_cells = []
    cell_idx = 2

    # Recursively traverse SVG elements to construct Draw.io mxCells
    def process_node(elem, cur_dx=0.0, cur_dy=0.0):
        nonlocal cell_idx
        tag = elem.tag

        if tag in ('defs', 'title', 'desc', 'metadata'):
            return

        t_str = elem.attrib.get('transform', '')
        edx, edy = parse_transform(t_str)
        t_dx = cur_dx + edx
        t_dy = cur_dy + edy

        if tag in ('g', 'switch', 'a'):
            for child in elem:
                process_node(child, t_dx, t_dy)
            return

        # 1. Rectangular Elements
        if tag == 'rect':
            rx_str = get_attr(elem, 'rx', css_dict, '0')
            rx = float(rx_str) if rx_str else 0.0

            x_str = get_attr(elem, 'x', css_dict, '0')
            y_str = get_attr(elem, 'y', css_dict, '0')
            w_str = get_attr(elem, 'width', css_dict, '0')
            h_str = get_attr(elem, 'height', css_dict, '0')

            if w_str == '100%':
                x = 0.0
                w = canvas_w
            else:
                w = float(w_str)
                x = float(x_str) if x_str else 0.0

            if h_str == '100%':
                y = 0.0
                h = canvas_h
            else:
                h = float(h_str)
                y = float(y_str) if y_str else 0.0

            x += t_dx
            y += t_dy

            fill = parse_svg_color(get_attr(elem, 'fill', css_dict, '#FFFFFF'))
            stroke = parse_svg_color(get_attr(elem, 'stroke', css_dict, 'none'))
            stroke_w_str = get_attr(elem, 'stroke-width', css_dict, '1')
            stroke_w = float(stroke_w_str) if stroke_w_str else 1.0
            if stroke == 'none' or stroke_w <= 0:
                stroke = 'none'

            dash = get_attr(elem, 'stroke-dasharray', css_dict, '')
            filter_str = get_attr(elem, 'filter', css_dict, '')
            has_shadow = 'url(' in filter_str

            style_parts = ["whiteSpace=wrap", "html=1"]
            if rx > 0:
                arc_size = min(50, int((rx / min(w, h)) * 100 * 2)) if min(w, h) > 0 else 10
                if arc_size <= 0:
                    arc_size = 10
                style_parts.append("rounded=1")
                style_parts.append(f"arcSize={arc_size}")
            else:
                style_parts.append("rounded=0")

            style_parts.append(f"fillColor={fill}")
            style_parts.append(f"strokeColor={stroke}")
            if stroke != 'none' and stroke_w > 0:
                style_parts.append(f"strokeWidth={stroke_w}")
            if dash and dash != 'none':
                style_parts.append("dashed=1")
            if has_shadow:
                style_parts.append("shadow=1")

            style_str = ";".join(style_parts) + ";"
            cell_id = f"rect_{cell_idx}"
            cell_idx += 1
            shape_cells.append(
                f'<mxCell id="{cell_id}" parent="1" style="{style_str}" value="" vertex="1">\n'
                f'  <mxGeometry x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" as="geometry" />\n'
                f'</mxCell>'
            )

        # 2. Circles and Ellipses
        elif tag in ('circle', 'ellipse'):
            if tag == 'circle':
                cx = float(get_attr(elem, 'cx', css_dict, '0')) + t_dx
                cy = float(get_attr(elem, 'cy', css_dict, '0')) + t_dy
                r = float(get_attr(elem, 'r', css_dict, '0'))
                x, y, w, h = cx - r, cy - r, 2 * r, 2 * r
            else:
                cx = float(get_attr(elem, 'cx', css_dict, '0')) + t_dx
                cy = float(get_attr(elem, 'cy', css_dict, '0')) + t_dy
                rx = float(get_attr(elem, 'rx', css_dict, '0'))
                ry = float(get_attr(elem, 'ry', css_dict, '0'))
                x, y, w, h = cx - rx, cy - ry, 2 * rx, 2 * ry

            fill = parse_svg_color(get_attr(elem, 'fill', css_dict, '#000000'))
            stroke = parse_svg_color(get_attr(elem, 'stroke', css_dict, 'none'))
            style = f"ellipse;whiteSpace=wrap;html=1;aspect=fixed;fillColor={fill};strokeColor={stroke};"
            cell_id = f"circle_{cell_idx}"
            cell_idx += 1
            shape_cells.append(
                f'<mxCell id="{cell_id}" parent="1" style="{style}" value="" vertex="1">\n'
                f'  <mxGeometry x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" as="geometry" />\n'
                f'</mxCell>'
            )

        # 3. Text Primitives
        elif tag == 'text':
            lines = extract_svg_text_lines(elem)
            if not lines:
                return

            x = float(get_attr(elem, 'x', css_dict, '0')) + t_dx
            y = float(get_attr(elem, 'y', css_dict, '0')) + t_dy
            anchor = get_attr(elem, 'text-anchor', css_dict, 'start')
            fs_str = get_attr(elem, 'font-size', css_dict, '14')
            fs = parse_font_size(fs_str, default=14.0, base_em=base_em, min_size=min_size)
            fw = get_attr(elem, 'font-weight', css_dict, 'normal')
            ff = get_attr(elem, 'font-family', css_dict, 'Microsoft YaHei,SimHei,sans-serif')
            fill = parse_svg_color(get_attr(elem, 'fill', css_dict, '#000000'))
            if fill == 'none':
                fill = '#000000'

            num_lines = len(lines)
            max_line_len = max(len(l) for l in lines)
            box_h = max(fs * 1.3, num_lines * fs * 1.25)
            box_y = y - fs * 0.95
            approx_w = max(30.0, max_line_len * fs * 1.05)

            align_style = "align=left;"
            box_x = x
            if anchor == 'middle':
                align_style = "align=center;"
                box_x = x - (approx_w / 2.0)
            elif anchor == 'end':
                align_style = "align=right;"
                box_x = x - approx_w

            style_parts = [
                "text", "html=1", "strokeColor=none", "fillColor=none",
                align_style.rstrip(';'), "verticalAlign=middle", "whiteSpace=wrap",
                "rounded=0", f"fontSize={int(round(fs))}", f"fontColor={fill}",
                f"fontFamily={ff}"
            ]
            if str(fw).lower() in ('bold', '700', '800', '900'):
                style_parts.append("fontStyle=1")

            style_str = ";".join(style_parts) + ";"
            escaped_val = "&lt;br/&gt;".join(html.escape(l) for l in lines)
            cell_id = f"text_{cell_idx}"
            cell_idx += 1
            text_cells.append(
                f'<mxCell id="{cell_id}" parent="1" style="{style_str}" value="{escaped_val}" vertex="1">\n'
                f'  <mxGeometry x="{box_x:.1f}" y="{box_y:.1f}" width="{approx_w:.1f}" height="{box_h:.1f}" as="geometry" />\n'
                f'</mxCell>'
            )

        # 4. Rich Text Container (foreignObject)
        elif tag == 'foreignObject':
            raw_text = "".join(elem.itertext()).strip()
            if not raw_text or raw_text == "Text is not SVG - cannot display":
                return

            x = float(get_attr(elem, 'x', css_dict, '0')) + t_dx
            y = float(get_attr(elem, 'y', css_dict, '0')) + t_dy
            w = float(get_attr(elem, 'width', css_dict, '120'))
            h = float(get_attr(elem, 'height', css_dict, '40'))

            div = elem.find('.//{http://www.w3.org/1999/xhtml}div')
            if div is None:
                div = elem.find('.//div')
            div_style = div.attrib.get('style', '') if div is not None else ''
            styles = parse_inline_styles(div_style)

            fs = parse_font_size(styles.get('font-size', '14'), default=14.0, base_em=base_em, min_size=min_size)
            fc = parse_svg_color(styles.get('color', '#000000'))
            if fc == 'none':
                fc = '#000000'
            ff = styles.get('font-family', 'SimHei,Microsoft YaHei,sans-serif')
            ta = styles.get('text-align', 'center')
            fw = styles.get('font-weight', 'normal')

            align_val = "center"
            if ta == 'left' or 'start' in ta:
                align_val = "left"
            elif ta == 'right' or 'end' in ta:
                align_val = "right"

            style_parts = [
                "text", "html=1", "strokeColor=none", "fillColor=none",
                f"align={align_val}", "verticalAlign=middle", "whiteSpace=wrap",
                "rounded=0", f"fontSize={int(fs)}", f"fontColor={fc}",
                f"fontFamily={ff}"
            ]
            if str(fw).lower() in ('bold', '700', '800', '900'):
                style_parts.append("fontStyle=1")

            style_str = ";".join(style_parts) + ";"
            escaped_val = html.escape(raw_text)
            cell_id = f"text_{cell_idx}"
            cell_idx += 1
            text_cells.append(
                f'<mxCell id="{cell_id}" parent="1" style="{style_str}" value="{escaped_val}" vertex="1">\n'
                f'  <mxGeometry x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" as="geometry" />\n'
                f'</mxCell>'
            )

        # 5. Line Primitives
        elif tag == 'line':
            x1 = float(get_attr(elem, 'x1', css_dict, '0')) + t_dx
            y1 = float(get_attr(elem, 'y1', css_dict, '0')) + t_dy
            x2 = float(get_attr(elem, 'x2', css_dict, '0')) + t_dx
            y2 = float(get_attr(elem, 'y2', css_dict, '0')) + t_dy
            stroke = parse_svg_color(get_attr(elem, 'stroke', css_dict, '#000000'))
            stroke_w_str = get_attr(elem, 'stroke-width', css_dict, '1')
            stroke_w = float(stroke_w_str) if stroke_w_str else 1.0
            dash = get_attr(elem, 'stroke-dasharray', css_dict, '')
            m_end = get_attr(elem, 'marker-end', css_dict, '')

            m_type = 'none'
            if 'url(#' in m_end:
                mid = m_end.split('url(#')[1].split(')')[0]
                m_type = marker_types.get(mid, 'open')

            style_parts = ["edgeStyle=none", "html=1", f"strokeColor={stroke}", f"strokeWidth={stroke_w}"]
            if m_type == 'open':
                style_parts.extend(["endArrow=open", "endFill=0", "endSize=7"])
            elif m_type == 'block':
                style_parts.extend(["endArrow=block", "endFill=1", "endSize=8"])
            else:
                style_parts.append("endArrow=none")

            if dash and dash != 'none':
                style_parts.append("dashed=1")

            style_str = ";".join(style_parts) + ";"
            cell_id = f"line_{cell_idx}"
            cell_idx += 1
            edge_cells.append(
                f'<mxCell id="{cell_id}" edge="1" parent="1" style="{style_str}" value="">\n'
                f'  <mxGeometry relative="1" as="geometry">\n'
                f'    <mxPoint x="{x1:.1f}" y="{y1:.1f}" as="sourcePoint" />\n'
                f'    <mxPoint x="{x2:.1f}" y="{y2:.1f}" as="targetPoint" />\n'
                f'  </mxGeometry>\n'
                f'</mxCell>'
            )

        # 6. Path Elements (Polylines, Orthogonal Lines, Connectors)
        elif tag == 'path':
            d_str = get_attr(elem, 'd', css_dict, '')
            pts = parse_path_points(d_str, t_dx, t_dy)
            if len(pts) < 2:
                return

            stroke = parse_svg_color(get_attr(elem, 'stroke', css_dict, '#000000'))
            stroke_w_str = get_attr(elem, 'stroke-width', css_dict, '1')
            stroke_w = float(stroke_w_str) if stroke_w_str else 1.0
            dash = get_attr(elem, 'stroke-dasharray', css_dict, '')
            m_end = get_attr(elem, 'marker-end', css_dict, '')

            m_type = 'none'
            if 'url(#' in m_end:
                mid = m_end.split('url(#')[1].split(')')[0]
                m_type = marker_types.get(mid, 'open')

            style_parts = ["edgeStyle=none", "rounded=0", "html=1", f"strokeColor={stroke}", f"strokeWidth={stroke_w}"]
            if m_type == 'open':
                style_parts.extend(["endArrow=open", "endFill=0", "endSize=7"])
            elif m_type == 'block':
                style_parts.extend(["endArrow=block", "endFill=1", "endSize=8"])
            else:
                style_parts.append("endArrow=none")

            if dash and dash != 'none':
                style_parts.append("dashed=1")

            style_str = ";".join(style_parts) + ";"
            cell_id = f"path_{cell_idx}"
            cell_idx += 1

            waypoints_xml = ""
            if len(pts) > 2:
                pts_tags = "".join([f'<mxPoint x="{p[0]:.1f}" y="{p[1]:.1f}" />\n' for p in pts[1:-1]])
                waypoints_xml = f'    <Array as="points">\n{pts_tags}    </Array>\n'

            edge_cells.append(
                f'<mxCell id="{cell_id}" edge="1" parent="1" style="{style_str}" value="">\n'
                f'  <mxGeometry relative="1" as="geometry">\n'
                f'    <mxPoint x="{pts[0][0]:.1f}" y="{pts[0][1]:.1f}" as="sourcePoint" />\n'
                f'    <mxPoint x="{pts[-1][0]:.1f}" y="{pts[-1][1]:.1f}" as="targetPoint" />\n'
                f'{waypoints_xml}'
                f'  </mxGeometry>\n'
                f'</mxCell>'
            )

        # 7. Polygons and Polylines
        elif tag in ('polygon', 'polyline'):
            pts_str = get_attr(elem, 'points', css_dict, '')
            raw_pts = [float(p) for p in re.split(r'[,\s]+', pts_str.strip()) if p]
            if len(raw_pts) >= 4:
                pts = [(raw_pts[i] + t_dx, raw_pts[i + 1] + t_dy) for i in range(0, len(raw_pts) - 1, 2)]
                stroke = parse_svg_color(get_attr(elem, 'stroke', css_dict, '#000000'))
                stroke_w_str = get_attr(elem, 'stroke-width', css_dict, '1')
                stroke_w = float(stroke_w_str) if stroke_w_str else 1.0

                style_parts = ["edgeStyle=none", "rounded=0", "html=1", f"strokeColor={stroke}", f"strokeWidth={stroke_w}"]
                style_str = ";".join(style_parts) + ";"
                cell_id = f"poly_{cell_idx}"
                cell_idx += 1

                waypoints_xml = ""
                if len(pts) > 2:
                    pts_tags = "".join([f'<mxPoint x="{p[0]:.1f}" y="{p[1]:.1f}" />\n' for p in pts[1:-1]])
                    waypoints_xml = f'    <Array as="points">\n{pts_tags}    </Array>\n'

                edge_cells.append(
                    f'<mxCell id="{cell_id}" edge="1" parent="1" style="{style_str}" value="">\n'
                    f'  <mxGeometry relative="1" as="geometry">\n'
                    f'    <mxPoint x="{pts[0][0]:.1f}" y="{pts[0][1]:.1f}" as="sourcePoint" />\n'
                    f'    <mxPoint x="{pts[-1][0]:.1f}" y="{pts[-1][1]:.1f}" as="targetPoint" />\n'
                    f'{waypoints_xml}'
                    f'  </mxGeometry>\n'
                    f'</mxCell>'
                )

    # Iterate over top-level child nodes
    for child in tree:
        process_node(child)

    # Strictly follow the order of
    # "base image shape -> connecting line -> top-level text" to
    # assemble in layers to completely avoid text being blocked by cards.
    cells = shape_cells + edge_cells + text_cells

    # Assembly Page 1: Native Editable Vector Page
    page1_xml = (
        f'  <diagram id="editable" name="{html.escape(title_text)}(Editable)">\n'
        f'    <mxGraphModel dx="{int(canvas_w)}" dy="{int(canvas_h)}" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{int(canvas_w)}" pageHeight="{int(canvas_h)}" math="0" shadow="0">\n'
        f'      <root>\n'
        f'        <mxCell id="0" />\n'
        f'        <mxCell id="1" parent="0" />\n'
        + "\n".join(cells) + "\n"
        f'      </root>\n'
        f'    </mxGraphModel>\n'
        f'  </diagram>'
    )

    pages = [page1_xml]

    # Assembly Page 2: Original Base Map Reference Page
    # (Optional; enabled by default)
    if include_ref_page:
        b64_orig = base64.b64encode(svg_bytes).decode('utf-8')
        page2_xml = (
            f'  <diagram id="original-ref" name="Original Design Reference (Locked Base Image)">\n'
            f'    <mxGraphModel dx="{int(canvas_w)}" dy="{int(canvas_h)}" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{int(canvas_w)}" pageHeight="{int(canvas_h)}" math="0" shadow="0">\n'
            f'      <root>\n'
            f'        <mxCell id="0" />\n'
            f'        <mxCell id="1" parent="0" />\n'
            f'        <mxCell id="ref_bg" parent="1" style="shape=image;html=1;verticalAlign=top;verticalLabelPosition=bottom;labelBackgroundColor=#ffffff;imageAspect=1;aspect=fixed;image=data:image/svg+xml;base64,{b64_orig};editable=0;locked=1;" value="" vertex="1">\n'
            f'          <mxGeometry x="0" y="0" width="{int(canvas_w)}" height="{int(canvas_h)}" as="geometry" />\n'
            f'        </mxCell>\n'
            f'      </root>\n'
            f'    </mxGraphModel>\n'
            f'  </diagram>'
        )
        pages.append(page2_xml)

    num_pages = len(pages)
    final_xml = f'<mxfile host="Electron" agent="svg2drawio" pages="{num_pages}">\n' + "\n".join(pages) + '\n</mxfile>'
    return final_xml, len(cells)


def check_is_drawio_svg(svg_path):
    """Check whether the SVG already contains an embedded native
Draw.io model (i.e., it includes a `content` attribute that is
an `mxfile`/`mxGraphModel`)."""
    try:
        tree = ET.parse(svg_path).getroot()
        for elem in tree.iter():
            if '}' in elem.tag:
                elem.tag = elem.tag.split('}', 1)[1]
        content_attr = tree.attrib.get('content', '')
        if content_attr:
            if '<mxfile' in content_attr or '<mxGraphModel' in content_attr or '%3Cmxfile' in content_attr or '%3CmxGraphModel' in content_attr:
                return True
    except Exception:
        pass
    return False


def convert_file(svg_path, output_dir=None, out_format="both", include_ref_page=True, drawio_exe=None, verbose=False):
    """Convert a single SVG file to .drawio and/or .drawio.svg."""
    svg_path = os.path.abspath(svg_path)
    if not os.path.isfile(svg_path):
        print(f"[Error] File does not exist: {svg_path}")
        return False

    base_name = os.path.splitext(os.path.basename(svg_path))[0]
    target_dir = os.path.abspath(output_dir) if output_dir else os.path.dirname(svg_path)
    os.makedirs(target_dir, exist_ok=True)

    drawio_path = os.path.join(target_dir, f"{base_name}.drawio")
    drawio_svg_path = os.path.join(target_dir, f"{base_name}.drawio.svg")

    if verbose:
        print(f"\n[deal with] {os.path.basename(svg_path)}")

    is_native = check_is_drawio_svg(svg_path)

    try:
        xml_content, cell_count = parse_svg_to_drawio_xml(svg_path, include_ref_page=include_ref_page)
    except Exception as e:
        print(f"[Parsing failed] {svg_path}: {e}")
        return False

    # Write to a .drawio file
    with open(drawio_path, "w", encoding="utf-8") as f:
        f.write(xml_content)

    print(f"+ Editable source file generated: {os.path.basename(drawio_path)} (Number of primitives: {cell_count})")

    # Export .drawio.svg
    if out_format in ("both", "svg"):
        if is_native:
            # The input SVG is an editable SVG file exported directly from Draw.io;
            # copying it preserves 100% of the original rendering and metadata.
            if os.path.abspath(svg_path) != os.path.abspath(drawio_svg_path):
                shutil.copy2(svg_path, drawio_svg_path)
            print(f"  + Editable vector graphic generated (natively embedded for reuse): {os.path.basename(drawio_svg_path)}")
        elif not drawio_exe:
            print(f"  ! The draw.io desktop executable could not be found; skipping the generation of .drawio.svg files. You can still open .drawio files directly in Draw.io.")
        else:
            try:
                cmd = [drawio_exe, "-x", "-f", "svg", "-e", "-p", "1", "-o", drawio_svg_path, drawio_path]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
                if res.returncode == 0:
                    print(f"  + Editable vector graphic generated: {os.path.basename(drawio_svg_path)}")
                else:
                    err_msg = res.stderr.decode("utf-8", errors="ignore")[:200]
                    print(f"  ! Invoking Draw.io to export .drawio.svg resulted in a non-zero exit code ({res.returncode}): {err_msg}")
            except subprocess.TimeoutExpired:
                print(f"  ! Exporting to .drawio.svg via Draw.io timed out (20s); the desktop-based export has been automatically skipped.")
            except Exception as e:
                print(f"  ! Failed to export .drawio.svg using Draw.io: {e}")

    # If only an SVG is required and generation is successful,
    # you may choose to keep or delete the intermediate .drawio
    # file (keeping it by default is the safer option).
    return True


def collect_svg_files(inputs, recursive=False):
    """Collect all .svg files from the input list, automatically filtering out .drawio.svg files."""
    res = []
    for item in inputs:
        # Supports wildcard expansion
        expanded = glob.glob(item, recursive=recursive) if any(c in item for c in ('*', '?', '[')) else [item]
        for p in expanded:
            p = os.path.abspath(p)
            if os.path.isdir(p):
                pattern = os.path.join(p, "**", "*.svg") if recursive else os.path.join(p, "*.svg")
                for f in glob.glob(pattern, recursive=recursive):
                    if not f.endswith(".drawio.svg") and not f.endswith(".drawio"):
                        res.append(f)
            elif os.path.isfile(p):
                if p.lower().endswith(".svg") and not p.lower().endswith(".drawio.svg"):
                    res.append(p)
    # Remove duplicates while preserving order
    seen = set()
    uniq = []
    for f in res:
        if f not in seen:
            seen.add(f)
            uniq.append(f)
    return uniq


def main():
    parser = argparse.ArgumentParser(
        description="svg2drawio - Convert SVG diagrams/flowcharts into native, editable Draw.io graphics (.drawio & .drawio.svg)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Usage examples:
  python tools/svg2drawio.py architecture.svg
  python tools/svg2drawio.py path/to/*.svg -o ./dist/
  python tools/svg2drawio.py ./diagrams_dir/ -r
  python tools/svg2drawio.py input.svg --drawio-path "C:/path/to/draw.io.exe"
        """
    )
    parser.add_argument("inputs", nargs="+",
                        help="Input SVG file path, directory, or wildcard expression")
    parser.add_argument("-o", "--output-dir",
                        help="Specify the output directory (defaults to the same directory as the source SVG)")
    parser.add_argument("--format", choices=["both", "drawio", "svg"], default="both",
                        help="Output file format: both (generates both .drawio and .drawio.svg - default), drawio (only .drawio), svg (only .drawio.svg)")
    parser.add_argument("--no-ref", action="store_true",
                        help="Do not generate the reference base image for page 2 (included by default)")
    parser.add_argument("-r", "--recursive", action="store_true",
                        help="Recursively search for SVG files in subdirectories")
    parser.add_argument("--drawio-path",
                        help="Manually specify the path to the Draw.io desktop executable (draw.io.exe)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Output more detailed conversion logs")

    args = parser.parse_args()

    files = collect_svg_files(args.inputs, recursive=args.recursive)
    if not files:
        print("[Note] No matching SVG files found.")
        sys.exit(1)

    drawio_exe = find_drawio_executable(args.drawio_path)
    if drawio_exe and args.verbose:
        print(f"[Environment] Draw.io path detected: {drawio_exe}")

    print(f"============================================================")
    print(f"  svg2drawio Conversion tool: Found {len(files)} file(s) to be converted")
    print(f"============================================================")

    success_cnt = 0
    for f in files:
        ok = convert_file(
            f,
            output_dir=args.output_dir,
            out_format=args.format,
            include_ref_page=not args.no_ref,
            drawio_exe=drawio_exe,
            verbose=args.verbose
        )
        if ok:
            success_cnt += 1

    print(f"============================================================")
    print(f"  Completed: Success {success_cnt} / total {len(files)}")
    print(f"============================================================")


if __name__ == "__main__":
    main()
