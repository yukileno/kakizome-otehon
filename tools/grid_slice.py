"""1枚に複数文字をマス目状に並べた筆文字画像（process_image.py で透明化済みの WebP）を、
罫線を除いて1文字ずつ切り出す。実験用。

使い方:
  python tools/grid_slice.py 入力.webp 出力フォルダ 文字列 [列数=5]
例:
  python tools/grid_slice.py experiments/grid10/kanji.webp experiments/grid10/out 競議護験観識難願警臓 5

出力: 出力フォルダ/ 00_競.webp ... ・ segs.json ・ contact.png（確認用の一覧）
文字列は左から右・上から下の順。
"""
import json
import os
import sys

import cv2
import numpy as np
from PIL import Image

LINE_OPEN = 17      # この太さ(px, 3倍拡大後)より細い線は罫線とみなす
RECOVER = 14        # 開いた後に失われた筆先を取り戻す距離
DOT_MIN = 0.003     # 最大の塊の0.3%未満の独立した墨は無視（process_image と同じ考え）
OUTLIER_PX = 60     # マス中心からこれ以上（774px幅のマスで約8%）外れた字は、墨の中心に合わせる
CELL_W = 774       # 全マス共通の大きさ（px）。列の間隔がこの幅になるよう拡大縮小する
CELL_H = 887        # 縦は行の間隔より少し詰める（墨はこの範囲に収まる）
FIT_MARGIN = 8      # マスの端から墨までの最小のすき間（px）
CLIP_TOL = 0.01     # 縮めても失われる墨がこの割合を超えたら問題として報告


def remove_grid_lines(ink):
    """細くて長い線（罫線）を消す。筆の太い線と、その近くの細い筆先は残す。"""
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (LINE_OPEN, LINE_OPEN))
    core = cv2.morphologyEx(ink, cv2.MORPH_OPEN, k)
    # 太い部分の近くだけ元の墨を取り戻す（筆先・はらいの細い部分）
    kr = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (RECOVER * 2 + 1, RECOVER * 2 + 1))
    near = cv2.dilate(core, kr)
    return cv2.bitwise_and(ink, near), core


def kmeans_1d(values, k, iters=30):
    values = np.asarray(values, float)
    centers = np.linspace(values.min(), values.max(), k)
    for _ in range(iters):
        idx = np.abs(values[:, None] - centers[None, :]).argmin(1)
        new = np.array([values[idx == j].mean() if (idx == j).any() else centers[j] for j in range(k)])
        if np.allclose(new, centers):
            break
        centers = new
    return idx, centers


def main(src, outdir, text, cols=5):
    rows = -(-len(text) // cols)
    im = Image.open(src).convert("RGBA")
    alpha = np.array(im.getchannel("A"))
    ink = (alpha > 128).astype(np.uint8) * 255
    clean, _ = remove_grid_lines(ink)

    n, lab, stats, cent = cv2.connectedComponentsWithStats((clean > 0).astype(np.uint8), connectivity=8)
    H, W = alpha.shape
    # 写真のふち（台・影）は、画像の端に接する細長い墨になる。字は端に届かないので除く
    border = {i for i in range(1, n)
              if stats[i, cv2.CC_STAT_LEFT] <= 2 or stats[i, cv2.CC_STAT_TOP] <= 2
              or stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH] >= W - 2
              or stats[i, cv2.CC_STAT_TOP] + stats[i, cv2.CC_STAT_HEIGHT] >= H - 2}
    areas = stats[1:, cv2.CC_STAT_AREA]
    big = max((a for i, a in enumerate(areas) if i + 1 not in border), default=areas.max())
    keep = [i + 1 for i, a in enumerate(areas) if (i + 1) not in border and a >= max(4, big * DOT_MIN)]
    cx = np.array([cent[i][0] for i in keep])
    cy = np.array([cent[i][1] for i in keep])
    # 行・列の振り分け（重心を1次元k-meansでまとめる）
    ridx, _ = kmeans_1d(cy, rows)
    cidx, _ = kmeans_1d(cx, cols)
    # k-means のラベルを位置順に並べ直す
    def order(idx, vals, k):
        means = [vals[idx == j].mean() if (idx == j).any() else 1e9 for j in range(k)]
        rank = {j: r for r, j in enumerate(np.argsort(means))}
        return np.array([rank[j] for j in idx])
    ridx = order(ridx, cy, rows)
    cidx = order(cidx, cx, cols)

    cell = {}
    for comp, r, c in zip(keep, ridx, cidx):
        cell.setdefault((int(r), int(c)), []).append(comp)

    os.makedirs(outdir, exist_ok=True)
    segs, problems = {}, []
    keep_lut = np.zeros(n, bool); keep_lut[keep] = True
    out_alpha = np.where(keep_lut[lab], alpha, 0).astype(np.uint8)  # 元の濃淡を残す（罫線だけ消える）
    pad = 6
    tiles = []
    inkbox = {}
    for i, ch in enumerate(text):
        r, c = divmod(i, cols)
        comps = cell.get((r, c), [])
        if not comps:
            problems.append(f"{ch}: マスに墨がありません")
            continue
        lut = np.zeros(n, bool); lut[comps] = True
        mask = lut[lab]   # np.isin より桁違いに速い
        ys, xs = np.where(mask)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        y0, x0 = max(0, y0 - pad), max(0, x0 - pad)
        y1, x1 = min(alpha.shape[0], y1 + pad), min(alpha.shape[1], x1 + pad)
        a = np.where(mask, alpha, 0).astype(np.uint8)[y0:y1, x0:x1]
        out = Image.new("RGBA", a.shape[::-1], (0, 0, 0, 0))
        out.putalpha(Image.fromarray(a))
        name = f"{i:02d}_{ch}.webp"
        out.save(os.path.join(outdir, name), "WEBP", quality=80, method=6)
        segs[ch] = {"file": name, "box": [int(y0), int(y1), int(x0), int(x1)], "size": [int(x1 - x0), int(y1 - y0)],
                    "parts": len(comps)}
        inkbox[(r, c)] = (mask, int(xs.min()), int(xs.max() + 1), int(ys.min()), int(ys.max() + 1))
        tiles.append((ch, out))
    json.dump(segs, open(os.path.join(outdir, "segs.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # ---- マス基準の出力 ----
    # 各マスの中心 = 同じ列の字の墨の中心の平均 / 同じ行の字の墨の中心の平均（AIは各字をマスの中心付近に置く）。
    # 1字ごとのずれ（約3%）は吸収し、すべてのマスを同じ大きさ・同じ中心に切り出す。
    colx = {c: np.mean([(v[1] + v[2]) / 2 for (rr, cc), v in inkbox.items() if cc == c]) for c in range(cols)}
    rowy = {r: np.mean([(v[3] + v[4]) / 2 for (rr, cc), v in inkbox.items() if rr == r]) for r in range(rows)}
    xs_c = [colx[c] for c in range(cols)]
    ys_c = [rowy[r] for r in range(rows)]
    pw = float(np.mean(np.diff(xs_c)))
    # 紙が斜めに写っていると、行ごとに列の位置がずれる。8字以上あるときは、マス目の位置を
    # 「x = a + b·列 + c·行 / y = d + e·列 + f·行」（傾き・ずれを含む直線的な並び）に当てはめ、各マスの中心を求める。
    fit_center = None
    if len(inkbox) >= 8:
        keys = sorted(inkbox)
        A = np.array([[1.0, c, r] for (r, c) in keys])
        mx = np.array([(inkbox[k][1] + inkbox[k][2]) / 2 for k in keys])
        my = np.array([(inkbox[k][3] + inkbox[k][4]) / 2 for k in keys])
        cx_coef = np.linalg.lstsq(A, mx, rcond=None)[0]
        cy_coef = np.linalg.lstsq(A, my, rcond=None)[0]
        pw = float(abs(cx_coef[1]))
        fit_center = lambda r, c: (cx_coef @ [1.0, c, r], cy_coef @ [1.0, c, r])
    # 画像ごとに文字の大きさが違うので、列の間隔が CELL_W になるよう拡大縮小し、全マスを同じ大きさにそろえる
    scale = CELL_W / pw
    cw_, ch_ = CELL_W, CELL_H
    celldir = os.path.join(outdir, "cells")
    os.makedirs(celldir, exist_ok=True)
    cells = {}
    fallback = []
    shrunk = []
    for i, ch in enumerate(text):
        r, c = divmod(i, cols)
        if (r, c) not in inkbox:
            continue
        mask, ix0, ix1, iy0, iy1 = inkbox[(r, c)]
        full = np.where(mask, alpha, 0).astype(np.uint8)
        if abs(scale - 1) > 1e-3:
            full = cv2.resize(full, (int(round(full.shape[1] * scale)), int(round(full.shape[0] * scale))),
                              interpolation=cv2.INTER_AREA)
        ccx, ccy = fit_center(r, c) if fit_center else (colx[c], rowy[r])
        # AIがマス目どおりに並べていない字（マス中心から大きく外れた字）だけは、墨の中心に合わせる
        inkcx, inkcy = (ix0 + ix1) / 2, (iy0 + iy1) / 2
        if abs(inkcx - ccx) * scale > OUTLIER_PX or abs(inkcy - ccy) * scale > OUTLIER_PX:
            ccx, ccy = inkcx, inkcy
            fallback.append(ch)
        cx, cy = ccx * scale, ccy * scale
        ix0, ix1, iy0, iy1 = (v * scale for v in (ix0, ix1, iy0, iy1))
        # 横に広い字などでマスからはみ出すときは、マス中心を保ったまま、収まるところまで少し縮める
        m = FIT_MARGIN
        need = [(cw_ / 2 - m) / max(1e-6, cx - ix0), (cw_ / 2 - m) / max(1e-6, ix1 - cx),
                (ch_ / 2 - m) / max(1e-6, cy - iy0), (ch_ / 2 - m) / max(1e-6, iy1 - cy)]
        shrink = min(1.0, *need)
        if shrink < 1.0:
            shrunk.append(f"{ch}{shrink:.2f}")
        M = np.float32([[shrink, 0, cw_ / 2 - shrink * cx], [0, shrink, ch_ / 2 - shrink * cy]])
        canvas = cv2.warpAffine(full, M, (cw_, ch_), flags=cv2.INTER_AREA if shrink < 1 else cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        # マスの端に接する小さな墨（隣のマスの字の切れ端・汚れ）は消す
        nc, clab, cst, _ = cv2.connectedComponentsWithStats((canvas > 0).astype(np.uint8), connectivity=8)
        if nc > 2:
            biggest = cst[1:, cv2.CC_STAT_AREA].max()
            drop = np.zeros(nc, bool)
            for j in range(1, nc):
                x, y, w, h, a = cst[j]
                edge = x <= 1 or y <= 1 or x + w >= cw_ - 1 or y + h >= ch_ - 1
                if edge and a < biggest * 0.05:
                    drop[j] = True
            if drop.any():
                canvas[drop[clab]] = 0
        lost = int((full > 128).sum() * shrink * shrink - (canvas > 128).sum())
        if lost > CLIP_TOL * max(1, (full > 128).sum()):
            problems.append(f"{ch}: マスの外に墨がはみ出し（{lost}px）")
        ix0, ix1, iy0, iy1 = ((v - c) * shrink + h for v, c, h in
                              ((ix0, cx, cw_ / 2), (ix1, cx, cw_ / 2), (iy0, cy, ch_ / 2), (iy1, cy, ch_ / 2)))
        cx, cy = cw_ / 2, ch_ / 2
        im = Image.new("RGBA", (cw_, ch_), (0, 0, 0, 0))
        im.putalpha(Image.fromarray(canvas))
        name = f"{i:02d}_{ch}.webp"
        im.save(os.path.join(celldir, name), "WEBP", quality=80, method=6)
        cells[ch] = {"file": "cells/" + name, "size": [cw_, ch_],
                     "ink_offset_px": [round((ix0 + ix1) / 2 - cx, 1), round((iy0 + iy1) / 2 - cy, 1)]}
    json.dump(cells, open(os.path.join(outdir, "cells.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if shrunk:
        print("縮めて収めた字:", " ".join(shrunk))
    if fallback:
        problems.append("墨の中心に合わせた字: " + "".join(fallback))

    # 確認用の一覧（白背景・5列）
    cw = max(t.size[0] for _, t in tiles) + 20
    chh = max(t.size[1] for _, t in tiles) + 20
    sheet = Image.new("RGB", (cw * cols, chh * rows), "white")
    for i, (ch, t) in enumerate(tiles):
        r, c = divmod(i, cols)
        sheet.paste(Image.new("RGB", t.size, "white"), (c * cw + 10, r * chh + 10), None)
        sheet.paste((0, 0, 0), (c * cw + 10, r * chh + 10), t.getchannel("A"))
    sheet.save(os.path.join(outdir, "contact.png"))
    Image.fromarray(out_alpha).save(os.path.join(outdir, "alpha_cleaned.png"))

    print(f"{len(segs)}/{len(text)}字を切り出し -> {outdir}")
    for ch, s in segs.items():
        print(ch, s["size"], f"parts={s['parts']}")
    for p in problems:
        print("問題:", p)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 5)
