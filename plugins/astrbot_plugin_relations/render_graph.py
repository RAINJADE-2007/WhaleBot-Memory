"""把 GraphStore 里的人/边画成 PNG（/关系 出图 用）。

只依赖 Pillow：AstrBot 镜像里一般已有（表情包/头像插件也在用）。
graph.py 仍然保持纯标准库，出图逻辑单独放这里。
"""

from __future__ import annotations

import math
import os
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1600, 1260
BG_TOP, BG_BOTTOM = (9, 14, 27), (16, 25, 43)
TEXT = (232, 238, 252)
MUTED = (151, 163, 189)
DIM = (108, 120, 146)
OWNER = (59, 130, 246)
OWNER_RING = (147, 197, 253)
NODE = (109, 40, 217)
NODE_RING = (196, 181, 253)
ISOLATED = (71, 85, 105)
ISOLATED_RING = (148, 163, 184)
RED = (248, 113, 113)
LINE = (167, 139, 250)

_FONT_CANDIDATES = [
    os.environ.get("RELATIONS_FONT", ""),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/arphic/ukai.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
]


def _font_path() -> str:
    for path in _FONT_CANDIDATES:
        if path and Path(path).exists():
            return path
    raise RuntimeError("找不到中文字体，无法出图；可用 RELATIONS_FONT 指定字体路径")


def _font(size: int):
    return ImageFont.truetype(_font_path(), size)


class Canvas:
    def __init__(self):
        self.img = Image.new("RGB", (W, H), BG_TOP)
        self.draw = ImageDraw.Draw(self.img)
        for y in range(H):
            t = y / max(1, H - 1)
            self.draw.line(
                [(0, y), (W, y)],
                fill=tuple(int(BG_TOP[i] * (1 - t) + BG_BOTTOM[i] * t)
                           for i in range(3)))
        for x in range(0, W, 48):
            self.draw.line([(x, 0), (x, H)], fill=(19, 29, 48), width=1)
        for y in range(0, H, 48):
            self.draw.line([(0, y), (W, y)], fill=(19, 29, 48), width=1)

    def text_len(self, text, font):
        return self.draw.textlength(text, font=font)

    def clip(self, text, font, max_width):
        if self.text_len(text, font) <= max_width:
            return text
        out = ""
        for ch in text:
            if self.text_len(out + ch + "…", font) > max_width:
                break
            out += ch
        return (out + "…") if out else text[:1]

    def wrap(self, text, font, max_width):
        lines, cur = [], ""
        for ch in text:
            if self.text_len(cur + ch, font) <= max_width:
                cur += ch
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
        return lines

    def glow(self, p1, p2, color, width, alpha=60):
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        d.line([p1, p2], fill=color + (alpha,), width=width + 14)
        self.img.paste(
            Image.alpha_composite(self.img.convert("RGBA"), layer).convert("RGB"),
            (0, 0))

    def dashed(self, p1, p2, color, width=3, dash=10, gap=8):
        x1, y1 = p1
        x2, y2 = p2
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy)
        if dist == 0:
            return
        ux, uy = dx / dist, dy / dist
        t = 0.0
        while t < dist:
            a = (x1 + ux * t, y1 + uy * t)
            b = (x1 + ux * min(t + dash, dist), y1 + uy * min(t + dash, dist))
            self.draw.line([a, b], fill=color, width=width)
            t += dash + gap

    def arrow(self, tip, direction, color, size=14):
        tx, ty = tip
        dx, dy = direction
        perp = (-dy, dx)
        p2 = (tx - dx * size + perp[0] * size * 0.55,
              ty - dy * size + perp[1] * size * 0.55)
        p3 = (tx - dx * size - perp[0] * size * 0.55,
              ty - dy * size - perp[1] * size * 0.55)
        self.draw.polygon([tip, p2, p3], fill=color)

    def pill(self, cx, cy, text, font, fill=(21, 31, 52),
             outline=(52, 65, 90), color=TEXT):
        text = self.clip(text, font, 360)
        w = self.text_len(text, font)
        h = font.size
        self.draw.rounded_rectangle(
            [cx - w / 2 - 13, cy - h / 2 - 7, cx + w / 2 + 13, cy + h / 2 + 7],
            radius=11, fill=fill, outline=outline, width=1)
        self.draw.text((cx, cy), text, font=font, fill=color, anchor="mm")


def render_graph(store, out_path, owner_qq: str = "", limit: int = 20) -> dict:
    data = store.export_graph(owner_qq=owner_qq, limit=limit)
    nodes = data["nodes"]
    edges = data["edges"]
    stats = data["stats"]
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cv = Canvas()
    draw = cv.draw
    font_title = _font(44)
    font_sub = _font(21)
    font_node = _font(26)
    font_node_small = _font(17)
    font_edge = _font(17)
    font_legend = _font(16)
    font_footer = _font(15)

    # 标题
    draw.text((70, 54), "大肥鱼 · 人际关系图", font=font_title, fill=TEXT)
    sub = (f"{stats.get('persons_shown', 0)} 人 / "
           f"{stats.get('edges_shown', 0)} 条关系 / "
           f"{stats.get('disputed', 0)} 条分歧")
    if stats.get("truncated"):
        sub += f"（只画前 {stats.get('persons_shown')} 人）"
    draw.text((70, 116), sub, font=font_sub, fill=MUTED)
    draw.line([(70, 160), (1530, 160)], fill=(31, 44, 68), width=2)

    if not nodes:
        draw.text((W / 2, H / 2), "还没有人。让好友先来说句话。",
                  font=_font(30), fill=MUTED, anchor="mm")
        cv.img.save(out_path, "PNG")
        return stats

    # 选中心：主人优先，否则度数最高
    center = next((n for n in nodes if n.get("is_owner")), None)
    if center is None:
        center = max(nodes, key=lambda n: (n["degree"], n["last_seen"]))
    others = [n for n in nodes if n["id"] != center["id"]]

    cx, cy = 800, 680
    count = max(1, len(others))
    ring_r = 380 if count <= 6 else (410 if count <= 12 else 440)
    node_r = 72 if center else 52
    other_r = 52 if count <= 8 else (44 if count <= 14 else 38)

    pos = {center["id"]: (cx, cy)}
    for i, n in enumerate(others):
        angle = math.radians(-90 + i * 360.0 / count)
        pos[n["id"]] = (cx + ring_r * math.cos(angle),
                        cy + ring_r * math.sin(angle))

    # 边
    def edge_points(a, b):
        x1, y1 = pos[a]
        x2, y2 = pos[b]
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy) or 1
        ux, uy = dx / dist, dy / dist
        r1 = node_r if a == center["id"] else other_r
        r2 = node_r if b == center["id"] else other_r
        return ((x1 + ux * r1, y1 + uy * r1),
                (x2 - ux * r2, y2 - uy * r2), (ux, uy))

    show_labels = len(edges) <= 14
    for edge in edges:
        if edge["a"] not in pos or edge["b"] not in pos:
            continue
        p1, p2, u = edge_points(edge["a"], edge["b"])
        disputed = edge["disputed"]
        low = edge["confidence"] <= 2
        if disputed:
            cv.dashed(p1, p2, RED, width=3, dash=9, gap=7)
            color = RED
        elif low:
            cv.dashed(p1, p2, DIM, width=3, dash=8, gap=8)
            color = DIM
        else:
            cv.glow(p1, p2, LINE, 4, alpha=45)
            draw.line([p1, p2], fill=LINE, width=4)
            color = LINE
        if not edge["symmetric"]:
            cv.arrow(p2, u, color, 13)
        if show_labels:
            mx = (p1[0] + p2[0]) / 2
            my = (p1[1] + p2[1]) / 2
            label = edge["rel"] + ("（分歧）" if disputed else "")
            cv.pill(mx, my, label, font_edge,
                    outline=RED if disputed else (52, 65, 90),
                    color=RED if disputed else TEXT)

    # 节点
    for n in nodes:
        x, y = pos[n["id"]]
        r = node_r if n["id"] == center["id"] else other_r
        isolated = n["degree"] == 0
        fill = OWNER if n.get("is_owner") else (ISOLATED if isolated else NODE)
        ring = OWNER_RING if n.get("is_owner") else (
            ISOLATED_RING if isolated else NODE_RING)
        # 光晕
        layer = Image.new("RGBA", cv.img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        for rr, alpha in ((r + 26, 22), (r + 16, 34), (r + 8, 46)):
            d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=ring + (alpha,))
        cv.img.paste(
            Image.alpha_composite(cv.img.convert("RGBA"), layer).convert("RGB"),
            (0, 0))
        draw.ellipse([x - r, y - r, x + r, y + r], fill=fill, outline=ring, width=3)
        if isolated:
            for start in range(0, 360, 24):
                draw.arc([x - r - 8, y - r - 8, x + r + 8, y + r + 8],
                         start=start, end=start + 13, fill=ring, width=2)
        name = cv.clip(n["name"] or str(n["qq"] or "?"), font_node, r * 2.4)
        initial = name if len(name) <= 2 else name[:1]
        draw.text((x, y - 1), initial,
                  font=_font(40 if len(initial) > 1 else
                             (54 if n["id"] == center["id"] else 40)),
                  fill=(255, 255, 255), anchor="mm")

        # 标签放到远离圆心的一侧：上半圈放上面，下半圈放下面
        label_above = y < cy - 20
        ty = y - r - 30 if label_above else y + r + 26
        qq = f"QQ {n['qq']}" if n["qq"] else "未绑定 QQ"
        if n["id"] == center["id"]:
            # 圆心的人向外辐射很多边，标签下面垫一块底色，免得连线穿过字
            tw = max(cv.text_len(name, font_node), cv.text_len(qq, font_node_small))
            draw.rounded_rectangle([x - tw / 2 - 12, ty - 18,
                                    x + tw / 2 + 12, ty + 30],
                                   radius=10, fill=(12, 19, 35),
                                   outline=(31, 44, 68), width=1)
        draw.text((x, ty), name, font=font_node, fill=TEXT, anchor="mm")
        draw.text((x, ty + (-24 if label_above else 24)), qq,
                  font=font_node_small, fill=MUTED, anchor="mm")
        if isolated:
            draw.text((x, ty + (-46 if label_above else 46)),
                      "暂无关系", font=font_node_small, fill=ISOLATED_RING,
                      anchor="mm")

    # 图例（右上）
    lx, ly = 1110, 58
    draw.rounded_rectangle([lx, ly, 1530, 170], radius=14,
                           fill=(15, 24, 41), outline=(34, 49, 74), width=1)
    draw.text((lx + 18, ly + 12), "怎么读", font=_font(17), fill=TEXT)
    draw.line([(lx + 18, ly + 50), (lx + 58, ly + 50)], fill=LINE, width=4)
    draw.text((lx + 70, ly + 40), "已确认关系", font=font_legend, fill=MUTED)
    cv.dashed((lx + 18, ly + 78), (lx + 58, ly + 78), RED, width=3, dash=7, gap=5)
    draw.text((lx + 70, ly + 68), "说法不一致（不注入）", font=font_legend, fill=MUTED)
    cv.dashed((lx + 18, ly + 106), (lx + 58, ly + 106), ISOLATED_RING,
              width=3, dash=5, gap=4)
    draw.text((lx + 70, ly + 96), "暂无关系 / 未绑定", font=font_legend, fill=MUTED)

    # 底部说明
    footer = (f"数据源：{store.path} · 生成："
              f"{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    if stats.get("truncated"):
        footer += " · 节点过多，仅显示度数/最近活跃靠前的人"
    draw.text((70, H - 34), footer, font=font_footer, fill=DIM)

    cv.img.save(out_path, "PNG")
    return stats
