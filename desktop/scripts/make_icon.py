# -*- coding: utf-8 -*-
"""生成 SigninHub 多尺寸应用图标 icon.ico / icon.png（抗锯齿超采样绘制）。"""
from pathlib import Path
from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent.parent / "assets"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def make_base(size: int = 1024, detailed: bool = True) -> Image.Image:
    S = size * 4
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # 数学斜向渐变：t = (x+y)/(2*N)，铺满整张方形画布，圆角蒙版裁切后边缘完整
    N = 256
    small_grad = Image.new("RGBA", (N, N))
    px = []
    c1, c2, c3 = (67, 56, 202), (124, 58, 237), (6, 182, 212)
    for y in range(N):
        for x in range(N):
            t = (x + y) / (2.0 * (N - 1))
            if t < 0.5:
                col = _lerp(c1, c2, t / 0.5)
            else:
                col = _lerp(c2, c3, (t - 0.5) / 0.5)
            px.append(col + (255,))
    small_grad.putdata(px)
    grad = small_grad.resize((S, S), Image.BICUBIC)
    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([int(S * 0.03), int(S * 0.03), int(S * 0.97), int(S * 0.97)],
                         radius=int(S * 0.23), fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)

    if detailed:
        # 柔和光晕圆
        glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        gdr = ImageDraw.Draw(glow)
        gdr.ellipse([int(S * 0.52), int(-S * 0.05), int(S * 1.1), int(S * 0.53)], fill=(255, 255, 255, 34))
        from PIL import ImageFilter
        glow = glow.filter(ImageFilter.GaussianBlur(S * 0.05))
        img.alpha_composite(glow)
        d = ImageDraw.Draw(img)

        # 白色半透明日历卡片
        x0, y0, x1, y1 = int(S * 0.19), int(S * 0.24), int(S * 0.81), int(S * 0.82)
        r = int(S * 0.11)
        card = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        cd = ImageDraw.Draw(card)
        cd.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=(255, 255, 255, 245))
        # 顶部装订条
        cd.rounded_rectangle([x0, y0, x1, y0 + int(S * 0.135)], radius=r, fill=(224, 231, 255, 255))
        cd.rectangle([x0, y0 + int(S * 0.09), x1, y0 + int(S * 0.135)], fill=(224, 231, 255, 255))
        # 两个装订环
        rw = int(S * 0.045)
        for cx in (int(S * 0.34), int(S * 0.66)):
            cd.rounded_rectangle([cx - rw, y0 - int(S * 0.06), cx + rw, y0 + int(S * 0.06)],
                                 radius=int(rw * 0.7), fill=(255, 255, 255, 255))
        img.alpha_composite(card)
        d = ImageDraw.Draw(img)

        # 签到对勾（靛蓝色粗圆角折线）
        pts = [(int(S * 0.32), int(S * 0.56)), (int(S * 0.45), int(S * 0.69)), (int(S * 0.69), int(S * 0.43))]
        w = int(S * 0.058)
        d.line(pts, fill=(79, 70, 229, 255), width=w, joint="curve")
        rr = w // 2
        for px, py in (pts[0], pts[1], pts[2]):
            d.ellipse([px - rr, py - rr, px + rr, py + rr], fill=(79, 70, 229, 255))
    else:
        # 小尺寸简化：纯大对勾高对比
        pts = [(int(S * 0.26), int(S * 0.53)), (int(S * 0.43), int(S * 0.70)), (int(S * 0.75), int(S * 0.32))]
        w = int(S * 0.10)
        d.line(pts, fill=(255, 255, 255, 255), width=w, joint="curve")
        rr = w // 2
        for px, py in pts:
            d.ellipse([px - rr, py - rr, px + rr, py + rr], fill=(255, 255, 255, 255))

    return img.resize((size, size), Image.LANCZOS)


def main():
    master = make_base(512, detailed=True)
    master.save(OUT_DIR / "icon.png")

    # 多尺寸分层：16/24/32 用简化版保证像素级清晰，48+ 用完整日历版
    small = make_base(64, detailed=False)
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    # 用包含分层位图的 ICO 保存方式（PIL 支持 append_images 或直接传 sizes）
    master.save(OUT_DIR / "icon.ico", format="ICO", sizes=ico_sizes)
    print("Saved:", OUT_DIR / "icon.ico", (OUT_DIR / "icon.ico").stat().st_size, "bytes")
    print("Saved:", OUT_DIR / "icon.png")


if __name__ == "__main__":
    main()
