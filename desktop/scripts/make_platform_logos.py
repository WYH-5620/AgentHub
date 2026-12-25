import io, json, base64, pathlib, shutil
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
CAND = ROOT / "desktop" / "scripts" / "logo_candidates"
ARCH = ROOT / "assets_brand" / "platform_logos"
ARCH.mkdir(parents=True, exist_ok=True)
OUT = ROOT / "desktop" / "src" / "static" / "logos"
OUT.mkdir(parents=True, exist_ok=True)

# (key, source_file_in_cand_or_path, archived_name, source_url, mode, inner_ratio)
SPEC = [
    ("workbuddy", CAND / "workbuddy" / "wb_icon_560.svg", "workbuddy_official_icon.svg", "https://download.codebuddy.ai/web/workbuddy-ai/0089b4928d9b3ee63d73a586194a94eda9b7f1dc/assets/workbuddy-CSL5_INX.svg (viewBox 0 0 560 560)", "full_svg", 1.0),
    ("doubao", CAND / "doubao" / "extra_avatar_red_v2_180x180.png", "doubao_official_avatar.png", "https://lf-flow-web-cdn.doubao.com/obj/flow-doubao/doubao/doubao_avatar_red_v2.png", "full_png", 1.0),
    ("teleagent", CAND / "teleagent" / "cand_02.svg", "teleagent_official_logo.svg", "https://ta.teleai.com.cn/favicon-ta-v2.svg", "mark_transparent", 0.94),
    ("raccoon", CAND / "raccoon" / "cand_01.svg", "raccoon_official_logo.svg", "https://xiaohuanxiong.com/favicon.svg", "mark_white_tile", 0.66),
    ("loomy", CAND / "loomy" / "cand_01_512x512.png", "loomy_official_icon.png", "https://loomy.xunfei.cn/icon.png", "full_png", 1.0),
    ("astudio", CAND / "astudio" / "cand_00.svg", "astudio_official_logo.svg", "https://agent.xfyun.cn/studio-portal/assets/logo-B-DIhbmk.svg", "mark_transparent", 0.96),
    ("trae", CAND / "trae" / "cand_00_48x48.png", "trae_official_favicon.png", "https://lf-cdn.trae.com.cn/obj/trae-com-cn/trae_website_prod_cn/favicon.png", "native_png", 1.0),
    ("qoder", CAND / "qoder" / "cand_00.svg", "qoder_official_logo.svg", "https://qoder.com/favIcon.svg", "full_svg", 1.0),
    ("minimax", CAND / "minimax" / "cand_01_1024x1024.png", "minimax_official_touch.png", "https://agent.minimax.cn/assets/logo/apple-touch_v2.png", "full_png_mask", 1.0),
    ("huawei", CAND / "huawei" / "extra_codearts_logo_svg.svg", "huawei_codearts_official_logo.svg", "https://devcloud-res.hc-cdn.com/CodeArtsWorkWeb/126.12.2.20261216180633/hws/assets/codearts-logo-DOfpw9gr.svg", "mark_transparent", 0.94),
    # zhipu 候选缓存目录可选：新克隆没有 logo_candidates/ 时回退到已归档的 ARCH/zhipu_official_512.png，避免模块加载即 IndexError
    ("zhipu", (sorted((CAND / "apple_itunes").glob("zhipu_0*")) or [ARCH / "zhipu_official_512.png"])[0], "zhipu_official_512.png", "Apple App Store official artwork (com.zhipu.chatglm, seller Beijing Knowledge Atlas Technology Joint Stock Company Limited); shape verified identical to https://chatglm.cn/favicon.ico", "white_png_mark", 0.66),
    ("dumate", CAND / "dumate" / "cand_01_144x144.png", "dumate_official_favicon.png", "https://dumate.baidu.com/app -> <link rel='icon' href='https://now.bdstatic.com/store/v2/d33e0f5/qianfan-desktop-h5/98ba2f7/favicon.png'>", "native_png", 1.0),
]

# Copy selected official sources into archive (so assets_brand/platform_logos is self-contained)
manifest = []
for key, src, arc_name, url, mode, ratio in SPEC:
    arc_path = ARCH / arc_name
    if not arc_path.exists():
        if not src.exists():
            raise RuntimeError(f"Archived logo missing and candidate not found for {key}: {arc_path} / {src}")
        shutil.copy2(src, arc_path)
    manifest.append({"key": key, "source_file": arc_name, "source_url": url, "mode": mode})
(ARCH / "sources.json").write_text(json.dumps({"note": "12 平台官方品牌 LOGO 原图归档，版权归各平台厂商所有，仅用于界面标识对应接入平台。", "items": manifest}, ensure_ascii=False, indent=2), encoding="utf-8")

# Load archived sources from ARCH (self-contained going forward)
def render_svg(browser, svg_bytes, px=640):
    b64 = base64.b64encode(svg_bytes).decode("ascii")
    html = f'<!doctype html><html><body style="margin:0;padding:0;width:{px}px;height:{px}px;background:transparent;overflow:hidden;"><img src="data:image/svg+xml;base64,{b64}" style="width:{px}px;height:{px}px;object-fit:contain;display:block;"></body></html>'
    pg = browser.new_page(viewport={"width": px, "height": px})
    pg.set_content(html)
    pg.wait_for_timeout(100)
    buf = pg.screenshot(omit_background=True)
    pg.close()
    return Image.open(io.BytesIO(buf)).convert("RGBA")

def trim_alpha(im, thresh=6):
    a = im.getchannel("A").point(lambda v: 255 if v > thresh else 0)
    bb = a.getbbox()
    return im.crop(bb) if bb else im

def fit_on_canvas(im, size=128, inner_ratio=0.66, bg=(255, 255, 255, 255)):
    canvas = Image.new("RGBA", (size, size), bg)
    target = max(1, int(round(size * inner_ratio)))
    w, h = im.size
    scale = min(target / w, target / h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    r = im.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas.paste(r, ((size - nw) // 2, (size - nh) // 2), r)
    return canvas

def squircle_mask(size=128, radius_ratio=0.22):
    S = size * 4
    m = Image.new("L", (S, S), 0)
    from PIL import ImageDraw
    d = ImageDraw.Draw(m)
    r = int(S * radius_ratio)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=r, fill=255)
    return m.resize((size, size), Image.Resampling.LANCZOS)

summary = {}
with sync_playwright() as p:
    br = p.chromium.launch(channel="msedge", headless=True)
    for key, _, arc_name, _, mode, ratio in SPEC:
        im = Image.open(ARCH / arc_name).convert("RGBA") if mode != "full_svg" and not arc_name.endswith(".svg") else None
        if mode in ("full_svg", "mark_transparent", "mark_white_tile"):
            im = render_svg(br, (ARCH / arc_name).read_bytes(), px=640)
        if mode == "full_svg":
            out = im.resize((128, 128), Image.Resampling.LANCZOS)
        elif mode == "full_png":
            out = im.resize((128, 128), Image.Resampling.LANCZOS) if im.size != (128, 128) else im
        elif mode == "native_png":
            out = im  # keep native pixel grid untouched (48x48 trae, 144x144 dumate)
        elif mode == "full_png_mask":
            # white square icon (apple-touch 1024) -> rounded squircle alpha mask
            small = im.resize((128, 128), Image.Resampling.LANCZOS)
            mask = squircle_mask(128, 0.22)
            # combine existing alpha with squircle mask
            from PIL import ImageChops
            out = small.copy()
            out.putalpha(ImageChops.multiply(small.getchannel("A"), mask))
        elif mode == "mark_transparent":
            t = trim_alpha(im)
            out = fit_on_canvas(t, 128, inner_ratio=ratio, bg=(0, 0, 0, 0))
        elif mode == "mark_white_tile":
            t = trim_alpha(im)
            out = fit_on_canvas(t, 128, inner_ratio=ratio, bg=(255, 255, 255, 255))
        elif mode == "white_png_mark":
            # AppStore 512 has opaque white background; find non-white artwork bbox
            px = im.load()
            xs, ys = [], []
            w, h = im.size
            for y in range(0, h, 2):
                for x in range(0, w, 2):
                    r_, g_, b_, a_ = px[x, y]
                    if a_ > 10 and min(r_, g_, b_) < 232:
                        xs.append(x); ys.append(y)
            bb = (max(0, min(xs) - 4), max(0, min(ys) - 4), min(w, max(xs) + 5), min(h, max(ys) + 5)) if xs else (0, 0, w, h)
            crop = im.crop(bb)
            # paste white-bg crop onto white square canvas (seamless white blend)
            out = Image.new("RGBA", (128, 128), (255, 255, 255, 255))
            target = int(round(128 * ratio))
            cw, ch = crop.size
            sc = min(target / cw, target / ch)
            nw, nh = max(1, round(cw * sc)), max(1, round(ch * sc))
            rc = crop.resize((nw, nh), Image.Resampling.LANCZOS)
            out.paste(rc, ((128 - nw) // 2, (128 - nh) // 2))  # white bg blends with white canvas
        out_path = OUT / f"{key}.png"
        out.save(out_path, format="PNG", optimize=True)
        summary[key] = {"size": list(out.size), "bytes": out_path.stat().st_size}
        print("Generated", out_path.name, out.size, out_path.stat().st_size, "B")
    br.close()

(OUT / "manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print("All 12 logos written to", OUT)
