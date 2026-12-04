#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PPT排版引擎 v4 - 顶流对标版

基于现代发布会（Apple）、专业课件（Stanford）、现代设计（Linear）的顶流设计案例
核心改进：超大字号道具化、横向时间线、卡片化目录、渐变背景、几何装饰
"""

import json
import sys
import argparse
from pathlib import Path

from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn
from lxml import etree

# ============================================================
# 画布常量
# ============================================================
SLIDE_W = 13.333
SLIDE_H = 7.5

# ============================================================
# 工具函数
# ============================================================

def hex2rgb(h):
    h = h.lstrip('#')
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def lighten(h, f=0.85):
    h = h.lstrip('#')
    r = min(255, int(int(h[0:2], 16) + (255 - int(h[0:2], 16)) * f))
    g = min(255, int(int(h[2:4], 16) + (255 - int(h[2:4], 16)) * f))
    b = min(255, int(int(h[4:6], 16) + (255 - int(h[4:6], 16)) * f))
    return f"#{r:02X}{g:02X}{b:02X}"


def darken(h, f=0.5):
    h = h.lstrip('#')
    r = int(int(h[0:2], 16) * f)
    g = int(int(h[2:4], 16) * f)
    b = int(int(h[4:6], 16) * f)
    return f"#{r:02X}{g:02X}{b:02X}"


def set_font(run, name, size, bold=False, color=None, italic=False):
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    if color:
        run.font.color.rgb = hex2rgb(color) if isinstance(color, str) else color
    rPr = run._r.get_or_add_rPr()
    for tag in ['a:latin', 'a:ea', 'a:cs']:
        for e in rPr.findall(qn(tag)):
            rPr.remove(e)
    for tag in ['a:latin', 'a:ea', 'a:cs']:
        el = rPr.makeelement(qn(tag), {})
        el.set('typeface', name)
        rPr.append(el)


def set_alpha(shape, pct):
    spPr = shape._element.spPr
    sf = spPr.find(qn('a:solidFill'))
    if sf is not None:
        c = sf.find(qn('a:srgbClr'))
        if c is not None:
            for a in c.findall(qn('a:alpha')):
                c.remove(a)
            a = etree.SubElement(c, qn('a:alpha'))
            a.set('val', str(pct * 1000))


def set_bg_gradient(slide, color1, color2):
    """设置渐变背景"""
    bg = slide.background
    fill = bg.fill
    fill.gradient()
    fill.gradient_angle = 90
    fill.gradient_stops[0].color.rgb = hex2rgb(color1)
    fill.gradient_stops[1].color.rgb = hex2rgb(color2)


def set_bg(slide, color):
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = hex2rgb(color)


def add_rect(slide, x, y, w, h, fill, line=None, line_w=0.75):
    s = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                               Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = hex2rgb(fill)
    if line:
        s.line.color.rgb = hex2rgb(line)
        s.line.width = Pt(line_w)
    else:
        s.line.fill.background()
    return s


def add_rrect(slide, x, y, w, h, fill, line=None, line_w=0.5):
    s = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                               Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = hex2rgb(fill)
    if line:
        s.line.color.rgb = hex2rgb(line)
        s.line.width = Pt(line_w)
    else:
        s.line.fill.background()
    return s


def add_oval(slide, x, y, w, h, fill, alpha=None):
    s = slide.shapes.add_shape(MSO_SHAPE.OVAL,
                               Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = hex2rgb(fill)
    s.line.fill.background()
    if alpha is not None:
        set_alpha(s, alpha)
    return s


def add_text(slide, x, y, w, h, text, size=18, color="#000000",
             bold=False, italic=False, align=PP_ALIGN.LEFT,
             font="Microsoft YaHei", line_sp=None, anchor=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.auto_size = None
    try:
        tf.vertical_anchor = anchor
    except Exception:
        pass
    p = tf.paragraphs[0]
    p.alignment = align
    if line_sp:
        p.line_spacing = Pt(line_sp)
    run = p.add_run()
    run.text = text
    set_font(run, font, size, bold, color, italic)
    return tb


def add_line(slide, x, y, w, h, color):
    s = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                               Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = hex2rgb(color)
    s.line.fill.background()
    return s


# ============================================================
# Design Tokens v4 - 顶流对标版
# ============================================================

STYLES = {
    "black_gold": {
        "label": "交付型黑金",
        "mode": "proposal",
        "color": {
            "bg_start": "#0A0A0A",
            "bg_end": "#1A1A1A",
            "bg_light": "#141414",
            "bg_card": "#1C1C1C",
            "text_primary": "#FFFFFF",
            "text_secondary": "#A0A0A0",
            "accent_gold": "#C9A96E",
            "accent_light": "#E8D5A3",
            "divider": "#2A2A2A",
        },
        "font_spec": {
            "cover_title": 72, "chapter_num": 100, "core_word": 64,
            "point_num": 64, "data_num": 150,
            "title_h1": 48, "title_h2": 36, "title_h3": 24,
            "body_base": 16, "body_small": 13,
        },
        "spacing": {"mx": 0.8, "mt": 0.6, "gap": 0.4, "card_gap": 0.5},
    },
    "minimal_white": {
        "label": "极简商务白",
        "mode": "proposal",
        "color": {
            "bg_start": "#F8FAFC",
            "bg_end": "#E2E8F0",
            "bg_light": "#FFFFFF",
            "bg_card": "#FFFFFF",
            "text_primary": "#1E293B",
            "text_secondary": "#64748B",
            "accent_blue": "#4F46E5",
            "accent_light": "#818CF8",
            "divider": "#E2E8F0",
        },
        "font_spec": {
            "cover_title": 72, "chapter_num": 100, "core_word": 64,
            "point_num": 64, "data_num": 150,
            "title_h1": 48, "title_h2": 36, "title_h3": 24,
            "body_base": 16, "body_small": 13,
        },
        "spacing": {"mx": 1.0, "mt": 0.8, "gap": 0.5, "card_gap": 0.6},
    },
    "teaching_clear": {
        "label": "教学清晰风",
        "mode": "courseware",
        "color": {
            "bg_start": "#F0F7FF",
            "bg_end": "#E1F0FF",
            "bg_light": "#FFFFFF",
            "bg_card": "#FFFFFF",
            "text_primary": "#1A1A2E",
            "text_secondary": "#4A5568",
            "accent_blue": "#2B6CB0",
            "accent_light": "#63B3ED",
            "divider": "#BEE3F8",
            "step_red": "#E53E3E",
            "step_orange": "#DD6B20",
            "step_green": "#38A169",
        },
        "font_spec": {
            "cover_title": 72, "chapter_num": 100, "core_word": 64,
            "point_num": 64, "data_num": 150,
            "title_h1": 48, "title_h2": 36, "title_h3": 24,
            "body_base": 18, "body_small": 14,
        },
        "spacing": {"mx": 0.8, "mt": 0.6, "gap": 0.4, "card_gap": 0.5},
    },
}


def tk(style_key):
    return STYLES.get(style_key, STYLES["minimal_white"])


def C(t, key):
    return t["color"].get(key, "#000000")


def FS(t, key):
    return t["font_spec"].get(key, 18)


def SP(t, key):
    return t["spacing"].get(key, 0.5)


# ============================================================
# 顶流对标组件库
# ============================================================

def comp_page_num(slide, num, total, t):
    add_text(slide, SLIDE_W - 1.5, SLIDE_H - 0.5, 1.2, 0.4,
             f"{num}/{total}", size=10, color=C(t, "text_secondary"),
             align=PP_ALIGN.RIGHT)


def comp_title_block(slide, title, subtitle, t, y_offset=0):
    mx = SP(t, "mx")
    mt = SP(t, "mt") + y_offset
    add_text(slide, mx, mt, SLIDE_W - 2 * mx, 1.0, title,
             size=FS(t, "title_h1"), color=C(t, "text_primary"), bold=True)
    if subtitle:
        add_text(slide, mx, mt + 0.9, SLIDE_W - 2 * mx, 0.6, subtitle,
                 size=FS(t, "title_h3"), color=C(t, "text_secondary"))
    return mt + 1.5


def comp_golden(slide, text, t, y=None):
    if not text:
        return
    if y is None:
        y = SLIDE_H - 1.3
    mx = SP(t, "mx")
    add_text(slide, mx, y, SLIDE_W - 2 * mx, 0.7,
             f"\u201c {text} \u201d",
             size=FS(t, "body_base") + 2, color=C(t, "accent_blue")
             if "accent_blue" in t["color"] else C(t, "accent_gold"),
             bold=True, italic=True, align=PP_ALIGN.CENTER)


def comp_decor_circle(slide, t):
    """大号装饰圆"""
    if t["label"] == "交付型黑金":
        add_oval(slide, 8, -2, 10, 10, C(t, "accent_gold"), alpha=10)
        add_oval(slide, -3, 3, 8, 8, C(t, "accent_gold"), alpha=6)


def comp_proposed_number_cards(slide, bullets, t, y_start):
    """道具化编号卡片 - 超大数字背景+文字叠加 [自适应]"""
    mx = SP(t, "mx")
    gap = SP(t, "card_gap")
    n = len(bullets)

    # R3++ (2026-04-26) BUG FIX: 空 bullets 列表时 cols=0 → 下面 / cols 抛 ZeroDivisionError,
    # 整个渲染子进程崩溃. 用户反馈"PPT 879 行报错"就是这个. 现在: 早返, 不画就不画.
    if n == 0:
        return y_start

    # 自适应列数逻辑
    if n <= 2:
        cols = n  # 1列或2列居中
    elif n <= 4:
        cols = n  # 3列或4列
    elif n <= 6:
        cols = 3  # 5-6个用2行3列
    else:
        cols = 4  # 7-8个用2行4列

    # 计算网格行列
    rows = (n + cols - 1) // cols

    # 动态计算卡片宽度和高度
    card_w = (SLIDE_W - 2 * mx - (cols - 1) * gap) / cols
    card_h = 3.5 if rows == 1 else 3.2  # 多行时卡片略矮

    # 整体水平居中偏移
    total_w = cols * card_w + (cols - 1) * gap
    start_x = (SLIDE_W - total_w) / 2

    for i, bullet in enumerate(bullets[:8]):
        row = i // cols
        col = i % cols
        x = start_x + col * (card_w + gap)
        y = y_start + row * (card_h + gap)

        # 超大数字背景
        num_color = C(t, "accent_gold") if "accent_gold" in t["color"] else C(t, "accent_blue")
        num_bg = add_oval(slide, x + card_w / 2 - 1.0, y + 0.25, 2.0, 2.0, num_color)
        set_alpha(num_bg, 8)
        # 数字
        add_text(slide, x + card_w / 2 - 1.0, y + 0.25, 2.0, 2.0,
                 f"{i + 1}", size=FS(t, "point_num"),
                 color=num_color, bold=True, font="Georgia",
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        # 文字框
        parts = bullet.split("\uff1a", 1) if "\uff1a" in bullet else [bullet, ""]
        title, desc = parts[0], parts[1]
        add_text(slide, x + 0.3, y + 2.4, card_w - 0.6, 0.5,
                 title, size=FS(t, "title_h3"),
                 color=C(t, "text_primary"), bold=True)
        if desc:
            add_text(slide, x + 0.3, y + 2.9, card_w - 0.6, 0.5,
                     desc, size=FS(t, "body_small"),
                     color=C(t, "text_secondary"))

    total_h = rows * card_h + (rows - 1) * gap
    return y_start + total_h + 0.3


def comp_timeline(slide, steps, t, y_start):
    """横向时间线 - 大号圆点+连接线+步骤名 [自适应]"""
    mx = SP(t, "mx")
    n = len(steps)

    # R3++ (2026-04-26) BUG FIX: 空 steps 时 cols=0, 后面 i // cols 在 for 循环里
    # 不会被走到(因为列表空), 但保险起见早返.
    if n == 0:
        return

    # 自适应布局
    if n <= 3:
        gap = 2.5  # 标准3列
        rows = 1
    elif n <= 6:
        gap = 2.0  # 4-6个用2行
        rows = 2
    else:
        gap = 1.5  # 7-8个紧凑2行
        rows = 2

    cols = (n + rows - 1) // rows
    timeline_w = min(11, (cols - 1) * gap)
    start_x = (SLIDE_W - timeline_w) / 2

    # 步骤颜色
    colors = [C(t, "accent_gold")] * n if "accent_gold" in t["color"] else \
             [C(t, "accent_blue")] * n
    if "step_red" in t["color"]:
        colors = [C(t, "step_red"), C(t, "step_orange"), C(t, "step_green"),
                  C(t, "accent_blue"), C(t, "accent_light"),
                  C(t, "step_red"), C(t, "step_orange"), C(t, "step_green")]

    for i, step in enumerate(steps[:8]):
        row = i // cols
        col = i % cols
        x = start_x + col * gap
        y = y_start + row * 2.0
        sc = colors[i % len(colors)]
        parts = step.split("\uff1a", 1) if "\uff1a" in step else [step, ""]
        st, sd = parts[0], parts[1]
        # 大号圆点
        dot = add_oval(slide, x - 0.35, y + 0.25, 0.7, 0.7, sc)
        set_alpha(dot, 100)
        # 步骤号
        add_text(slide, x - 0.35, y + 0.25, 0.7, 0.7,
                 f"{i + 1}", size=20, color="#FFFFFF", bold=True,
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        # 步骤名
        add_text(slide, x - 1.0, y + 1.0, 2.0, 0.45,
                 st, size=FS(t, "title_h3"),
                 color=C(t, "text_primary"), bold=True,
                 align=PP_ALIGN.CENTER)
        # 描述
        if sd:
            add_text(slide, x - 1.0, y + 1.5, 2.0, 0.6,
                     sd, size=FS(t, "body_small"),
                     color=C(t, "text_secondary"),
                     align=PP_ALIGN.CENTER)

    return y_start + rows * 2.0 + 0.5


def comp_comparison_enhanced(slide, lt, li, rt, ri, t, y_start):
    """增强对比页 - 左右深浅对比+大号VS"""
    mx = SP(t, "mx")
    col_w = (SLIDE_W - 2 * mx - 0.8) / 2

    # 左侧（浅色背景）
    left_bg = lighten(C(t, "bg_card"), 0.05)
    add_rrect(slide, mx, y_start, col_w, 3.8, left_bg, C(t, "divider"))
    # 右侧（深色背景）
    right_bg = darken(C(t, "accent_blue"), 0.85) if "accent_blue" in t["color"] else \
               darken(C(t, "accent_gold"), 0.7)
    add_rrect(slide, mx + col_w + 0.8, y_start, col_w, 3.8, right_bg)
    # 大号VS圆圈
    vs_x = mx + col_w + 0.2
    vs_color = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")
    vs_oval = add_oval(slide, vs_x, y_start + 1.5, 0.6, 0.6, vs_color)
    set_alpha(vs_oval, 100)
    add_text(slide, vs_x, y_start + 1.5, 0.6, 0.6,
             "VS", size=16, color="#FFFFFF", bold=True,
             align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    # 左侧标题
    add_text(slide, mx + 0.5, y_start + 0.4, col_w - 1.0, 0.5,
             lt, size=FS(t, "title_h3"),
             color=C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold"),
             bold=True)
    # 右侧标题
    add_text(slide, mx + col_w + 0.8 + 0.5, y_start + 0.4, col_w - 1.0, 0.5,
             rt, size=FS(t, "title_h3"), color="#FFFFFF", bold=True)
    # 左侧列表
    for j, item in enumerate(li[:5]):
        add_text(slide, mx + 0.5, y_start + 1.0 + j * 0.5,
                 col_w - 1.0, 0.4,
                 f"\u2022 {item}", size=FS(t, "body_base"),
                 color=C(t, "text_secondary"))
    # 右侧列表
    for j, item in enumerate(ri[:5]):
        add_text(slide, mx + col_w + 0.8 + 0.5, y_start + 1.0 + j * 0.5,
                 col_w - 1.0, 0.4,
                 f"\u2022 {item}", size=FS(t, "body_base"),
                 color="#E0E0E0")
    return y_start + 4.0


def comp_definition_enhanced(slide, term, definition, t, y_start):
    """增强定义框 - 左侧彩色边框+术语大字"""
    mx = SP(t, "mx")
    box_w = SLIDE_W - 2 * mx
    accent = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")
    # 左侧彩色边框
    add_rect(slide, mx, y_start, 0.15, 2.5, accent)
    # 术语大字
    add_text(slide, mx + 0.5, y_start, box_w - 1.0, 0.6,
             term, size=FS(t, "core_word"),
             color=accent, bold=True)
    # 定义框
    def_bg = lighten(accent, 0.9)
    add_rrect(slide, mx + 0.5, y_start + 0.8, box_w - 1.0, 1.6, def_bg, C(t, "divider"))
    # 定义文字
    add_text(slide, mx + 0.8, y_start + 1.0, box_w - 1.6, 1.3,
             definition, size=FS(t, "body_base"),
             color=C(t, "text_secondary"), line_sp=FS(t, "body_base") + 10)
    return y_start + 2.8


def comp_data_proposed(slide, data_items, t, y_start):
    """超大道具化数据 - 120-180pt数字 [自适应]"""
    mx = SP(t, "mx")
    n = len(data_items)

    # R3++ (2026-04-26) BUG FIX: 空 data_items 时 if/elif 都不命中, cols 未定义 →
    # NameError 或 ZeroDivision (下面 / cols). 早返保平安.
    if n == 0:
        return y_start

    # 自适应布局
    if n == 1:
        cols = 1  # 单个居中
        gap = 0
    elif n <= 2:
        cols = 2  # 左右对称
        gap = 2.0
    elif n <= 4:
        cols = n  # 3-4个标准
        gap = 0.5
    elif n <= 6:
        cols = 3  # 5-6个2行
        gap = 0.5
    else:
        cols = 4  # 7-8个2行
        gap = 0.3

    rows = (n + cols - 1) // cols
    total_w = cols * 4.0 + (cols - 1) * gap
    start_x = (SLIDE_W - total_w) / 2

    for i, item in enumerate(data_items[:8]):
        row = i // cols
        col = i % cols
        x = start_x + col * (4.0 + gap)
        y = y_start + row * 4.5

        num = item.get("number", "")
        unit = item.get("unit", "")
        label = item.get("label", "")
        accent = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")

        # 动态数字大小
        num_size = FS(t, "data_num") if n <= 4 else FS(t, "data_num") - 20

        # 超大数字背景
        num_bg = add_oval(slide, x + 2.0, y, 4.0, 4.0, accent)
        set_alpha(num_bg, 6)
        # 数字
        add_text(slide, x + 2.0, y, 4.0, 4.0,
                 num, size=num_size,
                 color=accent, bold=True, font="Georgia",
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        # 单位
        if unit:
            add_text(slide, x, y + 4.1, 4.0, 0.4,
                     unit, size=FS(t, "title_h3"),
                     color=C(t, "text_secondary"),
                     align=PP_ALIGN.CENTER)
        # 标签
        add_text(slide, x, y + 4.5, 4.0, 0.5,
                 label, size=FS(t, "body_base"),
                 color=C(t, "text_primary"), bold=True,
                 align=PP_ALIGN.CENTER)

    total_h = rows * 4.5
    return y_start + total_h


# ============================================================
# 顶流对标页型渲染器
# ============================================================

def page_cover(slide, pg, t, pn, total):
    """封面页 - 渐变背景+超大标题+装饰圆"""
    set_bg_gradient(slide, C(t, "bg_start"), C(t, "bg_end"))
    comp_decor_circle(slide, t)
    title = pg.get("title", "")
    subtitle = pg.get("subtitle", "")
    author = pg.get("content", {}).get("author", "") or pg.get("author", "")
    accent = C(t, "accent_gold") if "accent_gold" in t["color"] else C(t, "accent_blue")
    if title:
        add_text(slide, 1.5, 2.0, 10, 2.0, title,
                 size=FS(t, "cover_title"), color=C(t, "text_primary"),
                 bold=True, line_sp=FS(t, "cover_title") + 16)
    if subtitle:
        add_text(slide, 1.5, 4.2, 8, 0.8, subtitle,
                 size=FS(t, "title_h3"), color=accent)
    if author:
        add_text(slide, 1.5, 5.5, 6, 0.5, author,
                 size=FS(t, "body_small"), color=C(t, "text_secondary"))
    add_line(slide, 1.5, 5.2, 2, 0.04, accent)


def page_chapter(slide, pg, t, pn, total):
    """章节页 - 超大章节号+章节名"""
    set_bg_gradient(slide, C(t, "bg_start"), C(t, "bg_end"))
    comp_decor_circle(slide, t)
    title = pg.get("title", "")
    subtitle = pg.get("subtitle", "")
    # 超大章节号
    accent = C(t, "accent_gold") if "accent_gold" in t["color"] else C(t, "accent_blue")
    chapter_num = str(pn - 1).zfill(2)
    num_bg = add_oval(slide, 1.5, 1.5, 2.4, 2.4, accent)
    set_alpha(num_bg, 8)
    add_text(slide, 1.5, 1.5, 2.4, 2.4, chapter_num,
             size=FS(t, "chapter_num"), color=accent, bold=True, font="Georgia",
             align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    # 章节名
    if subtitle:
        add_text(slide, 1.5, 4.2, 8, 0.6, subtitle,
                 size=FS(t, "title_h3"), color=accent)
    if title:
        add_text(slide, 1.5, 5.0, 10, 1.0, title,
                 size=FS(t, "title_h2"), color=C(t, "text_primary"), bold=True)
    add_line(slide, 1.5, 4.0, 1.5, 0.04, accent)


def page_toc(slide, pg, t, pn, total):
    """目录页 - 卡片化网格布局"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", "目录"), "", t)
    bullets = pg.get("content", {}).get("bullets", [])
    n = min(len(bullets), 6)
    card_w = (SLIDE_W - 2 * mx - 0.5) / 2
    card_h = 1.8
    gap_y = 0.3
    accent = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")

    for i, bullet in enumerate(bullets[:6]):
        row = i // 2
        col = i % 2
        x = mx + col * (card_w + 0.5)
        y_card = y + row * (card_h + gap_y)
        # 卡片
        add_rrect(slide, x, y_card, card_w, card_h,
                  C(t, "bg_card"), C(t, "divider"))
        # 序号
        add_text(slide, x + 0.3, y_card + 0.25, 1.0, 0.5,
                 f"{i + 1:02d}", size=FS(t, "title_h2"),
                 color=accent, bold=True, font="Georgia")
        # 章节标题
        add_text(slide, x + 1.2, y_card + 0.3, card_w - 1.5, 0.9,
                 bullet, size=FS(t, "body_base"),
                 color=C(t, "text_primary"), bold=True)
    comp_page_num(slide, pn, total, t)


def page_single_point(slide, pg, t, pn, total):
    """单观点页 - 超大核心词+分行文字"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    content = pg.get("content", {})
    title = pg.get("title", "")
    desc = content.get("description", "") or pg.get("subtitle", "")
    accent = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")
    # 超大核心词
    add_text(slide, mx, 1.8, SLIDE_W - 2 * mx, 2.0, title,
             size=FS(t, "core_word"), color=accent, bold=True,
             align=PP_ALIGN.CENTER, line_sp=FS(t, "core_word") + 16)
    # 分行支撑文字
    if desc:
        lines = desc.split("\n")
        for i, line in enumerate(lines[:3]):
            add_text(slide, mx, 3.8 + i * 0.5, SLIDE_W - 2 * mx, 0.5,
                     line, size=FS(t, "title_h3"),
                     color=C(t, "text_secondary"),
                     align=PP_ALIGN.CENTER)
    gs = content.get("golden_sentence", "")
    comp_golden(slide, gs, t)
    comp_page_num(slide, pn, total, t)


def page_points(slide, pg, t, pn, total):
    """多要点页 - 道具化数字卡片"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", ""), pg.get("subtitle", ""), t)
    bullets = pg.get("content", {}).get("bullets", [])
    y = comp_proposed_number_cards(slide, bullets, t, y + 0.2)
    gs = pg.get("content", {}).get("golden_sentence", "")
    comp_golden(slide, gs, t, y + 0.1)
    comp_page_num(slide, pn, total, t)


def page_comparison(slide, pg, t, pn, total):
    """对比页 - 增强对比"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", ""), pg.get("subtitle", ""), t)
    content = pg.get("content", {})
    left = content.get("left", {})
    right = content.get("right", {})
    comp_comparison_enhanced(slide,
                            left.get("title", ""), left.get("items", []),
                            right.get("title", ""), right.get("items", []),
                            t, y + 0.2)
    gs = content.get("golden_sentence", "")
    comp_golden(slide, gs, t)
    comp_page_num(slide, pn, total, t)


def page_process(slide, pg, t, pn, total):
    """流程页 - 横向时间线"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", ""), pg.get("subtitle", ""), t)
    steps = pg.get("content", {}).get("bullets", [])
    y = comp_timeline(slide, steps, t, y + 0.2)
    gs = pg.get("content", {}).get("golden_sentence", "")
    comp_golden(slide, gs, t, y + 0.1)
    comp_page_num(slide, pn, total, t)


def page_definition(slide, pg, t, pn, total):
    """定义页 - 增强定义框"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", ""), pg.get("subtitle", ""), t)
    content = pg.get("content", {})
    term = content.get("term", pg.get("title", ""))
    definition = content.get("definition", "")
    if term and definition:
        y = comp_definition_enhanced(slide, term, definition, t, y + 0.2)
    notes = content.get("notes", [])
    for note in notes[:3]:
        add_text(slide, mx + 0.3, y, SLIDE_W - 2 * mx - 0.6, 0.4,
                 f"\u2022 {note}", size=FS(t, "body_base"),
                 color=C(t, "text_secondary"))
        y += 0.5
    gs = content.get("golden_sentence", "")
    comp_golden(slide, gs, t)
    comp_page_num(slide, pn, total, t)


def page_data_highlight(slide, pg, t, pn, total):
    """数据强调页 - 超大道具化数字"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", ""), pg.get("subtitle", ""), t)
    data_items = pg.get("content", {}).get("data", [])
    comp_data_proposed(slide, data_items, t, y + 0.2)
    gs = pg.get("content", {}).get("golden_sentence", "")
    comp_golden(slide, gs, t)
    comp_page_num(slide, pn, total, t)


def page_quote(slide, pg, t, pn, total):
    """金句页"""
    set_bg_gradient(slide, C(t, "bg_start"), C(t, "bg_end"))
    comp_decor_circle(slide, t)
    accent = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")
    # 大引号
    add_text(slide, 3, 1.2, 1, 1.2, "\u201c",
             size=96, color=accent, bold=True, font="Georgia")
    # 金句
    gs = pg.get("content", {}).get("golden_sentence", "") or pg.get("title", "")
    if gs:
        add_text(slide, 2, 2.5, 9, 2.5, gs,
                 size=44, color=C(t, "text_primary"), bold=True,
                 align=PP_ALIGN.CENTER, line_sp=56)
    # 出处
    attr = pg.get("content", {}).get("attribution", "")
    if not attr:
        sub = pg.get("subtitle", "")
        if sub:
            attr = f"\u2014\u2014 {sub}"
    if attr:
        add_text(slide, 3, 5.5, 7, 0.5, attr,
                 size=FS(t, "body_base"), color=C(t, "text_secondary"),
                 align=PP_ALIGN.CENTER)
    add_line(slide, 5.5, 6.3, 2, 0.02, accent)
    set_alpha(slide.shapes[-1], 50)


def page_summary(slide, pg, t, pn, total):
    """总结页 - 同多要点"""
    set_bg(slide, C(t, "bg_light"))
    mx = SP(t, "mx")
    y = comp_title_block(slide, pg.get("title", "关键结论"), pg.get("subtitle", ""), t)
    bullets = pg.get("content", {}).get("bullets", [])
    y = comp_proposed_number_cards(slide, bullets, t, y + 0.2)
    gs = pg.get("content", {}).get("golden_sentence", "")
    comp_golden(slide, gs, t, y + 0.1)
    comp_page_num(slide, pn, total, t)


def page_closing(slide, pg, t, pn, total):
    """封底页"""
    set_bg_gradient(slide, C(t, "bg_start"), C(t, "bg_end"))
    comp_decor_circle(slide, t)
    accent = C(t, "accent_blue") if "accent_blue" in t["color"] else C(t, "accent_gold")
    add_text(slide, 2, 2.5, 9, 1.8, pg.get("title", "Thank You"),
             size=FS(t, "cover_title"), color=C(t, "text_primary"),
             bold=True, align=PP_ALIGN.CENTER)
    sub = pg.get("subtitle", "")
    if sub:
        add_text(slide, 2, 4.5, 9, 0.6, sub,
                 size=FS(t, "title_h3"), color=accent,
                 align=PP_ALIGN.CENTER)
    add_line(slide, 5.5, 5.5, 2, 0.04, accent)


# 页型注册表
PAGE_RENDERERS = {
    "cover": page_cover,
    "chapter": page_chapter,
    "toc": page_toc,
    "single_point": page_single_point,
    "three_points": lambda s, p, t, pn, tot: page_points(s, p, t, pn, tot),
    "four_points": lambda s, p, t, pn, tot: page_points(s, p, t, pn, tot),
    "comparison": page_comparison,
    "process": page_process,
    "definition": page_definition,
    "data_highlight": page_data_highlight,
    "quote": page_quote,
    "summary": page_summary,
    "closing": page_closing,
}


CONSTRAINTS = {
    "cover": {"max_title": 30, "max_bullets": 0},
    "chapter": {"max_title": 20, "max_bullets": 0},
    "toc": {"max_title": 10, "max_bullets": 6},
    "single_point": {"max_title": 30, "max_bullets": 0},
    "three_points": {"min_bullets": 1, "max_bullets": 8},
    "four_points": {"min_bullets": 1, "max_bullets": 8},
    "comparison": {"max_title": 20, "max_items": 5},
    "process": {"min_bullets": 1, "max_bullets": 8},
    "definition": {"max_title": 20, "max_bullets": 0},
    "data_highlight": {"min_data": 1, "max_data": 8},
    "quote": {"max_title": 0, "max_bullets": 0},
    "summary": {"min_bullets": 1, "max_bullets": 8},
    "closing": {"max_title": 20, "max_bullets": 0},
}

DEGRADE_MAP = {
    "four_points": "three_points",
    "three_points": "single_point",
    "data_highlight": "three_points",
    "comparison": "single_point",
    "process": "three_points",
}


def check_constraints(pg, page_type):
    c = CONSTRAINTS.get(page_type, {})
    title = pg.get("title", "")
    bullets = pg.get("content", {}).get("bullets", [])
    max_t = c.get("max_title", 50)
    if len(title) > max_t and max_t > 0:
        print(f"  [WARN] Title too long ({len(title)}>{max_t}), may overflow")
    max_b = c.get("max_bullets", 99)
    if len(bullets) > max_b and max_b > 0:
        degraded = DEGRADE_MAP.get(page_type)
        if degraded:
            print(f"  [DEGRADE] Too many bullets ({len(bullets)}>{max_b}), "
                  f"degrading {page_type} -> {degraded}")
            return False, degraded
    return True, page_type


def validate_input(data):
    if "deck" not in data:
        raise ValueError("Missing 'deck' field")
    if "pages" not in data:
        raise ValueError("Missing 'pages' field")
    deck = data["deck"]
    if "scene" not in deck:
        raise ValueError("deck missing 'scene'")
    if "style" not in deck:
        raise ValueError("deck missing 'style'")
    if deck["style"] not in STYLES:
        raise ValueError(f"Unknown style: {deck['style']}")


def generate(data, output_path, page_range=None):
    validate_input(data)
    deck = data["deck"]
    pages = data["pages"]
    total = len(pages)
    style_key = deck["style"]
    t = tk(style_key)

    if page_range:
        s, e = page_range
        s = max(1, s)
        e = min(e, total)
        pages = pages[s - 1:e]
    else:
        s = 1

    prs = Presentation()
    prs.slide_width = Inches(SLIDE_W)
    prs.slide_height = Inches(SLIDE_H)
    blank = prs.slide_layouts[6]

    for i, pg in enumerate(pages):
        pt = pg.get("page_type_hint", "single_point")
        ok, final_pt = check_constraints(pg, pt)
        renderer = PAGE_RENDERERS.get(final_pt, page_single_point)
        slide = prs.slides.add_slide(blank)
        pn = s + i
        renderer(slide, pg, t, pn, total)
        print(f"  [P{pn:02d}] {final_pt} - {pg.get('title', '(untitled)')}")

    prs.save(output_path)
    print(f"\n[OK] {output_path} ({len(pages)} pages, style={style_key})")


def main():
    p = argparse.ArgumentParser(description="PPT Engine v4")
    p.add_argument("--input", required=True, help="JSON input file")
    p.add_argument("--output", default="./output.pptx", help="Output PPTX path")
    p.add_argument("--page", type=int, help="Generate single page")
    p.add_argument("--start", type=int, help="Start page")
    p.add_argument("--end", type=int, help="End page")
    args = p.parse_args()

    path = Path(args.input)
    if not path.exists():
        print(f"[ERROR] File not found: {path}")
        sys.exit(1)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        print(f"[ERROR] Invalid JSON: {e}")
        sys.exit(1)

    pr = None
    if args.page:
        pr = (args.page, args.page)
    elif args.start or args.end:
        pr = (args.start or 1, args.end or len(data.get("pages", [])))

    generate(data, args.output, pr)


if __name__ == "__main__":
    main()
