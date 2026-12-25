# -*- coding: utf-8 -*-
"""生成 AgentHub 品牌图标（紫青渐变描边圆角，适配深浅背景）与微信二维码静态资源。

默认素材读取项目内 assets_brand/ 下归档的两张原图，也可通过命令行参数覆盖：
  python make_agenthub_assets.py [logo_jpg] [qr_jpg]
"""
import shutil
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent.parent
DESK = ROOT / "desktop"
ASSETS = DESK / "assets"
STATIC = DESK / "src" / "static"
OUT_DIR = ROOT / "docs" / "screenshots"

DEFAULT_LOGO = ROOT / "assets_brand" / "logo_source.jpg"
DEFAULT_QR = ROOT / "assets_brand" / "wechat_qr_source.jpg"


def build(logo_path: Path, qr_path: Path) -> None:
    for d in (ASSETS, STATIC, OUT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    bak = ASSETS / "legacy_icon_backup"
    bak.mkdir(parents=True, exist_ok=True)
    for name in ("icon.ico", "icon.png"):
        src, dst = ASSETS / name, bak / name
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)

    S = 2048
    logo = Image.open(logo_path).convert("RGB").resize((S, S), Image.Resampling.LANCZOS)
    # 圆角半径 16.8%：不伤左上角小恶魔角尖，又是漂亮的 squircle
    R = int(S * 0.168)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=R, fill=255)

    rgba = logo.convert("RGBA")
    rgba.putalpha(mask)

    # 斜向紫 -> 青渐变描边环（ring overlay，不内缩原图）
    base_g = Image.linear_gradient("L").rotate(-38, expand=False).resize((S, S), Image.Resampling.BICUBIC)
    grad = Image.composite(
        Image.new("RGBA", (S, S), (56, 189, 248, 255)),
        Image.new("RGBA", (S, S), (192, 132, 252, 255)),
        base_g,
    )
    ring_mask = Image.new("L", (S, S), 0)
    rd = ImageDraw.Draw(ring_mask)
    bw = int(S * 0.024)
    rd.rounded_rectangle([0, 0, S - 1, S - 1], radius=R, fill=255)
    rd.rounded_rectangle([bw, bw, S - 1 - bw, S - 1 - bw], radius=max(8, R - bw), fill=0)

    outer_hl = Image.new("L", (S, S), 0)
    od = ImageDraw.Draw(outer_hl)
    hw = max(2, int(S * 0.0035))
    od.rounded_rectangle([0, 0, S - 1, S - 1], radius=R, fill=255)
    od.rounded_rectangle([hw, hw, S - 1 - hw, S - 1 - hw], radius=max(8, R - hw), fill=0)

    hl_layer = Image.new("RGBA", (S, S), (232, 222, 255, 0))
    hl_layer.putalpha(outer_hl.point(lambda v: int(v * 0.65)))
    rgba.alpha_composite(hl_layer)
    grad.putalpha(ring_mask)
    rgba.alpha_composite(grad)
    master = rgba

    master.resize((256, 256), Image.Resampling.LANCZOS).save(ASSETS / "icon.png", format="PNG", optimize=True)
    sizes = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)]
    master.save(ASSETS / "icon.ico", format="ICO", sizes=sizes)
    master.resize((192, 192), Image.Resampling.LANCZOS).save(STATIC / "brand_logo.png", format="PNG", optimize=True)

    # 微信二维码：原色 RGB 等比缩放 PNG，绝不二值化或改色
    qr = Image.open(qr_path).convert("RGB").resize((420, 420), Image.Resampling.LANCZOS)
    qr.save(STATIC / "wechat_qr.png", format="PNG", optimize=True)
    print("AgentHub brand assets generated OK")


if __name__ == "__main__":
    lp = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_LOGO
    qp = Path(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_QR
    build(lp, qp)
