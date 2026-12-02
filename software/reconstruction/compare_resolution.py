#!/usr/bin/env python3
"""복원 설정별 해상도 비교 (PC에서 실행)

같은 세션을 네 가지 설정으로 복원해 같은 영역·같은 z₂에서 비교한다.
  B          파란 픽셀만 (Bayer 2×2 중 1개, 센서 픽셀 2.24 μm)      ← 지금 기본(auto)
  all        모든 픽셀 (1.12 μm, 픽셀마다 배경으로 나눠 색 감도 차이를 지움)
  B +반복    파란 픽셀만 + 공액상 감소 반복
  all +반복  모든 픽셀 + 공액상 감소 반복

재는 것 (해상도 타깃이 없으므로 시료 안의 물체로 대신 잰다)
  가장자리 폭  가로로 놓인 어두운 띠(머리카락)의 가장자리 10–90 % 폭. 좁을수록 선명
  띠 폭        같은 띠의 50 % 폭 (머리카락 굵기. 설정에 따라 크게 달라지면 이상한 것)
  점 크기      작은 어두운 점(먼지)의 반치폭 중앙값. 해상도보다 작은 점은 해상도만큼 커 보인다
  잡음         가장 평평한 곳의 진폭 표준편차 / 평균 (%)

  python reconstruction/compare_resolution.py data/20261125_114529_hair2 data/20261125_113705_hair
  결과: results/resolution_compare/<세션>.png, summary.json
"""

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reconstruct as R  # noqa: E402
import figures as F  # noqa: E402

CONFIGS = (("B", 0), ("all", 0), ("B", 1), ("all", 1))   # 두 번째 값: 반복 사용 여부


def label(ch, it):
    name = F.tr("파란 픽셀만", "B only") if ch == "B" else F.tr("모든 픽셀", "all pixels")
    return name + (F.tr(f" + 반복 {it}회", f" + {it} iter") if it else "")


# ---------------------------------------------------------------- 재는 함수

def band_profile(amp):
    """가로 띠(머리카락)를 열마다 중심에 맞춰 평균한 세로 단면. 띠가 없으면 None."""
    h, w = amp.shape
    k = max(3, h // 60)
    sm = np.apply_along_axis(lambda c: np.convolve(c, np.ones(k) / k, mode="same"), 0, amp)
    centers = np.argmin(sm[k:-k], axis=0) + k
    x = np.arange(w)
    slope, icpt = np.polyfit(x, centers, 1)
    fit = slope * x + icpt
    if np.median(np.abs(centers - fit)) > 0.05 * h:      # 곧은 띠가 아니다
        return None, None
    c0 = h / 2
    y = np.arange(h, dtype=float)
    prof = np.mean([np.interp(y, y - (fit[j] - c0), amp[:, j]) for j in range(w)], axis=0)
    edge = max(3, int(0.15 * h))
    bg = float(np.median(np.r_[prof[:edge], prof[-edge:]]))
    core = float(prof[int(c0) - 2:int(c0) + 3].min())
    if bg - core < 0.15 * bg:                            # 띠가 약하다
        return None, None
    return prof, (bg, core, c0, math.degrees(math.atan(slope)))


def crossing(prof, start, step, level, rising=True):
    """start에서 step 방향으로 가며 prof가 level을 처음 넘는 위치 (선형 보간)."""
    i = start
    while 0 <= i + step < len(prof):
        a, b = prof[i], prof[i + step]
        if (a < level <= b) if rising else (a > level >= b):
            return i + step * (level - a) / (b - a)
        i += step
    return None


def band_metrics(amp, dxo):
    prof, info = band_profile(amp)
    if prof is None:
        return None
    bg, core, c0, angle = info
    c = int(round(c0))
    lv = {q: core + q * (bg - core) for q in (0.1, 0.5, 0.9)}
    out = {"angle_deg": round(angle, 1)}
    widths = []
    halves = []
    for step in (-1, 1):
        y10, y50, y90 = (crossing(prof, c, step, lv[q]) for q in (0.1, 0.5, 0.9))
        if None in (y10, y90, y50):
            return None
        widths.append(abs(y90 - y10) * dxo)
        halves.append(y50)
    out["edge_um"] = round(float(np.mean(widths)), 2)
    out["band_um"] = round(abs(halves[1] - halves[0]) * dxo, 1)
    out["profile"] = prof.tolist()
    return out


from metrics import dot_fwhm, find_dots, flat_noise  # noqa: E402  (측정 함수는 metrics.py)


# ---------------------------------------------------------------- 복원

def reconstruct_region(P, roi_phys, z, iters, pad):
    amp, dxo = R.region_amp(P, roi_phys, z, iters, pad)
    return amp, dxo, None


def run(session, out, iters, roi_um, pad, zrange=None, tag=""):
    R.log(f"\n== {session.name}")
    base = R.build_parser().parse_args([str(session), "--channel", "B"])
    PB = R.prepare(base)
    zmin, zmax = zrange if zrange else R.focus_range(base, PB)
    best, coarse, fine = R.autofocus(PB.holo, PB.dx, PB.wl, PB.z1_fixed, PB.L, zmin, zmax, 41, "tog", 1024, pad)
    R.log(f"  파란 픽셀 자동 초점 z₂ = {best:.3f} mm (네 설정 모두 이 z₂에서 비교)")
    full, _, dxoB = R.Reconstructor(PB.holo, PB.dx, PB.wl, PB.z1_fixed, PB.L, pad).field(best)
    nB = int(roi_um / PB.dx) // 2 * 2
    y0, x0, nB = F.pick_roi(np.abs(full), nB)
    roi_phys = (y0 * PB.dx, x0 * PB.dx, nB * PB.dx)
    R.log(f"  비교 영역: 센서면 x={roi_phys[1]:.0f} μm, y={roi_phys[0]:.0f} μm, {roi_phys[2]:.0f} μm 정사각")

    preps = {"B": PB, "all": R.prepare(R.build_parser().parse_args([str(session), "--channel", "all"]))}
    res = []
    for ch, use_it in CONFIGS:
        it = iters if use_it else 0
        t0 = time.time()
        amp, dxo, M = reconstruct_region(preps[ch], roi_phys, best, it, pad)
        noise = flat_noise(amp, max(8, int(25 / dxo)))
        res.append(dict(channel=ch, iterations=it, label=label(ch, it), amp=amp, dxo=dxo, M=M, noise=noise,
                        band=band_metrics(amp, dxo), seconds=round(time.time() - t0, 1)))

    # 점: 파란 픽셀(반복 없음) 영상에서 찾은 위치를 물리 좌표로 바꿔 모든 설정에서 같은 점을 잰다
    ref = next(r for r in res if r["channel"] == "B" and not r["iterations"])
    dots = find_dots(ref["amp"], ref["dxo"], ref["noise"])
    for r in res:
        s = ref["dxo"] / r["dxo"]
        ws = [dot_fwhm(r["amp"], int(round(y * s)), int(round(x * s)), r["dxo"]) for y, x in dots]
        ws = [v for v in ws if v is not None]
        r["dots_n"] = len(ws)
        r["dot_um"] = round(float(np.median(ws)), 2) if ws else None
    for r in res:
        b = r["band"]
        R.log(f"  {r['label']:<16} 시료면 픽셀 {r['dxo']:.2f} μm | "
              + (f"가장자리 폭 {b['edge_um']:.1f} μm, 띠 폭 {b['band_um']:.0f} μm | " if b else "띠 없음 | ")
              + (f"점 크기 {r['dot_um']:.1f} μm ({r['dots_n']}개) | " if r["dot_um"] else "점 없음 | ")
              + (f"잡음 {r['noise'] * 100:.1f} % | " if not r["iterations"] else "잡음 - (반복은 진폭을 1로 잘라 비교 불가) | ")
              + f"{r['seconds']} s")
    draw(out / f"{session.name}{tag}.png", session.name, best, res, dots, ref)
    return {"session": session.name + tag, "z2_mm": round(best, 3), "roi_sensor_um": [round(v, 1) for v in roi_phys],
            "dots_used": len(dots),
            "results": [{k: v for k, v in r.items() if k not in ("amp", "band")}
                        | ({"edge_um": r["band"]["edge_um"], "band_um": r["band"]["band_um"]} if r["band"] else {})
                        for r in res]}


def draw(path, name, z, res, dots, ref):
    from matplotlib.figure import Figure
    from matplotlib.patches import Circle
    F.korean()
    has_band = any(r["band"] for r in res)
    fig = Figure(figsize=(16, 9.5 if has_band else 5.2))
    gs = fig.add_gridspec(2 if has_band else 1, len(res), height_ratios=[1.25, 1] if has_band else None)
    vmin = min(F.limits(r["amp"])[0] for r in res)
    vmax = max(F.limits(r["amp"])[1] for r in res)
    for i, r in enumerate(res):
        ax = fig.add_subplot(gs[0, i])
        b = r["band"]
        lines = [r["label"], F.tr(f"시료면 픽셀 {r['dxo']:.2f} μm", f"pixel {r['dxo']:.2f} µm")]
        if b:
            lines.append(F.tr(f"가장자리 폭 {b['edge_um']:.1f} μm", f"edge {b['edge_um']:.1f} µm"))
        if r["dot_um"]:
            lines.append(F.tr(f"점 크기 {r['dot_um']:.1f} μm", f"dot {r['dot_um']:.1f} µm"))
        if not r["iterations"]:
            lines.append(F.tr(f"잡음 {r['noise'] * 100:.1f} %", f"noise {r['noise'] * 100:.1f} %"))
        F.show(ax, r["amp"], r["dxo"], "\n".join(lines), vmin=vmin, vmax=vmax, fontsize=9)
        if r is ref:                       # 점 크기를 잰 점 (같은 자리를 모든 설정에서 잰다)
            for y, x in dots[:15]:
                ax.add_patch(Circle((x * r["dxo"], y * r["dxo"]), 6, fill=False, ec="cyan", lw=0.8))
    if has_band:
        ax = fig.add_subplot(gs[1, :])
        for r in res:
            b = r["band"]
            if not b:
                continue
            p = np.array(b["profile"])
            y = (np.arange(len(p)) - len(p) / 2) * r["dxo"]
            ax.plot(y, p / np.median(p[:max(3, len(p) // 7)]), label=f"{r['label']} ({b['edge_um']:.1f} μm)")
        ax.set_xlabel(F.tr("띠에 수직인 거리 (μm, 시료면)", "distance across band (µm)"))
        ax.set_ylabel(F.tr("진폭 (배경 = 1)", "amplitude (bg = 1)"))
        ax.set_title(F.tr("띠(머리카락) 단면: 가장자리가 가파를수록 해상도가 좋다",
                          "band cross-section: steeper edge = sharper"), fontsize=10)
        ax.legend(fontsize=8)
        ax.grid(alpha=0.3)
    F.finish(fig, F.tr(f"{name}   z₂ = {z:.3f} mm   같은 영역·같은 z₂에서 비교",
                       f"{name}   z2 = {z:.3f} mm   same region & z2"))
    fig.savefig(path, dpi=110)


def main():
    p = argparse.ArgumentParser(description="복원 설정별 해상도 비교", epilog=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("sessions", nargs="+", help="세션 폴더")
    p.add_argument("--iterations", type=int, default=20, help="반복 설정의 공액상 반복 횟수 (기본 20)")
    p.add_argument("--roi-um", type=float, default=700, help="비교 영역 크기 μm, 센서면 (기본 700)")
    p.add_argument("--pad", type=float, default=1.5)
    p.add_argument("--zrange", type=float, nargs=2, metavar=("ZMIN", "ZMAX"),
                   help="자동 초점 탐색 범위 mm (예: 다른 높이의 물체를 보고 싶을 때)")
    p.add_argument("--tag", default="", help="결과 파일 이름 뒤에 붙일 말 (예: _dust)")
    p.add_argument("--out", default=str(R.ROOT / "results" / "resolution_compare"))
    a = p.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = [run(Path(s), out, a.iterations, a.roi_um, a.pad, a.zrange, a.tag) for s in a.sessions]
    js = out / "summary.json"
    old = json.loads(js.read_text(encoding="utf-8")) if js.exists() else []
    names = {x["session"] for x in summary}
    js.write_text(json.dumps([x for x in old if x["session"] not in names] + summary, ensure_ascii=False, indent=2),
                  encoding="utf-8")
    R.log(f"\n결과: {out}")


if __name__ == "__main__":
    main()
