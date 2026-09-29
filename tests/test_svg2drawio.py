# -*- coding: utf-8 -*-
"""Unit tests for tools/svg2drawio.py"""

import os
import tempfile
import importlib.util
from pathlib import Path
import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "svg2drawio.py"
SPEC = importlib.util.spec_from_file_location("svg2drawio", MODULE_PATH)
svg2drawio = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(svg2drawio)

parse_svg_to_drawio_xml = svg2drawio.parse_svg_to_drawio_xml
parse_path_points = svg2drawio.parse_path_points
parse_transform = svg2drawio.parse_transform
parse_svg_color = svg2drawio.parse_svg_color
find_drawio_executable = svg2drawio.find_drawio_executable


def test_parse_svg_color():
    assert parse_svg_color("#FFFFFF") == "#FFFFFF"
    assert parse_svg_color("white") == "#FFFFFF"
    assert parse_svg_color("black") == "#000000"
    assert parse_svg_color("none") == "none"
    assert parse_svg_color("") == "none"


def test_parse_transform():
    assert parse_transform("translate(10, 20)") == (10.0, 20.0)
    assert parse_transform("translate(15.5 -30.2)") == (15.5, -30.2)
    assert parse_transform("translate(25)") == (25.0, 0.0)
    assert parse_transform("") == (0.0, 0.0)


def test_parse_path_points():
    pts = parse_path_points("M 10 20 L 30 40 L 50 60")
    assert len(pts) == 3
    assert pts[0] == (10.0, 20.0)
    assert pts[1] == (30.0, 40.0)
    assert pts[2] == (50.0, 60.0)


def test_parse_simple_svg():
    sample_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600" viewBox="0 0 800 600">
      <title>Test Diagram</title>
      <rect x="50" y="50" width="200" height="100" rx="10" fill="#EAF2FF" stroke="#2463C5" stroke-width="2"/>
      <text x="150" y="105" font-size="18" text-anchor="middle" fill="#14243A">测试卡片</text>
      <line x1="250" y1="100" x2="350" y2="100" stroke="#2463C5" stroke-width="2"/>
    </svg>"""

    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False, encoding="utf-8") as f:
        f.write(sample_svg)
        tmp_path = f.name

    try:
        xml_content, cell_count = parse_svg_to_drawio_xml(tmp_path, include_ref_page=True)
        assert "<mxfile" in xml_content
        assert 'name="Test Diagram（可编辑）"' in xml_content
        assert 'name="原始设计参考（锁定底图）"' in xml_content
        assert cell_count >= 3
        assert "测试卡片" in xml_content
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_find_drawio():
    exe = find_drawio_executable()
    if exe:
        assert os.path.isfile(exe)


def test_parse_font_size():
    parse_font_size = svg2drawio.parse_font_size
    assert parse_font_size("16px") == 16.0
    assert parse_font_size("12pt") == pytest.approx(12 * 1.333, rel=1e-2)
    # 0.833em should be scaled from 16px base and clamped >= 11
    assert parse_font_size("0.833em") >= 11.0
    # extremely small font-size should clamp to at least 11.0
    assert parse_font_size("0px") == 11.0
    assert parse_font_size("2px") == 11.0


def test_parse_foreignobject_text():
    sample_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600">
      <foreignObject x="100" y="100" width="200" height="50">
        <div xmlns="http://www.w3.org/1999/xhtml" style="font-size: 14px; color: #333333;">富文本卡片标题</div>
      </foreignObject>
      <text>Text is not SVG - cannot display</text>
    </svg>"""
    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False, encoding="utf-8") as f:
        f.write(sample_svg)
        tmp_path = f.name
    try:
        xml_content, cell_count = parse_svg_to_drawio_xml(tmp_path, include_ref_page=False)
        assert "富文本卡片标题" in xml_content
        assert "Text is not SVG - cannot display" not in xml_content
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_check_is_drawio_svg():
    check_is_drawio_svg = svg2drawio.check_is_drawio_svg
    svg_with_content = '<svg xmlns="http://www.w3.org/2000/svg" content="&lt;mxfile&gt;&lt;/mxfile&gt;"></svg>'
    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False, encoding="utf-8") as f:
        f.write(svg_with_content)
        tmp_path = f.name
    try:
        assert check_is_drawio_svg(tmp_path) is True
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_multiline_tspan_and_wrapping():
    sample_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600">
      <text x="50" y="50" font-size="12">
        <tspan>第一行标题</tspan>
        <tspan dy="1.2em" x="50">第二行内容说明</tspan>
      </text>
    </svg>"""
    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False, encoding="utf-8") as f:
        f.write(sample_svg)
        tmp_path = f.name
    try:
        xml_content, cell_count = parse_svg_to_drawio_xml(tmp_path, include_ref_page=False)
        assert "第一行标题&lt;br/&gt;第二行内容说明" in xml_content or "第一行标题<br/>第二行内容说明" in xml_content
        assert "whiteSpace=wrap" in xml_content
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


