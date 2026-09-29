#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
svg2drawio - SVG to Draw.io (and Draw.io Editable SVG) Converter
===============================================================

将 SVG 架构图 / 流程图批量或单文件转换为 Draw.io 原生可编辑图形文件（.drawio 及 .drawio.svg）。

核心特性：
1. 100% 原生矢量图元提取：矩形卡片、圆角、标签徽标、文本块、连接线、开放式与闭合式箭头。
2. 双页面结构：
   - 第 1 页：原生可编辑矢量图层（文本、图形、连线均可双击自由修改）。
   - 第 2 页：原始设计底图参考（锁定图层，方便 1:1 对照比对）。
3. 自动生成 .drawio.svg：利用本地 Draw.io 桌面端导出内嵌 mxfile 模型的正式 editable SVG。
4. 离线零依赖：仅使用 Python 标准库（ElementTree、re、html、base64、subprocess），无需第三方 Python 包。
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

# 确保在 Windows 控制台下输出中文正常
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
    """自动查找本地 draw.io.exe 安装路径。"""
    if custom_path and os.path.isfile(custom_path):
        return custom_path

    env_path = os.environ.get("DRAWIO_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path

    # PATH 环境变量检查
    which_drawio = shutil.which("draw.io") or shutil.which("drawio")
    if which_drawio:
        return which_drawio

    # Windows 常见默认安装路径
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
    """规范化解析 SVG 颜色值。"""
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
    """规范化解析字号，支持 px, pt, em, rem, %，支持 Visio 等工程软件字号校准与防隐形字。"""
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
    # 保证字号永远不小于 min_size 像素，避免 0px 或极小字体导致的文字不可见
    return max(min_size, val)


def extract_svg_text_lines(elem):
    """提取 SVG text 节点的各行文本，精确识别 tspan 换行结构与行内文本。"""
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
        # 如果 tspan 声明了 dy、y 或为首行，则视为新行；否则拼接同行
        if ts.attrib.get('dy') or ts.attrib.get('y') or not lines:
            lines.append(txt)
        else:
            lines[-1] = f"{lines[-1]} {txt}" if lines else txt

        if ts.tail and ts.tail.strip():
            lines.append(ts.tail.strip())

    return [l for l in lines if l and l != "Text is not SVG - cannot display"]



def parse_transform(transform_str):
    """解析 SVG 变换（支持 translate(dx, dy)）。"""
    if not transform_str:
        return 0.0, 0.0
    dx, dy = 0.0, 0.0
    m = re.search(r'translate\(\s*([-\d.]+)(?:[,\s]+([-\d.]+))?\s*\)', transform_str)
    if m:
        dx = float(m.group(1))
        dy = float(m.group(2)) if m.group(2) else 0.0
    return dx, dy


def parse_path_points(d_str, dx=0.0, dy=0.0):
    """从 piecewise 线性路径提取控制点序列（支持 M, L, H, V, Z）。"""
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
    """解析 style 字符串为键值字典。"""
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
    """综合获取属性值（优先 XML 属性，其次 style，最后 CSS 类选择器）。"""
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
    """将单个 SVG 文件解析并构建为 Draw.io 标准 XML 字符串。"""
    with open(svg_path, 'rb') as f:
        svg_bytes = f.read()

    tree = ET.fromstring(svg_bytes)

    # 去除命名空间前缀
    for elem in tree.iter():
        if '}' in elem.tag:
            elem.tag = elem.tag.split('}', 1)[1]

    # 解析画布尺寸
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

    # 解析 CSS 样式定义
    css_dict = {}
    for style_tag in tree.iter('style'):
        if style_tag.text:
            matches = re.findall(r'([.#\w-]+)\s*\{([^}]+)\}', style_tag.text)
            for sel, decl in matches:
                css_dict[sel.strip()] = parse_inline_styles(decl)

    # 分析 Arrow Marker 定义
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

    # 智能识别是否为 Visio 导出文件，用于字号基准校准（Visio 1em=12pt/12px，普通 SVG 默认 14~16）
    is_visio = (b'schemas.microsoft.com/visio' in svg_bytes or b'Generated by Microsoft Visio' in svg_bytes)
    base_em = 12.0 if is_visio else 14.0
    min_size = 8.0 if is_visio else 10.0
    # 0. 检查是否为已内嵌 Draw.io 图表模型的 SVG 文件（Draw.io 官方导出的 editable SVG）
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
                    f'  <diagram id="editable" name="{html.escape(title_text)}（可编辑）">\n'
                    f'{decoded}\n'
                    f'  </diagram>\n'
                    f'</mxfile>'
                )
                return wrapped, wrapped.count("<mxCell")
        except Exception:
            pass

    # 分层收集，确保文本始终位于顶层，避免被矩形卡片遮挡
    shape_cells = []
    edge_cells = []
    text_cells = []
    cell_idx = 2

    # 递归遍历 SVG 图元，构建 Draw.io mxCell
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

        # 1. 矩形元素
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

        # 2. 圆形与椭圆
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

        # 3. 文本图元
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

        # 4. 富文本容器 (foreignObject)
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

        # 5. 直线图元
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

        # 5. 路径图元（折线、正交线、连接线）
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

        # 6. 多边形与折线 (polygon / polyline)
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

    # 遍历顶层子节点
    for child in tree:
        process_node(child)

    # 严格按照“底图形状 -> 连接线 -> 顶层文字”顺序分层组装，彻底避免文本被卡片遮挡
    cells = shape_cells + edge_cells + text_cells

    # 组装第 1 页：原生可编辑矢量页面
    page1_xml = (
        f'  <diagram id="editable" name="{html.escape(title_text)}（可编辑）">\n'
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

    # 组装第 2 页：原始底图参考页面（可选，默认开启）
    if include_ref_page:
        b64_orig = base64.b64encode(svg_bytes).decode('utf-8')
        page2_xml = (
            f'  <diagram id="original-ref" name="原始设计参考（锁定底图）">\n'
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
    """检查 SVG 是否已经内嵌原生 Draw.io 模型 (包含 content 属性且为 mxfile/mxGraphModel)。"""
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
    """转换单个 SVG 文件为 .drawio 和/或 .drawio.svg。"""
    svg_path = os.path.abspath(svg_path)
    if not os.path.isfile(svg_path):
        print(f"[错误] 文件不存在: {svg_path}")
        return False

    base_name = os.path.splitext(os.path.basename(svg_path))[0]
    target_dir = os.path.abspath(output_dir) if output_dir else os.path.dirname(svg_path)
    os.makedirs(target_dir, exist_ok=True)

    drawio_path = os.path.join(target_dir, f"{base_name}.drawio")
    drawio_svg_path = os.path.join(target_dir, f"{base_name}.drawio.svg")

    if verbose:
        print(f"\n[处理] {os.path.basename(svg_path)}")

    is_native = check_is_drawio_svg(svg_path)

    try:
        xml_content, cell_count = parse_svg_to_drawio_xml(svg_path, include_ref_page=include_ref_page)
    except Exception as e:
        print(f"[解析失败] {svg_path}: {e}")
        return False

    # 写入 .drawio 文件
    with open(drawio_path, "w", encoding="utf-8") as f:
        f.write(xml_content)

    print(f"  ✓ 已生成可编辑源文件: {os.path.basename(drawio_path)} (图元数: {cell_count})")

    # 导出 .drawio.svg
    if out_format in ("both", "svg"):
        if is_native:
            # 输入 SVG 本身即为 Draw.io 官方导出的可编辑 SVG，直接复制保持 100% 原始渲染和元数据
            if os.path.abspath(svg_path) != os.path.abspath(drawio_svg_path):
                shutil.copy2(svg_path, drawio_svg_path)
            print(f"  ✓ 已生成可编辑矢量图 (原生内嵌复用): {os.path.basename(drawio_svg_path)}")
        elif not drawio_exe:
            print(f"  ! 未找到 draw.io 桌面端可执行程序，跳过 .drawio.svg 生成。您仍可直接在 Draw.io 中打开 .drawio 文件。")
        else:
            try:
                cmd = [drawio_exe, "-x", "-f", "svg", "-e", "-p", "1", "-o", drawio_svg_path, drawio_path]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
                if res.returncode == 0:
                    print(f"  ✓ 已生成可编辑矢量图: {os.path.basename(drawio_svg_path)}")
                else:
                    err_msg = res.stderr.decode("utf-8", errors="ignore")[:200]
                    print(f"  ! 调用 Draw.io 导出 .drawio.svg 退出码非零 ({res.returncode}): {err_msg}")
            except subprocess.TimeoutExpired:
                print(f"  ! 调用 Draw.io 导出 .drawio.svg 超时 (20s)，已自动跳过桌面端导出。")
            except Exception as e:
                print(f"  ! 调用 Draw.io 导出 .drawio.svg 失败: {e}")

    # 如果仅要求 svg 且生成成功，可根据需求保留或删除中间 .drawio（默认保留更稳妥）
    return True


def collect_svg_files(inputs, recursive=False):
    """收集输入列表中的所有 .svg 文件，自动过滤 .drawio.svg。"""
    res = []
    for item in inputs:
        # 支持通配符展开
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
    # 去重并保持顺序
    seen = set()
    uniq = []
    for f in res:
        if f not in seen:
            seen.add(f)
            uniq.append(f)
    return uniq


def main():
    parser = argparse.ArgumentParser(
        description="svg2drawio - 将 SVG 架构图/流程图转为 Draw.io 原生可编辑图形 (.drawio & .drawio.svg)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python tools/svg2drawio.py architecture.svg
  python tools/svg2drawio.py path/to/*.svg -o ./dist/
  python tools/svg2drawio.py ./diagrams_dir/ -r
  python tools/svg2drawio.py input.svg --drawio-path "C:/path/to/draw.io.exe"
        """
    )
    parser.add_argument("inputs", nargs="+", help="输入的 SVG 文件路径、目录或通配符表达式")
    parser.add_argument("-o", "--output-dir", help="指定输出目录（默认输出到与源 SVG 相同目录）")
    parser.add_argument("--format", choices=["both", "drawio", "svg"], default="both",
                        help="输出文件格式: both (同时生成 .drawio 与 .drawio.svg, 默认), drawio (仅 .drawio), svg (仅 .drawio.svg)")
    parser.add_argument("--no-ref", action="store_true", help="不生成第2页的原始底图参考页面（默认包含）")
    parser.add_argument("-r", "--recursive", action="store_true", help="递归搜索子目录下的 SVG 文件")
    parser.add_argument("--drawio-path", help="手动指定 Draw.io 桌面端可执行程序路径 (draw.io.exe)")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出更详细的转换日志")

    args = parser.parse_args()

    files = collect_svg_files(args.inputs, recursive=args.recursive)
    if not files:
        print("[提示] 未找到符合条件的 SVG 文件。")
        sys.exit(1)

    drawio_exe = find_drawio_executable(args.drawio_path)
    if drawio_exe and args.verbose:
        print(f"[环境] 检测到 Draw.io 路径: {drawio_exe}")

    print(f"============================================================")
    print(f"  svg2drawio 转换工具: 共找到 {len(files)} 个待转换文件")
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
    print(f"  完成: 成功 {success_cnt} / 总数 {len(files)}")
    print(f"============================================================")


if __name__ == "__main__":
    main()
