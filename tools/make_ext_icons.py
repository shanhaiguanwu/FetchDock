# -*- coding: utf-8 -*-
"""生成浏览器扩展图标（ICON/16/32/48/128 PNG）。
用法：D:/Dev/Path/Python/python.exe tools/make_ext_icons.py
（依赖 Pillow；生成到 browser_ext/icons/）
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "..", "browser_ext", "icons")
SIZES = (16, 32, 48, 128)

BLUE = (47, 111, 245, 255)
WHITE = (255, 255, 255, 255)


def make_icon(size):
    """圆角方形蓝底 + 白色下载箭头；4 倍超采样后缩小抗锯齿。"""
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 圆角方形底
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.23), fill=BLUE)

    # 箭杆
    d.rectangle([int(s * 0.44), int(s * 0.15), int(s * 0.56), int(s * 0.50)],
                fill=WHITE)
    # 箭头三角
    d.polygon([(int(s * 0.27), int(s * 0.44)),
               (int(s * 0.73), int(s * 0.44)),
               (int(s * 0.50), int(s * 0.75))], fill=WHITE)
    # 底座横条
    d.rounded_rectangle([int(s * 0.26), int(s * 0.80),
                         int(s * 0.74), int(s * 0.91)],
                        radius=int(s * 0.035), fill=WHITE)

    return img.resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for size in SIZES:
        path = os.path.join(OUT_DIR, "icon%d.png" % size)
        make_icon(size).save(path, "PNG")
        print("已生成", os.path.relpath(path, os.path.join(HERE, "..")))


if __name__ == "__main__":
    main()
