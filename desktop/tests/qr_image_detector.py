# -*- coding: utf-8 -*-
"""纯像素级微信二维码识别器（供 E2E 黑盒验证真实屏幕/窗口截图使用，不依赖 DOM，杜绝假阳性）。

原理：
1. 将任意 DPR/分辨率截图归一化到宽 1000 像素（避免系统缩放影响阈值）。
2. 对页面中下部、中央水平区域做暗像素(<95)提取，膨胀半径 2 合并二维码模块，连通域找出候选方形块。
3. 对每个候选块回原灰度图校验：外框宽高比 >=0.84，左上/右上/左下三个定位角象限黑像素占比均 >=0.20，
   整体码区黑像素占比在 0.22~0.62 之间（二维码典型 0.40~0.46）。
   -> 全白空白、白底白码、只有右侧 30px 细竖条、纯文字标题 均无法通过。
"""
from io import BytesIO
from PIL import Image


def _dark_ratio(im, box):
    sub = im.crop(box)
    data = list(sub.getdata())
    if not data:
        return 0.0
    return sum(1 for v in data if v < 110) / len(data)


def find_qr_in_image(img: Image.Image):
    g = img.convert("L")
    w0, h0 = g.size
    if w0 < 100 or h0 < 100:
        return {"found": False, "reason": "image too small", "size": [w0, h0]}
    target_w = 1000
    scale = w0 / target_w
    target_h = max(100, int(round(h0 / scale)))
    im = g.resize((target_w, target_h), Image.BILINEAR)
    W, H = im.size

    # 只在页面中央区域找二维码：横向 22%~78%，纵向跳过顶部浏览器标签栏/地址栏/书签栏（从 16% 开始）到 88%
    x_min, x_max = int(W * 0.22), int(W * 0.78)
    y_min, y_max = int(H * 0.16), int(H * 0.88)

    px = im.load()
    # 暗像素布尔网格（2px 降采样以加速 BFS）
    step = 2
    gw = (W + step - 1) // step
    gh = (H + step - 1) // step
    grid = [[False] * gw for _ in range(gh)]
    for gy in range(y_min // step, y_max // step):
        yy = gy * step
        row = grid[gy]
        for gx in range(x_min // step, x_max // step):
            xx = gx * step
            # 2x2 内至少一半像素为暗才算暗块（抑制细灰字噪点，保留粗模块二维码）
            c = 0
            for dy in (0, 1):
                for dx in (0, 1):
                    if yy + dy < H and xx + dx < W and px[xx + dx, yy + dy] < 95:
                        c += 1
            if c >= 2:
                row[gx] = True

    # 膨胀 1 格（即 4px 半径）合并二维码相邻模块
    dil = [[False] * gw for _ in range(gh)]
    for gy in range(y_min // step, y_max // step):
        for gx in range(x_min // step, x_max // step):
            if not grid[gy][gx]:
                continue
            for dy in (-1, 0, 1):
                ny = gy + dy
                if 0 <= ny < gh:
                    nr = dil[ny]
                    for dx in (-1, 0, 1):
                        nx = gx + dx
                        if 0 <= nx < gw:
                            nr[nx] = True

    visited = [[False] * gw for _ in range(gh)]
    candidates = []
    for sy in range(y_min // step, y_max // step):
        for sx in range(x_min // step, x_max // step):
            if not dil[sy][sx] or visited[sy][sx]:
                continue
            stack = [(sx, sy)]
            visited[sy][sx] = True
            xs, ys = [], []
            while stack:
                cx, cy = stack.pop()
                xs.append(cx * step)
                ys.append(cy * step)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < gw and 0 <= ny < gh and dil[ny][nx] and not visited[ny][nx]:
                        visited[ny][nx] = True
                        stack.append((nx, ny))
            if len(xs) < 250:  # 忽略小噪点团
                continue
            # 膨胀外扩约 4px，向内收 5px 还原真实外框
            bx0 = max(0, min(xs) - 1)
            bx1 = min(W, max(xs) + step + 1)
            by0 = max(0, min(ys) - 1)
            by1 = min(H, max(ys) + step + 1)
            candidates.append((bx0, by0, bx1, by1, len(xs)))

    best = None
    best_area = 0
    details = []
    for bx0, by0, bx1, by1, ncells in sorted(candidates, key=lambda c: -c[4])[:12]:
        # 内收去掉膨胀边界（约 4px）再向内留 2% 余量
        pad = max(4, int(round((bx1 - bx0) * 0.025)))
        x0, y0, x1, y1 = bx0 + pad, by0 + pad, bx1 - pad, by1 - pad
        bw, bh = x1 - x0, y1 - y0
        if bw < 70 or bh < 70:
            continue
        aspect = min(bw, bh) / max(bw, bh)
        tl = _dark_ratio(im, (x0 + int(bw * 0.03), y0 + int(bh * 0.03), x0 + int(bw * 0.32), y0 + int(bh * 0.32)))
        tr = _dark_ratio(im, (x0 + int(bw * 0.68), y0 + int(bh * 0.03), x0 + int(bw * 0.97), y0 + int(bh * 0.32)))
        bl = _dark_ratio(im, (x0 + int(bw * 0.03), y0 + int(bh * 0.68), x0 + int(bw * 0.32), y0 + int(bh * 0.97)))
        total = _dark_ratio(im, (x0 + int(bw * 0.04), y0 + int(bh * 0.04), x1 - int(bw * 0.04), y1 - int(bh * 0.04)))
        ok = (aspect >= 0.84 and 110 <= max(bw, bh) <= 320
              and tl >= 0.20 and tr >= 0.20 and bl >= 0.20 and 0.22 <= total <= 0.65)
        info = {"box_norm": [x0, y0, x1, y1], "bw": bw, "bh": bh, "aspect": round(aspect, 3),
                "tl": round(tl, 4), "tr": round(tr, 4), "bl": round(bl, 4), "total": round(total, 4), "ok": ok}
        details.append(info)
        if ok and (bw * bh) > best_area:
            best_area = bw * bh
            best = info

    # 换算回原图像素坐标便于裁剪证据图
    out = {"found": best is not None, "norm_size": [W, H], "orig_size": [w0, h0], "candidates_checked": len(details)}
    if best:
        nb = best["box_norm"]
        out["orig_box"] = [int(round(v * scale)) for v in nb]
        out["metrics"] = {k: best[k] for k in ("bw", "bh", "aspect", "tl", "tr", "bl", "total")}
    else:
        out["top_candidates"] = details[:3]
    return out


def check_qr_bytes(png_bytes: bytes):
    return find_qr_in_image(Image.open(BytesIO(png_bytes)))


if __name__ == "__main__":
    import json
    import sys
    for p in sys.argv[1:]:
        r = find_qr_in_image(Image.open(p))
        print(json.dumps({"file": p, "found": r["found"], "metrics": r.get("metrics") or r.get("top_candidates")}, ensure_ascii=False))
