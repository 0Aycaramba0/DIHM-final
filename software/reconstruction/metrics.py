"""복원 영상의 선명도·잡음 측정 (해상도 타깃 없이 시료 안의 작은 점으로 비교할 때).
compare_resolution.py, figures.py(채널 비교), dihm_gui.py가 같이 쓴다. numpy만 쓴다."""

import math

import numpy as np


def local_min_mask(a, r):
    from numpy.lib.stride_tricks import sliding_window_view
    pad = np.pad(a, r, mode="edge")
    mn = sliding_window_view(pad, (2 * r + 1, 2 * r + 1)).min(axis=(2, 3))
    return a <= mn


def find_dots(amp, dxo, noise, max_n=40):
    """작은 어두운 외딴 점 위치 (y, x) 목록.
    - 주변(반지름 약 8 μm 고리)보다 잡음의 5배 이상 어둡고
    - 그 고리가 평평하며(고리 표준편차 < 깊이의 30 %: 간섭 고리 위의 극소를 뺀다)
    - 큰 물체 근처가 아닌 곳(넓게 흐린 진폭이 전체 중앙값의 ±8 % 안)."""
    r = max(2, int(math.ceil(8 / dxo)))
    sm = F_blur(amp, 0.6)
    wide = F_blur(amp, 15 / dxo)
    med = float(np.median(amp))
    cand = local_min_mask(sm, r) & (np.abs(wide - med) < 0.08 * med)
    m = 2 * r
    cand[:m] = cand[-m:] = False
    cand[:, :m] = cand[:, -m:] = False
    ys, xs = np.nonzero(cand)
    pts = []
    for y, x in zip(ys, xs):
        ring = np.r_[sm[y - r, x - r:x + r + 1], sm[y + r, x - r:x + r + 1], sm[y - r:y + r + 1, x - r], sm[y - r:y + r + 1, x + r]]
        depth = float(np.median(ring) - sm[y, x])
        if depth > 5 * noise * float(np.median(ring)) and float(ring.std()) < 0.3 * depth:
            pts.append((depth, y, x))
    pts.sort(reverse=True)
    keep = []
    for d, y, x in pts:                                 # 서로 2r 이상 떨어진 것만
        if all((y - yy) ** 2 + (x - xx) ** 2 > (2 * r) ** 2 for yy, xx in keep):
            keep.append((y, x))
        if len(keep) >= max_n:
            break
    return keep


def F_blur(a, sigma):
    """가우시안 흐림 (FFT, 가장자리 반사)."""
    if sigma <= 0:
        return a
    a = a.astype(np.float32)
    pad = int(3 * sigma) + 1
    big = np.pad(a, pad, mode="reflect")
    fy = np.fft.fftfreq(big.shape[0])[:, None]
    fx = np.fft.fftfreq(big.shape[1])[None, :]
    G = np.exp(-2 * (np.pi * sigma) ** 2 * (fx ** 2 + fy ** 2))
    return np.fft.ifft2(np.fft.fft2(big) * G).real[pad:-pad, pad:-pad].astype(np.float32)


def dot_fwhm(amp, y, x, dxo):
    """점의 방사 평균 단면에서 반치폭 (μm). 극소를 ±2픽셀 안에서 다시 찾는다."""
    r = max(3, int(math.ceil(8 / dxo)))
    h, w = amp.shape
    y0, x0 = max(r + 2, min(h - r - 3, y)), max(r + 2, min(w - r - 3, x))
    win = amp[y0 - 2:y0 + 3, x0 - 2:x0 + 3]
    dy, dx = np.unravel_index(np.argmin(win), win.shape)
    y0, x0 = y0 - 2 + dy, x0 - 2 + dx
    patch = amp[y0 - r:y0 + r + 1, x0 - r:x0 + r + 1].astype(float)
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    rr = np.hypot(yy, xx).ravel()
    v = patch.ravel()
    rb = np.rint(rr).astype(int)                      # 1픽셀 간격 고리별 평균
    bins = np.arange(0, r + 1)
    prof = np.array([v[rb == a].mean() for a in bins])
    bg = float(np.median(v[rr > 0.8 * r]))
    core = float(prof[0])
    if bg <= core:
        return None
    half = core + 0.5 * (bg - core)
    k = int(np.argmax(prof >= half))
    if k == 0 or prof[k] < half:
        return None
    rh = bins[k - 1] + (half - prof[k - 1]) / max(prof[k] - prof[k - 1], 1e-9)
    return 2 * rh * dxo


def flat_noise(amp, size):
    """가장 평평한 size×size 영역의 표준편차 / 평균."""
    h, w = amp.shape
    best = None
    for y in range(0, h - size + 1, max(size // 2, 4)):
        for x in range(0, w - size + 1, max(size // 2, 4)):
            t = amp[y:y + size, x:x + size]
            v = float(t.std() / max(t.mean(), 1e-9))
            best = v if best is None else min(best, v)
    return best



def compare(items, max_dots=40):
    """items = [(진폭, 시료면 픽셀 μm), ...] (같은 물리 영역). 첫 번째에서 외딴 점을 찾아
    모든 영상에서 같은 점의 반치폭을 잰다. [{"noise", "dot_um", "dots_n"}], 점 목록(첫 영상 좌표)."""
    ref_amp, ref_dx = items[0]
    noises = [flat_noise(a, max(8, int(25 / d))) for a, d in items]
    dots = find_dots(ref_amp, ref_dx, noises[0], max_dots)
    out = []
    for (a, d), nz in zip(items, noises):
        s = ref_dx / d
        ws = [dot_fwhm(a, int(round(y * s)), int(round(x * s)), d) for y, x in dots]
        ws = [v for v in ws if v is not None]
        out.append({"noise": nz, "dot_um": float(np.median(ws)) if ws else None, "dots_n": len(ws)})
    return out, dots
