#!/usr/bin/env python3
"""DIHM 홀로그램 재구성 (PC에서 실행): 각스펙트럼법(푸리에 변환)

원리
  센서에 기록된 홀로그램 I를 배경 B로 나눠 정규화하고(h = I / B), 그 진폭 √h를
  센서면의 광파로 보고 시료면까지 거꾸로 전파한다.
      U(시료면) = F⁻¹{ F{√h} · exp(−i 2π z √(1/λ² − fx² − fy²)) }
  F는 2차원 푸리에 변환(FFT)이다. z를 바꿔 가며 가장 선명한 면을 찾는다(자동 초점).
  인라인 홀로그램이라 공액상(twin image)이 겹친다. --iterations로 줄일 수 있다.

점광원 배율 (Fresnel 스케일링)
  광원–시료 z₁, 시료–센서 z₂일 때, 점광원이 만든 홀로그램은 평면파로 z₂/M만큼 전파한
  무늬를 M = (z₁+z₂)/z₁ 배 확대한 것과 같다. 그래서 시료 좌표(픽셀 1.12 μm / M)에서
  거리 z₂/M로 재구성한다. 결과 영상의 픽셀 크기는 시료면 기준이다.
  자동 초점 중에는 광원–센서 거리 L = z₁+z₂(하우징으로 고정)를 그대로 두고 z₂만 바꾼다.
  z₁을 모르면 평면파(M = 1)로 계산한다. simulate.py로 이 보정을 검증할 수 있다.

사용 예
  python reconstruction/reconstruct.py data/20261124_153000_usaf
  python reconstruction/reconstruct.py data/<세션> --focus 5.9          자동 초점 없이 z₂ = 5.9 mm
  python reconstruction/reconstruct.py data/<세션> --channel all --iterations 10
  python reconstruction/reconstruct.py --sample object0.jpg --background background0.jpg \\
        --wavelength 430 --z1 24.09 --z2 5.91                            논문 스크립트 JPEG
결과: results/<세션 이름>/ 에 진폭·위상 PNG(스케일바 포함), 초점 곡선, reconstruction.json
"""

import argparse
import csv
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

SOFTWARE = Path(__file__).resolve().parent.parent     # software/ (프로그램 폴더)


def work_root(software_dir):
    """데이터(data/)·결과(results/) 폴더가 있는 곳.
    - 프로그램 폴더 안에 data/가 있으면(배포본, 다른 컴퓨터로 복사해 쓰던 software/) 그 폴더
    - 없고 한 단계 위에 data/가 있으면(이 프로젝트: 10_기말_발표/software/) 한 단계 위
    - 둘 다 없으면(software/만 새로 복사한 컴퓨터) 프로그램 폴더 (data/, results/를 여기 만든다)
    GUI에서는 '작업 폴더 바꾸기'로 따로 정할 수 있다."""
    if (software_dir / "data").is_dir():
        return software_dir
    if (software_dir.parent / "data").is_dir():
        return software_dir.parent
    return software_dir


ROOT = work_root(SOFTWARE)    # data/·results/가 있는 곳 (프로젝트 폴더 또는 배포본 폴더)
PIXEL_UM = 1.12          # Pi Camera v2 (IMX219) 픽셀
SITES = ((0, 0), (0, 1), (1, 0), (1, 1))   # Bayer 2×2 위치 (행, 열)


def shown_path(p):
    """결과 기록용 경로: 작업 폴더 안이면 상대 경로(data/<세션>), 밖이면 이름만.
    컴퓨터마다 다른 절대 경로(사용자 이름 포함)를 결과 파일에 남기지 않는다."""
    if not p:
        return p
    p = Path(p).resolve()
    try:
        return p.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return p.name


def log(msg=""):
    print(msg, flush=True)


def warn(msg):
    print(f"[경고] {msg}", flush=True)


def die(msg):
    sys.exit(f"[오류] {msg}")


# ---------------------------------------------------------------- 푸리에 광학

def fast_len(n):
    """n 이상이면서 소인수가 2, 3, 5뿐인 수 (FFT가 빠른 크기)."""
    m = max(int(math.ceil(n)), 1)
    while True:
        k = m
        for p in (2, 3, 5):
            while k % p == 0:
                k //= p
        if k == 1:
            return m
        m += 1


def pad_center(a, shape, value):
    """a를 shape 크기 배열 한가운데에 놓고 나머지를 value로 채운다."""
    out = np.full(shape, value, dtype=a.dtype)
    y0 = (shape[0] - a.shape[0]) // 2
    x0 = (shape[1] - a.shape[1]) // 2
    sl = (slice(y0, y0 + a.shape[0]), slice(x0, x0 + a.shape[1]))
    out[sl] = a
    return out, sl


def asm_kernel(shape, dx, wavelength, z, bandlimit=True):
    """각스펙트럼 전달함수 H(fx, fy) = exp(i 2π z √(1/λ² − fx² − fy²)).

    길이 단위는 μm. 모든 점에 똑같이 붙는 위상 exp(i 2π z / λ)는 빼 두었다.
    bandlimit: Matsushima & Shimobaba (2009)의 대역 제한. 계산 창이 유한해서
    생기는 접힘(aliasing)을 막는다.
    """
    ny, nx = shape
    fy = np.fft.fftfreq(ny, d=dx).astype(np.float32)[:, None]
    fx = np.fft.fftfreq(nx, d=dx).astype(np.float32)[None, :]
    k0 = np.float32(1.0 / wavelength)
    f2 = fx * fx + fy * fy
    arg = k0 * k0 - f2
    ok = arg > 0
    root = np.sqrt(np.maximum(arg, 0))
    # √(1/λ² − f²) − 1/λ = −f² / (√(1/λ² − f²) + 1/λ) : 뺄셈 없이 계산해 정밀도를 지킨다
    phase = np.float32(-2 * np.pi * z) * f2 / (root + k0)
    H = np.exp(1j * phase).astype(np.complex64)
    H[~ok] = 0   # 소멸파(evanescent) 제거
    if bandlimit:
        for f, n in ((fx, nx), (fy, ny)):
            du = 1.0 / (n * dx)
            flim = 1.0 / (wavelength * math.sqrt((2 * du * z) ** 2 + 1))
            H *= np.abs(f) < flim
    return H


class Reconstructor:
    """정규화 홀로그램 하나를 여러 거리에서 재구성한다 (홀로그램 FFT는 한 번만 한다)."""

    def __init__(self, holo, dx_sensor, wavelength, z1=None, L=None, pad=1.5):
        self.meas = np.sqrt(np.clip(holo, 0, None)).astype(np.float32)
        self.dx, self.wl, self.z1, self.L = dx_sensor, wavelength, z1, L
        self.shape = (fast_len(holo.shape[0] * pad), fast_len(holo.shape[1] * pad))
        big, self.sl = pad_center(self.meas.astype(np.complex64), self.shape, np.complex64(1))
        self.spec = np.fft.fft2(big)

    def geometry(self, z2_mm):
        """z₂(mm)에 대한 (배율 M, 시료 좌표 재구성 거리 μm, 시료면 픽셀 μm)."""
        z2 = z2_mm * 1000.0
        if self.L is not None:
            z1 = self.L * 1000.0 - z2
        elif self.z1 is not None:
            z1 = self.z1 * 1000.0
        else:
            return 1.0, z2, self.dx
        if z1 <= 0 or z2 <= 0:
            die(f"거리가 맞지 않습니다: z₁ = {z1 / 1000:.3f} mm, z₂ = {z2_mm:.3f} mm")
        M = (z1 + z2) / z1
        return M, z2 / M, self.dx / M

    def field(self, z2_mm, iterations=0):
        """시료면 복소 광파. iterations > 0이면 흡수 제약 반복으로 공액상을 줄인다
        (Latychevskaia & Fink 2007: 시료는 빛을 더하지 않으므로 |투과율| ≤ 1)."""
        M, z, dxo = self.geometry(z2_mm)
        Hb = asm_kernel(self.shape, dxo, self.wl, -z)
        U = np.fft.ifft2(self.spec * Hb)
        if iterations:
            Hf = np.conj(Hb)
            for _ in range(iterations):
                amp = np.abs(U)
                U = np.where(amp > 1, U / np.maximum(amp, 1e-12), U).astype(np.complex64)
                S = np.fft.ifft2(np.fft.fft2(U) * Hf)
                S[self.sl] = self.meas * np.exp(1j * np.angle(S[self.sl]))
                U = np.fft.ifft2(np.fft.fft2(S) * Hb)
        return U[self.sl], M, dxo


# ---------------------------------------------------------------- 자동 초점

def sharpness(U, metric):
    """재구성 광파 U의 선명도. 클수록 초점이 맞았다고 본다."""
    if metric == "tog":
        # Tamura of gradient (Zhang et al., Opt. Lett. 42, 3824, 2017): 초점면에서 경계가
        # 가장 드문드문(sparse)해진다. 복소 광파의 그래디언트를 쓰므로 진폭·위상 물체 모두에 맞는다.
        gy, gx = np.gradient(U)
        g = np.sqrt(np.abs(gx) ** 2 + np.abs(gy) ** 2)
        return math.sqrt(float(g.std()) / (float(g.mean()) or 1.0))
    a = np.abs(U)
    m = float(a.mean()) or 1.0
    if metric == "gradient":        # 그래디언트 제곱 평균 (진폭 물체에 맞음)
        gy, gx = np.gradient(a)
        return float(np.mean(gx * gx + gy * gy)) / m ** 2
    if metric == "tamura":          # Tamura 계수 √(σ/μ)
        return math.sqrt(float(a.std()) / m)
    if metric == "variance":        # 진폭 분산 최대
        return float(a.var()) / m ** 2
    if metric == "min-variance":    # 진폭 분산 최소 (투명한 위상 물체에 맞음)
        return -float(a.var()) / m ** 2
    die(f"모르는 지표: {metric}")


def autofocus(holo, dx, wl, z1, L, zmin, zmax, n, metric, roi, pad):
    """가운데 roi×roi에서 z₂를 훑어 선명도가 가장 큰 거리(mm)를 찾는다."""
    h, w = holo.shape
    r = min(roi, h, w)
    y0, x0 = (h - r) // 2, (w - r) // 2
    rec = Reconstructor(holo[y0:y0 + r, x0:x0 + r], dx, wl, z1, L, pad)
    m = max(r // 10, 1)

    def score(z):
        U, _, _ = rec.field(z)
        return sharpness(U[m:-m, m:-m], metric)

    zs = np.linspace(zmin, zmax, n)
    s = np.array([score(z) for z in zs])
    k = int(np.argmax(s))
    if k in (0, n - 1):
        warn(f"선명도 최대가 탐색 범위 끝({zs[k]:.3f} mm)에 있습니다. --zrange를 넓혀 보세요.")
    step = zs[1] - zs[0] if n > 1 else 0.1
    fine = np.linspace(max(zmin, zs[k] - step), min(zmax, zs[k] + step), 21)
    sf = np.array([score(z) for z in fine])
    best = float(fine[int(np.argmax(sf))])
    return best, (zs, s), (fine, sf)


# ---------------------------------------------------------------- 불러오기·전처리

def load_session(folder, sample_override=None):
    meta_path = folder / "metadata.json"
    if not meta_path.exists():
        die(f"{meta_path}가 없습니다. capture.py 세션 폴더를 주거나 --sample을 쓰세요.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    parts = meta.get("parts", {})

    def load(path, part):
        arr = np.load(path).astype(np.float32)
        arr -= np.float32(parts.get(part, {}).get("black_level_16bit", 4096.0))
        return arr

    if sample_override:
        s = load(Path(sample_override), "sample" if "sample" in parts else "background")
    elif "sample" in parts:
        s = load(folder / parts["sample"]["file"], "sample")
    else:
        die("세션에 sample이 없습니다 (still 촬영 세션인지 확인, 연속 촬영 프레임은 --sample로 지정).")
    b = load(folder / parts["background"]["file"], "background") if "background" in parts else None
    return s, b, meta


def load_image(path):
    p = Path(path)
    if p.suffix.lower() == ".npy":
        return np.load(p).astype(np.float32)
    from PIL import Image
    return np.asarray(Image.open(p)).astype(np.float32)


def select_rgb(s, b, channel):
    """JPEG/PNG(RGB) 영상에서 채널 고르기."""
    if s.ndim == 2:
        return s, b, "gray"
    ref = b if b is not None else s
    if channel == "auto":
        channel = "RGB"[int(np.argmax([ref[..., c].mean() for c in range(3)]))]
    if channel == "all":
        return s[..., :3].mean(axis=2), None if b is None else b[..., :3].mean(axis=2), "all"
    c = "RGB".index(channel)
    return s[..., c], None if b is None else b[..., c], channel


def select_bayer(s, b, order, channel):
    """Bayer RAW에서 채널 고르기. (시료, 배경, 픽셀 배수, 고른 채널, 위치별 배경 신호)."""
    ref = b if b is not None else s
    sig = [float(ref[dy::2, dx::2].mean()) for dy, dx in SITES]
    if channel == "auto":
        # 모든 위치가 고르게 반응하면 전체 픽셀, 아니면 가장 센 색만 쓴다
        channel = "all" if min(sig) >= 0.3 * max(sig) else order[int(np.argmax(sig))]
    if channel == "all":
        # 픽셀마다 배경으로 나누므로 색별 감도 차이는 정규화에서 지워진다
        return s, b, 1, "all", sig
    idx = [k for k in range(4) if order[k] == channel]
    if not idx:
        die(f"Bayer 순서 {order}에 {channel} 채널이 없습니다.")

    def pick(a):
        if a is None:
            return None
        return np.mean([a[SITES[k][0]::2, SITES[k][1]::2] for k in idx], axis=0).astype(np.float32)

    return pick(s), pick(b), 2, channel, sig


def gaussian_blur(a, sigma):
    pad = int(3 * sigma)
    big = np.pad(a, pad, mode="reflect")
    fy = np.fft.fftfreq(big.shape[0])[:, None]
    fx = np.fft.fftfreq(big.shape[1])[None, :]
    G = np.exp(-2 * (np.pi * sigma) ** 2 * (fx ** 2 + fy ** 2))
    out = np.fft.ifft2(np.fft.fft2(big) * G).real
    return out[pad:-pad, pad:-pad].astype(np.float32)


def normalize(s, b, bayer=False):
    """h = 시료 / 배경, 중앙값을 1로 맞춘다 (배경·시료 사이 LED 밝기 변화 보정).
    배경이 없으면 시료를 크게 흐린 것으로 나눈다. bayer=True(모든 픽셀을 쓰는 Bayer 영상)면
    색이 다른 픽셀이 섞이지 않게 2×2 위치별로 따로 흐린다 (섞으면 색 필터 무늬가 남는다)."""
    note = "시료 / 배경"
    if b is None:
        if bayer:
            b = np.empty_like(s)
            for dy, dx in SITES:
                sub = s[dy::2, dx::2]
                b[dy::2, dx::2] = gaussian_blur(sub, max(sub.shape) / 40)
            note = "배경 없음: 시료 영상을 색 위치별로 크게 흐린 것으로 나눔"
        else:
            b = gaussian_blur(s, max(s.shape) / 40)
            note = "배경 없음: 시료 영상을 크게 흐린 것으로 나눔"
        warn(note)
    if b.shape != s.shape:
        die(f"시료 {s.shape}와 배경 {b.shape}의 크기가 다릅니다.")
    floor = 0.02 * float(np.median(b))
    if floor <= 0:
        die("배경 신호가 0 이하입니다. 노출이나 흑레벨을 확인하세요.")
    dark = float(np.mean(b < floor))
    if dark > 0.01:
        warn(f"배경이 거의 0인 픽셀이 {dark * 100:.1f} %입니다 (조명 밖이거나 너무 어두움).")
    h = s / np.maximum(b, floor)
    h /= np.float32(np.median(h))
    return h.astype(np.float32), note


# ---------------------------------------------------------------- 저장

def to8(a, lo=0.5, hi=99.5, vmin=None, vmax=None):
    if vmin is None or vmax is None:
        vmin, vmax = np.percentile(a[::2, ::2], [lo, hi])
    if vmax <= vmin:
        vmax = vmin + 1e-6
    return (np.clip((a - vmin) / (vmax - vmin), 0, 1) * 255 + 0.5).astype(np.uint8), (float(vmin), float(vmax))


def nice_bar(width_um):
    for v in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000):
        if v >= width_um / 6:
            return v
    return 5000


def save_figure(path, img, dx_um, title, cmap="gray", vmin=None, vmax=None, cbar=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    h, w = img.shape
    W, H = w * dx_um, h * dx_um
    fig, ax = plt.subplots(figsize=(8, 8 * h / w + 0.6), dpi=150)
    im = ax.imshow(img, cmap=cmap, vmin=vmin, vmax=vmax, extent=(0, W, H, 0), interpolation="nearest")
    bar = nice_bar(W)
    x0, y0 = 0.04 * W, 0.94 * H
    ax.plot([x0, x0 + bar], [y0, y0], color="yellow", lw=3)
    ax.text(x0 + bar / 2, y0 - 0.015 * H, f"{bar:g} µm", color="yellow", ha="center", va="bottom", fontsize=10)
    ax.set_title(title, fontsize=10)
    ax.set_axis_off()
    if cbar:
        fig.colorbar(im, ax=ax, fraction=0.035, pad=0.01, label=cbar)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def save_focus_curve(path, coarse, fine, best, metric):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6, 3.5), dpi=150)
    ax.plot(coarse[0], coarse[1], "o-", ms=3, label="coarse")
    ax.plot(fine[0], fine[1], ".-", ms=3, label="fine")
    ax.axvline(best, color="r", ls="--", lw=1, label=f"best z2 = {best:.3f} mm")
    ax.set_xlabel("z2 (sample-sensor, mm)")
    ax.set_ylabel(f"sharpness ({metric})")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


# ---------------------------------------------------------------- 시뮬레이션 정답과 비교

def bilinear(a, ys, xs):
    h, w = a.shape
    xs = np.clip(xs, 0, w - 1.001)
    ys = np.clip(ys, 0, h - 1.001)
    x0, y0 = np.floor(xs).astype(int), np.floor(ys).astype(int)
    fx, fy = xs - x0, ys - y0
    return ((1 - fy) * ((1 - fx) * a[y0, x0] + fx * a[y0, x0 + 1])
            + fy * ((1 - fx) * a[y0 + 1, x0] + fx * a[y0 + 1, x0 + 1]))


def bar_contrast(amp, dxo, group):
    """세 줄 막대 묶음의 대비 C = (틈 − 막대) / (틈 + 막대). 1이면 완전히 분해, 0이면 안 보임."""
    h, w = amp.shape
    cy, cx = (h - 1) / 2, (w - 1) / 2
    wd = group["width_um"]
    gx, gy = group["center_um"]
    along = np.linspace(-1.5 * wd, 1.5 * wd, 15)
    best = -1.0
    for shift in np.linspace(-0.5 * wd, 0.5 * wd, 11):
        def mean_at(offsets):
            vals = []
            for t in offsets:
                t = t + shift
                if group["orient"] == "v":       # 세로 막대: x 방향으로 번갈아
                    xs, ys = gx + t + 0 * along, gy + along
                else:
                    xs, ys = gx + along, gy + t + 0 * along
                vals.append(bilinear(amp, cy + ys / dxo, cx + xs / dxo).mean())
            return float(np.mean(vals))
        bars = mean_at([-2 * wd, 0, 2 * wd])
        gaps = mean_at([-wd, wd])
        if gaps + bars > 0:
            best = max(best, (gaps - bars) / (gaps + bars))
    return best


def validate(folder, amp, dxo, z_found, out_dir):
    truth = json.loads((folder / "truth.json").read_text(encoding="utf-8"))
    log("\n[시뮬레이션 정답과 비교]")
    z_true = truth["z2_mm"]
    log(f"  z₂: 정답 {z_true:.3f} mm, 찾은 값 {z_found:.3f} mm (차이 {(z_found - z_true) * 1000:+.0f} μm)")
    rows = []
    for g in truth["groups"]:
        c = bar_contrast(amp, dxo, g)
        rows.append({"width_um": g["width_um"], "orient": g["orient"], "contrast": round(c, 3)})
    widths = sorted({r["width_um"] for r in rows})
    log("  막대 폭(μm)  대비(세로)  대비(가로)")
    for wd in widths:
        cv = [r["contrast"] for r in rows if r["width_um"] == wd and r["orient"] == "v"]
        ch = [r["contrast"] for r in rows if r["width_um"] == wd and r["orient"] == "h"]
        log(f"  {wd:9.2f}    {cv[0] if cv else float('nan'):8.3f}    {ch[0] if ch else float('nan'):8.3f}")
    result = {"z2_true_mm": z_true, "z2_found_mm": z_found, "bars": rows}
    (out_dir / "validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


# ---------------------------------------------------------------- 명령줄

def build_parser():
    p = argparse.ArgumentParser(description="DIHM 홀로그램 재구성 (각스펙트럼법)",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("session", nargs="?", help="capture.py 세션 폴더 (예: data/20261124_153000_usaf)")
    p.add_argument("--sample", help="시료 영상 파일 (.npy/.jpg/.png/.tif). 세션과 함께 주면 세션의 배경·메타데이터를 쓴다")
    p.add_argument("--background", help="배경 영상 파일 (세션 없이 쓸 때)")
    p.add_argument("--bayer", help="세션 없이 Bayer RAW .npy를 줄 때 Bayer 순서 (예: RGGB)")
    p.add_argument("--black", type=float, default=0.0, help="세션 없이 쓸 때 뺄 흑레벨 (기본 0)")
    p.add_argument("--wavelength", type=float, help="파장 nm (세션 메타데이터보다 우선)")
    p.add_argument("--z1", type=float, help="광원–시료 거리 mm (메타데이터보다 우선)")
    p.add_argument("--z2", type=float, help="시료–센서 거리 mm, 자동 초점 탐색의 중심 (메타데이터보다 우선)")
    p.add_argument("--pixel", type=float, default=None, help=f"센서 픽셀 μm (기본 {PIXEL_UM})")
    p.add_argument("--plane-wave", action="store_true", help="배율 보정 없이 평면파로 계산")
    p.add_argument("--channel", default="auto", choices=["auto", "all", "R", "G", "B"],
                   help="auto: 고르게 반응하면 전체 픽셀, 아니면 가장 센 색만 / all: 전체 픽셀 / R·G·B: 그 색만 (기본 auto)")
    p.add_argument("--roi", type=int, nargs=4, metavar=("X", "Y", "W", "H"), help="센서 픽셀 단위 잘라 쓸 영역")
    p.add_argument("--focus", type=float, help="이 z₂(mm)에서 재구성 (자동 초점 생략)")
    p.add_argument("--zrange", type=float, nargs=2, metavar=("ZMIN", "ZMAX"),
                   help="자동 초점 z₂ 탐색 범위 mm (기본 z₂ ± 50 %%, z₂를 모르면 0.3–10)")
    p.add_argument("--steps", type=int, default=41, help="자동 초점 1차 탐색 점 수 (기본 41)")
    p.add_argument("--metric", default="tog", choices=["tog", "gradient", "tamura", "variance", "min-variance"],
                   help="선명도 지표 (기본 tog: Tamura of gradient. 나머지는 비교용)")
    p.add_argument("--af-roi", type=int, default=1024, help="자동 초점에 쓸 가운데 영역 크기 픽셀 (기본 1024)")
    p.add_argument("--pad", type=float, default=1.5, help="FFT 영역을 몇 배로 넓힐지 (기본 1.5)")
    p.add_argument("--iterations", type=int, default=0, help="공액상 감소 반복 횟수 (기본 0)")
    p.add_argument("--out", help="결과 폴더 (기본 results/<세션 이름>)")
    p.add_argument("--save-field", action="store_true", help="복소 광파를 field.npy로 저장 (complex64)")
    p.add_argument("--stack", type=int, default=0, metavar="N",
                   help="초점 주변 N개 면의 진폭을 stack/에 저장 (리포커싱 시연용)")
    p.add_argument("--no-figures", action="store_true",
                   help="설명용 그림(steps, compare, focus_montage)과 리포커싱 GIF를 만들지 않음")
    p.add_argument("--roi-size", type=int, default=400,
                   help="전/후 비교·초점 변화 그림에 쓸 영역 크기, 홀로그램 픽셀 (기본 400, 자동으로 구조가 뚜렷한 곳)")
    return p


def save_camera_images(folder, out):
    """카메라가 찍은 원본(배경·시료 RAW)을 보고서용 그림으로 저장한다.
      camera_background.png, camera_sample.png  RAW에서 바로 만든 색 사진 (절반 크기, 색 보정 없음, 표시용 감마 2.2)
      camera_raw.png                           둘을 나란히, 스케일바·촬영 조건
    원본 데이터 자체는 data/<세션>/*_raw.npy 그대로다. 만든 파일 이름 목록을 돌려준다."""
    import figures as F
    from PIL import Image
    from matplotlib.figure import Figure
    folder, out = Path(folder), Path(out)
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    order = meta.get("raw", {}).get("bayer_order")
    parts = meta.get("parts", {})
    if not order or order == "????":
        return []
    names = [p for p in ("background", "sample") if p in parts]
    rgbs = []
    for part in names:
        raw = np.load(folder / parts[part]["file"])
        rgbs.append(F.bayer_rgb(raw, order, parts[part].get("black_level_16bit", 4096.0)))
    if not rgbs:
        return []
    out.mkdir(parents=True, exist_ok=True)
    made = []
    for part, im in zip(names, F.rgb8(rgbs)):
        Image.fromarray(im, "RGB").save(out / f"camera_{part}.png")
        made.append(f"camera_{part}.png")
    req = meta.get("requested", {})
    pix = float(meta.get("pixel_pitch_um", PIXEL_UM))
    label = {"background": F.tr("배경 (시료 없음)", "background"), "sample": F.tr("시료", "sample")}
    n = parts[names[-1]].get("n_frames")
    note = F.tr(f"카메라 RAW(Bayer {order})를 색 보정 없이 2×2로 합친 영상 (표시용 감마 2.2). "
                f"노출 {req.get('exposure_us')} µs, 게인 {req.get('analogue_gain')}, {n}장 평균. "
                f"센서 {pix:g} µm 픽셀 → 이 영상 {2 * pix:g} µm",
                f"camera RAW (Bayer {order}) binned 2x2, no white balance, display gamma 2.2. "
                f"exposure {req.get('exposure_us')} us, gain {req.get('analogue_gain')}, mean of {n}")
    fig = Figure(figsize=(6.5 * len(names), 5.6))
    F.draw_camera(fig, [(label[p], im) for p, im in zip(names, F.rgb8(rgbs))], 2 * pix,
                  F.tr(f"카메라 원본  {folder.name}", f"camera raw  {folder.name}"), note)
    fig.savefig(out / "camera_raw.png", dpi=110)
    made.append("camera_raw.png")
    return made


def other_channel(P):
    """채널 비교에 쓸 반대쪽 설정: 한 색만 썼으면 "all", 모든 픽셀이면 가장 밝은 색."""
    if P.raw is None or not P.order:
        return None
    if P.channel != "all":
        return "all"
    sig = [float(P.raw[dy::2, dx::2].mean()) for dy, dx in SITES]
    return P.order[int(np.argmax(sig))]


def prepare_channel(args, channel):
    """같은 인자로 채널만 바꿔 prepare (출력은 조용히)."""
    a = argparse.Namespace(**vars(args))
    a.channel = channel
    global log, warn
    old = log, warn
    log = warn = (lambda *_: None)
    try:
        return prepare(a)
    finally:
        log, warn = old


def region_amp(P, roi_phys, z, iterations, pad, return_rec=False):
    """센서면 물리 영역 roi_phys = (y0, x0, 크기) [μm]를 여유와 함께 잘라 z₂에서 복원한 진폭.
    (진폭, 시료면 픽셀) 또는 return_rec면 (진폭, 시료면 픽셀, Reconstructor, roi 국소 위치, 크기)."""
    import figures as F
    dx = P.dx
    y0, x0, n = (int(round(v / dx)) for v in roi_phys)
    y0, x0, n = y0 - y0 % 2, x0 - x0 % 2, n - n % 2
    (cy, cx, ch, cw), (ly, lx) = F.crop_for(P.holo.shape, (y0, x0, n), n // 2)
    rec = Reconstructor(P.holo[cy:cy + ch, cx:cx + cw], dx, P.wl, P.z1_fixed, P.L, pad)
    U, _, dxo = rec.field(z, iterations)
    amp = np.abs(U[ly:ly + n, lx:lx + n]).astype(np.float32)
    return (amp, dxo, rec, (ly, lx), n) if return_rec else (amp, dxo)


def channel_name(ch):
    import figures as F
    if ch == "all":
        return F.tr("모든 픽셀", "all pixels")
    return F.tr(f"{ch} 픽셀만", f"{ch} pixels only")


def focus_prep(args, P):
    """자동 초점에 쓸 홀로그램: 모든 픽셀이면 가장 밝은 한 색 픽셀로 찾는다.
    (청색 LED에서 약하게 반응하는 R·G 픽셀 잡음 때문에 모든 픽셀로는 초점이 범위 끝으로 튀는 일이 있었다.
     z₂는 물리 거리라 채널과 상관없이 같다.)"""
    if P.channel == "all" and P.raw is not None and P.order:
        return prepare_channel(args, other_channel(P))
    return P


def save_explain_figures(out, P, U, M, dxo, best, focus_info, zr, rec_args, roi_size, args=None):
    """설명·발표용 그림 3장 + 리포커싱 GIF. 만든 파일 이름 목록을 돌려준다."""
    import figures as F
    from matplotlib.figure import Figure
    amp = np.abs(U)
    roi = F.pick_roi(amp, roi_size)
    tag = f"{P.name}   {P.wl_nm:g} nm   M = {M:.3f}"
    made = []

    fig = Figure(figsize=(13, 10))
    F.draw_steps(fig, P.raw, P.order, P.channel, P.chan, P.holo, amp, P.pixel, P.dx, dxo, best, tag, roi)
    fig.savefig(out / "steps.png", dpi=120)
    made.append("steps.png")

    fig = Figure(figsize=(12, 6.2))
    F.draw_compare(fig, P.holo, amp, P.dx, dxo, roi, best, tag)
    fig.savefig(out / "compare.png", dpi=130)
    made.append("compare.png")

    # 영역 둘레만 따로 재구성해 여러 z₂에서 본다 (전체보다 훨씬 빠름)
    (cy, cx, ch, cw), local = F.crop_for(P.holo.shape, roi, roi[2] // 2)
    rec = Reconstructor(P.holo[cy:cy + ch, cx:cx + cw], P.dx, P.wl, *rec_args)
    curve = (focus_info[0], focus_info[1]) if focus_info else None
    frames = F.roi_frames(rec.field, F.focus_zs(best, zr), local, roi[2])
    fig = Figure(figsize=(14, 7.5))
    F.draw_focus(fig, frames, best, curve, title=tag)
    fig.savefig(out / "focus_montage.png", dpi=110)
    made.append("focus_montage.png")

    # 채널 비교: 같은 물리 영역을 반대쪽 채널 설정으로도 복원해 나란히 (Bayer RAW일 때)
    alt = other_channel(P) if args is not None else None
    if alt:
        import metrics
        roi_phys = (roi[0] * P.dx, roi[1] * P.dx, roi[2] * P.dx)
        PA = prepare_channel(args, alt)
        a1, d1 = region_amp(P, roi_phys, best, args.iterations, args.pad)
        a2, d2 = region_amp(PA, roi_phys, best, args.iterations, args.pad)
        ms, _ = metrics.compare([(a1, d1), (a2, d2)] if P.channel != "all" else [(a2, d2), (a1, d1)])
        if P.channel == "all":
            ms = ms[::-1]
        if args.iterations:              # 반복은 진폭을 1로 잘라 평평한 곳 잡음이 0이 된다
            for m in ms:
                m["noise"] = None
        fig = Figure(figsize=(13, 7))
        F.draw_channels(fig, [(channel_name(P.channel) + F.tr(" (이번 결과)", " (this result)"), a1, d1, ms[0]),
                              (channel_name(alt), a2, d2, ms[1])], best, P.name)
        fig.savefig(out / "channel_compare.png", dpi=110)
        made.append("channel_compare.png")
        del PA

    zmin, zmax = zr
    k = 12
    step = 0.35 * (zmax - zmin) / k if zmax > zmin else 0.02 * best
    zs = [best + step * i for i in range(-k, k + 1) if zmin <= best + step * i <= zmax]
    F.save_gif(out / "refocus.gif", F.roi_frames(rec.field, zs, local, roi[2]), best, (zs[0], zs[-1]))
    made.append("refocus.gif")
    return made, roi


def resolve_session(name):
    """세션 경로: 그대로 있으면 그것, 없으면 데이터 폴더 기준으로 찾는다
    (software/에서 실행해도 'data/<세션>'이나 세션 이름만으로 된다)."""
    p = Path(name).expanduser()
    for cand in (p, ROOT / p, ROOT / "data" / p):
        if (cand / "metadata.json").exists():
            return cand
    return p


def prepare(args):
    """1–3단계(불러오기 → 영역·채널·정규화 → 기하). 명령줄과 GUI(dihm_gui.py)가 같이 쓴다."""
    folder = resolve_session(args.session) if args.session else None

    # 1) 불러오기
    if folder:
        s, b, meta = load_session(folder, args.sample)
        order = meta.get("raw", {}).get("bayer_order")
        name = folder.name
        led, geo = meta.get("led", {}), meta.get("geometry_mm", {})
        wl_nm = args.wavelength or led.get("wavelength_nm")
        z1 = args.z1 if args.z1 is not None else geo.get("z1_source_to_sample")
        z2 = args.z2 if args.z2 is not None else geo.get("z2_sample_to_sensor")
        pixel = args.pixel or meta.get("pixel_pitch_um", PIXEL_UM)
        source = {"session": shown_path(folder), "sample_override": shown_path(args.sample)}
    else:
        if not args.sample:
            die("세션 폴더나 --sample을 주세요.")
        s = load_image(args.sample) - np.float32(args.black)
        b = load_image(args.background) - np.float32(args.black) if args.background else None
        order, name = args.bayer, Path(args.sample).stem
        wl_nm, z1, z2 = args.wavelength, args.z1, args.z2
        pixel = args.pixel or PIXEL_UM
        source = {"sample": shown_path(args.sample), "background": shown_path(args.background)}
    if not wl_nm:
        die("파장이 없습니다. --wavelength(nm)를 주세요.")
    wl = wl_nm / 1000.0   # μm

    # 2) 영역·채널·정규화
    if args.roi:
        x, y, w, h = args.roi
        x, y = x - x % 2, y - y % 2    # Bayer 순서 유지
        s = s[y:y + h, x:x + w]
        b = None if b is None else b[y:y + h, x:x + w]
    raw = s if (order and s.ndim == 2) else None     # 처리 단계 그림용 (Bayer 원본)
    if order and s.ndim == 2:
        s, b, factor, channel, sig = select_bayer(s, b, order, args.channel)
        log(f"Bayer {order}, 위치별 배경 신호 {[round(v) for v in sig]} → 채널 {channel}")
    else:
        s, b, channel = select_rgb(s, b, args.channel)
        factor = 1
        log(f"채널: {channel}")
    dx = pixel * factor
    holo, norm_note = normalize(s, b, bayer=bool(order) and channel == "all" and s.ndim == 2)
    log(f"홀로그램 {holo.shape[1]}×{holo.shape[0]}, 센서면 픽셀 {dx:.2f} μm, 파장 {wl_nm:g} nm")

    # 3) 기하
    L = None
    z1_fixed = None
    if args.plane_wave or z1 is None:
        if not args.plane_wave:
            warn("z₁(광원–시료)을 몰라 평면파(M = 1)로 계산합니다. 점광원이면 거리와 크기가 M배 틀어집니다.")
    elif z2 is not None:
        L = z1 + z2
    else:
        z1_fixed = z1
    return argparse.Namespace(folder=folder, name=name, source=source, holo=holo, dx=dx, wl=wl,
                              wl_nm=wl_nm, channel=channel, norm_note=norm_note, pixel=pixel,
                              z1=z1, z2=z2, z1_fixed=z1_fixed, L=L,
                              raw=raw, order=order, chan=s)   # 처리 단계 그림용


def focus_range(args, prep):
    """자동 초점 z₂ 탐색 범위 (mm)."""
    if args.zrange:
        zmin, zmax = args.zrange
    elif prep.z2:
        zmin, zmax = 0.5 * prep.z2, 1.5 * prep.z2
    else:
        zmin, zmax = 0.3, 10.0
    if prep.L is not None:
        zmax = min(zmax, 0.95 * prep.L)
    return zmin, zmax


def main():
    args = build_parser().parse_args()
    t0 = time.time()
    P = prepare(args)
    folder, name, source, holo, dx, wl = P.folder, P.name, P.source, P.holo, P.dx, P.wl
    wl_nm, channel, norm_note, pixel = P.wl_nm, P.channel, P.norm_note, P.pixel
    z1, z2, z1_fixed, L = P.z1, P.z2, P.z1_fixed, P.L

    # 4) 자동 초점
    focus_info = None
    if args.focus is not None:
        best = args.focus
    else:
        zmin, zmax = focus_range(args, P)
        PF = focus_prep(args, P)
        log(f"자동 초점: z₂ {zmin:.3f}–{zmax:.3f} mm, 지표 {args.metric}, 가운데 {args.af_roi} 픽셀"
            + (f" ({PF.channel} 픽셀로 찾음)" if PF is not P else ""))
        best, coarse, fine = autofocus(PF.holo, PF.dx, wl, z1_fixed, L, zmin, zmax, args.steps,
                                       args.metric, args.af_roi, args.pad)
        del PF
        focus_info = (coarse, fine)
        log(f"  가장 선명한 z₂ = {best:.3f} mm")

    # 5) 전체 영역 재구성
    zr = focus_range(args, P) if args.focus is None else (0.8 * best, 1.2 * best)
    rec = Reconstructor(holo, dx, wl, z1_fixed, L, args.pad)
    U, M, dxo = rec.field(best, args.iterations)
    amp = np.abs(U)
    phase = np.angle(U)
    log(f"재구성: z₂ = {best:.3f} mm, 배율 M = {M:.4f}, 시료면 픽셀 {dxo:.3f} μm"
        + (f", 공액상 반복 {args.iterations}회" if args.iterations else ""))

    # 6) 저장
    out = Path(args.out).expanduser() if args.out else ROOT / "results" / name
    out.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    a8, (av0, av1) = to8(amp)
    Image.fromarray(a8).save(out / "amplitude.png")
    Image.fromarray(to8(phase, vmin=-np.pi, vmax=np.pi)[0]).save(out / "phase.png")
    h8, (hv0, hv1) = to8(holo)
    Image.fromarray(h8).save(out / "hologram.png")
    tag = f"z2 = {best:.3f} mm, M = {M:.3f}, {wl_nm:g} nm, channel {channel}"
    save_figure(out / "amplitude_scalebar.png", amp, dxo, f"Amplitude ({tag})", vmin=av0, vmax=av1)
    save_figure(out / "phase_scalebar.png", phase, dxo, f"Phase ({tag})", cmap="twilight",
                vmin=-np.pi, vmax=np.pi, cbar="rad")
    save_figure(out / "hologram_scalebar.png", holo, dx, f"Normalized hologram (sensor plane, {dx:.2f} µm px)",
                vmin=hv0, vmax=hv1)
    if focus_info:
        coarse, fine = focus_info
        save_focus_curve(out / "focus_curve.png", coarse, fine, best, args.metric)
        with open(out / "focus_curve.csv", "w", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["z2_mm", "sharpness", "pass"])
            for zz, ss in zip(*coarse):
                wr.writerow([f"{zz:.5f}", f"{ss:.6g}", "coarse"])
            for zz, ss in zip(*fine):
                wr.writerow([f"{zz:.5f}", f"{ss:.6g}", "fine"])
    if args.save_field:
        np.save(out / "field.npy", U.astype(np.complex64))
    if args.stack:
        sd = out / "stack"
        sd.mkdir(exist_ok=True)
        step = 0.02 if not focus_info else float(focus_info[0][0][1] - focus_info[0][0][0])
        for i, zz in enumerate(best + step * (np.arange(args.stack) - args.stack // 2)):
            Uz, _, _ = rec.field(float(zz))
            Image.fromarray(to8(np.abs(Uz), vmin=av0, vmax=av1)[0]).save(sd / f"z2_{zz:07.4f}mm.png")
        log(f"  초점 주변 {args.stack}면 저장: {sd}")

    figs, roi = [], None
    if folder:
        try:
            cams = save_camera_images(folder, out)
            if cams:
                log(f"  카메라 원본 그림: {', '.join(cams)}")
                figs += cams
        except Exception as e:  # noqa: BLE001
            warn(f"카메라 원본 그림을 만들지 못했습니다: {type(e).__name__}: {e}")
    if not args.no_figures:
        try:
            more, roi = save_explain_figures(out, P, U, M, dxo, best, focus_info, zr, (z1_fixed, L, args.pad),
                                             args.roi_size, args)
            figs += more
            log(f"  설명용 그림: {', '.join(more)} (영역 x={roi[1]}, y={roi[0]}, {roi[2]} 픽셀)")
        except Exception as e:  # noqa: BLE001  그림 실패가 결과 저장을 막지 않게
            warn(f"설명용 그림을 만들지 못했습니다: {type(e).__name__}: {e}")

    info = {
        "program": "reconstruct.py", "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": source, "wavelength_nm": wl_nm, "channel": channel,
        "sensor_pixel_um": pixel, "hologram_pixel_um": dx, "roi": args.roi,
        "normalization": norm_note,
        "geometry": {"model": "plane wave" if (L is None and z1_fixed is None) else "point source (Fresnel scaling)",
                     "z1_mm_input": z1, "z2_mm_input": z2,
                     "L_source_to_sensor_mm": L, "z1_fixed_mm": z1_fixed},
        "z2_best_mm": best, "magnification": M, "object_pixel_um": dxo,
        "z_reconstruction_object_coords_um": rec.geometry(best)[1],
        "autofocus": None if not focus_info else {"metric": args.metric, "af_roi": args.af_roi,
                                                  "range_mm": [float(focus_info[0][0][0]), float(focus_info[0][0][-1])]},
        "iterations": args.iterations, "pad": args.pad,
        "figures": figs, "figure_roi_yxn": list(roi) if roi else None,
        "seconds": round(time.time() - t0, 1),
    }
    if folder and (folder / "truth.json").exists():
        info["validation"] = validate(folder, amp, dxo, best, out)
    (out / "reconstruction.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n결과: {out}  ({info['seconds']} s)")


if __name__ == "__main__":
    main()
