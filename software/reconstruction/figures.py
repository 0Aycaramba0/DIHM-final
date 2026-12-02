"""설명·발표용 그림 (PC에서 씀). reconstruct.py(파일 저장)와 dihm_gui.py(화면)가 같은 함수로 그린다.

  draw_steps    처리 단계 4칸: ① 센서 RAW(Bayer) → ② 한 색 픽셀만 → ③ 배경으로 나눈 홀로그램 → ④ 초점 복원
  draw_compare  같은 영역의 복원 전(홀로그램)과 복원 후(초점면 진폭)를 나란히
  draw_focus    초점 곡선 + 여러 z₂에서 본 같은 영역 (흐린 동심원 → 선명한 점·선)
  save_gif      z₂를 훑는 리포커싱 동영상(GIF)

모든 draw_* 함수는 matplotlib Figure 하나에 그린다. 재구성 계산은 하지 않고, 호출하는 쪽이
field(z) → (복소 광파, 배율, 시료면 픽셀)을 넘겨 준다.
"""

import numpy as np

KO_FONTS = ("Apple SD Gothic Neo", "AppleGothic", "Malgun Gothic", "NanumGothic", "Nanum Gothic",
            "Noto Sans CJK KR", "Noto Sans KR", "UnDotum")
FILTER_RGB = {"R": (1.0, 0.25, 0.2), "G": (0.25, 0.95, 0.25), "B": (0.3, 0.45, 1.0)}
SITES = ((0, 0), (0, 1), (1, 0), (1, 1))
_KO = None


def korean():
    """한글 글꼴이 있으면 matplotlib에 설정하고 True (없으면 영어 제목을 쓴다)."""
    global _KO
    if _KO is None:
        from matplotlib import font_manager, rcParams
        names = {f.name for f in font_manager.fontManager.ttflist}
        pick = next((n for n in KO_FONTS if n in names), None)
        if pick:
            rcParams["font.family"] = [pick, "DejaVu Sans"]   # 한글 없는 기호(µ, ₂)는 DejaVu로
            rcParams["axes.unicode_minus"] = False
        _KO = pick is not None
    return _KO


def tr(ko, en):
    return ko if korean() else en


# ---------------------------------------------------------------- 도우미

def nice_bar(width_um):
    for v in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000):
        if v >= width_um / 6:
            return v
    return 5000


def scalebar(ax, w_um, h_um, color="yellow"):
    bar = nice_bar(w_um)
    x0, y0 = 0.05 * w_um, 0.92 * h_um
    ax.plot([x0, x0 + bar], [y0, y0], color=color, lw=3, solid_capstyle="butt")
    ax.text(x0 + bar / 2, y0 - 0.025 * h_um, f"{bar:g} µm", color=color, ha="center", va="bottom",
            fontsize=9, fontweight="bold")


def limits(img, lo=0.5, hi=99.5):
    h, w = img.shape
    s = img[::max(1, h // 512), ::max(1, w // 512)]
    vmin, vmax = (float(v) for v in np.percentile(s, [lo, hi]))
    return vmin, (vmax if vmax > vmin else vmin + 1e-6)


def show(ax, img, dx, title, cmap="gray", vmin=None, vmax=None, bar=True, fontsize=10):
    h, w = img.shape
    if vmin is None or vmax is None:
        vmin, vmax = limits(img)
    ax.imshow(img, cmap=cmap, vmin=vmin, vmax=vmax, extent=(0, w * dx, h * dx, 0), interpolation="nearest")
    ax.set_title(title, fontsize=fontsize)
    ax.set_xticks([])
    ax.set_yticks([])
    if bar:
        scalebar(ax, w * dx, h * dx)


def box(ax, roi, dx, color="orange"):
    """roi = (y0, x0, 크기) 를 픽셀 dx(µm) 좌표로 표시."""
    from matplotlib.patches import Rectangle
    y0, x0, n = roi
    ax.add_patch(Rectangle((x0 * dx, y0 * dx), n * dx, n * dx, fill=False, ec=color, lw=1.5))


def pick_roi(amp, size):
    """복원 진폭에서 구조가 가장 뚜렷한 정사각 영역 (y0, x0, 크기). 가장자리 5 %는 뺀다."""
    h, w = amp.shape
    size = int(min(size, h, w)) // 2 * 2
    a = np.abs(amp - np.median(amp))
    m = int(0.05 * min(h, w))
    step = max(size // 4, 8)
    best, by, bx = -1.0, (h - size) // 2, (w - size) // 2
    for y in range(m, max(h - size - m, m) + 1, step):
        for x in range(m, max(w - size - m, m) + 1, step):
            v = float(a[y:y + size:2, x:x + size:2].mean())
            if v > best:
                best, by, bx = v, y, x
    return by, bx, size


def crop_for(shape, roi, margin):
    """roi 둘레에 margin을 더한 계산 영역 (y0, x0, 높이, 너비)과 그 안에서 roi의 위치 (ly, lx).
    작은 영역만 재구성해도 가장자리 효과가 roi에 들어오지 않게 여유를 둔다."""
    h, w = shape
    y0, x0, n = roi
    cy0, cx0 = max(0, y0 - margin), max(0, x0 - margin)
    cy1, cx1 = min(h, y0 + n + margin), min(w, x0 + n + margin)
    return (cy0, cx0, cy1 - cy0, cx1 - cx0), (y0 - cy0, x0 - cx0)


def focus_zs(best, zr, n=5, frac=0.35):
    """초점 변화 그림에 쓸 z₂ 몇 개: best를 가운데 두고 탐색 범위의 ±frac 안에서 고르게."""
    zmin, zmax = zr
    span = (zmax - zmin) if zmax > zmin else 0.4 * best
    d = frac * span
    lo, hi = max(zmin, best - d, 0.05), min(zmax, best + d)
    # 범위 끝에 걸리면 반대쪽으로 넓혀 그림 간격을 고르게 유지한다
    if best - lo < d:
        hi = min(zmax, hi + (d - (best - lo)))
    if hi - best < d:
        lo = max(zmin, 0.05, lo - (d - (hi - best)))
    zs = np.linspace(lo, hi, n)
    zs[int(np.argmin(np.abs(zs - best)))] = best     # 초점면은 정확히 넣는다
    return [float(z) for z in np.sort(zs)]


def roi_frames(field, zs, local, n):
    """field(z) → (U, M, dxo) 로 각 z₂에서 roi 진폭을 잘라 [(z, 진폭, 시료면 픽셀)]."""
    ly, lx = local
    out = []
    for z in zs:
        U, _, dxo = field(z)
        out.append((z, np.abs(U[ly:ly + n, lx:lx + n]).astype(np.float32), dxo))
    return out


def mosaic_rgb(raw, order, y0, x0, k=12):
    """Bayer 원본 k×k 픽셀을 필터 색으로 칠한 RGB (어느 픽셀이 어느 색인지 보이게)."""
    y0, x0 = y0 - y0 % 2, x0 - x0 % 2
    patch = raw[y0:y0 + k, x0:x0 + k].astype(np.float32)
    v = np.clip(patch / max(float(np.percentile(raw[::8, ::8], 99.5)), 1.0), 0, 1)
    rgb = np.zeros(patch.shape + (3,), np.float32)
    for (dy, dx), c in zip(SITES, order):
        rgb[dy::2, dx::2] = v[dy::2, dx::2, None] * np.array(FILTER_RGB.get(c, (1, 1, 1)))
    return rgb


# ---------------------------------------------------------------- 그림

def draw_steps(fig, raw, order, channel, chan, holo, amp, dx_raw, dx_chan, dxo, z, title="", roi=None, offset=(0, 0)):
    """처리 단계 4칸. raw: Bayer 원본(흑레벨 뺀 값, 없으면 None), chan: 고른 색 픽셀만 (배경으로 나누기 전),
    holo: 정규화 홀로그램, amp: 복원 진폭. offset: holo·amp가 chan의 일부(미리보기)일 때 그 시작 위치."""
    korean()
    fig.clear()
    axs = fig.subplots(2, 2)
    a1, a2, a3, a4 = axs.ravel()
    if raw is not None and order:
        h, w = raw.shape
        gray = raw[:h // 2 * 2, :w // 2 * 2].reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3))
        show(a1, gray, dx_raw * 2, tr("① 센서 RAW 원본 (Bayer 모자이크)", "1. Sensor RAW (Bayer mosaic)"))
        cy, cx = h // 2, w // 2
        ins = a1.inset_axes([0.64, 0.05, 0.33, 0.40])
        ins.imshow(mosaic_rgb(raw, order, cy, cx), interpolation="nearest")
        ins.set_xticks([])
        ins.set_yticks([])
        ins.set_title(tr(f"확대: 색 필터 {order}", f"zoom: filter {order}"), fontsize=8, color="white",
                      backgroundcolor="black")
    else:
        a1.text(0.5, 0.5, tr("RAW 원본 없음 (JPEG 입력)", "no RAW (JPEG input)"), ha="center", va="center",
                transform=a1.transAxes)
        a1.set_axis_off()
    if channel in ("R", "G", "B"):
        t2 = tr(f"② {channel} 픽셀만 고름 (LED 색에 반응)", f"2. {channel} pixels only")
    else:
        t2 = tr("② 모든 픽셀 사용", "2. all pixels")
    show(a2, chan, dx_chan, t2)
    oy, ox = offset
    if holo.shape != chan.shape:
        box(a2, (oy, ox, holo.shape[0]), dx_chan, "cyan")
    show(a3, holo, dx_chan, tr("③ 배경으로 나눔 = 홀로그램 (동심원 무늬)", "3. divided by background = hologram"))
    show(a4, amp, dxo, tr(f"④ 초점 복원: z₂ = {z:.3f} mm", f"4. refocused: z2 = {z:.3f} mm"))
    if roi is not None:
        box(a3, roi, dx_chan)
        box(a4, roi, dxo)
    finish(fig, title)


def draw_compare(fig, holo, amp, dx, dxo, roi, z, title=""):
    """같은 영역의 복원 전·후."""
    korean()
    fig.clear()
    a1, a2 = fig.subplots(1, 2)
    y0, x0, n = roi
    show(a1, holo[y0:y0 + n, x0:x0 + n], dx, tr("복원 전: 센서에 찍힌 홀로그램", "before: hologram on sensor"),
         fontsize=11)
    show(a2, amp[y0:y0 + n, x0:x0 + n], dxo, tr(f"복원 후: z₂ = {z:.3f} mm에 초점", f"after: focused at z2 = {z:.3f} mm"),
         fontsize=11)
    finish(fig, title)


def draw_focus(fig, frames, best, curve=None, metric="ToG", title=""):
    """위: 초점 곡선(있으면)과 그림 위치 표시. 아래: 각 z₂에서 본 같은 영역. 초점면은 빨간 테두리."""
    korean()
    fig.clear()
    n = len(frames)
    gs = fig.add_gridspec(2 if curve else 1, n, height_ratios=[1, 1.25] if curve else None)
    letters = "ABCDEFGHIJ"
    if curve:
        ax = fig.add_subplot(gs[0, :])
        (cz, cs), (fz, fs) = curve
        ax.plot(cz, cs, "o-", ms=3, color="tab:blue", label=tr("선명도", "sharpness"))
        ax.plot(fz, fs, ".-", ms=3, color="tab:orange")
        ax.axvline(best, color="r", ls="--", lw=1)
        for i, (z, _, _) in enumerate(frames):
            sv = float(np.interp(z, cz, cs))
            ax.plot([z], [sv], "s", ms=9, mfc="white", mec="k")
            ax.annotate(letters[i], (z, sv), textcoords="offset points", xytext=(0, 9), ha="center",
                        fontsize=10, fontweight="bold")
        ax.set_xlabel(tr("z₂ (시료–센서 거리, mm)", "z2 (sample-sensor, mm)"))
        ax.set_ylabel(tr(f"선명도 ({metric})", f"sharpness ({metric})"))
        ax.set_title(tr(f"초점 곡선: 가장 선명한 z₂ = {best:.3f} mm", f"focus curve: best z2 = {best:.3f} mm"),
                     fontsize=10)
    vmin = min(limits(a)[0] for _, a, _ in frames)
    vmax = max(limits(a)[1] for _, a, _ in frames)
    row = 1 if curve else 0
    for i, (z, a, dxo) in enumerate(frames):
        ax = fig.add_subplot(gs[row, i])
        is_best = abs(z - best) < 1e-9
        lab = f"{letters[i]}  z₂ = {z:.2f} mm" + (tr(" (초점)", " (focus)") if is_best else "")
        show(ax, a, dxo, lab, vmin=vmin, vmax=vmax, bar=(i == 0), fontsize=9)
        if is_best:
            for s in ax.spines.values():
                s.set_visible(True)
                s.set_edgecolor("red")
                s.set_linewidth(3)
    finish(fig, title)


def draw_channels(fig, items, z, title=""):
    """같은 영역을 두 채널 설정으로 복원한 것을 나란히. items = [(이름, 진폭, 시료면 픽셀, 측정)].
    측정: {"noise", "dot_um", "dots_n"} (metrics.compare). 점이 작을수록 선명, 잡음은 작을수록 깨끗."""
    korean()
    fig.clear()
    axs = fig.subplots(1, len(items))
    vmin = min(limits(a)[0] for _, a, _, _ in items)
    vmax = max(limits(a)[1] for _, a, _, _ in items)
    dots = [m.get("dot_um") for *_, m in items]
    best_dot = min((d for d in dots if d), default=None)
    noises = [m["noise"] for *_, m in items if m.get("noise") is not None]
    for ax, (name, a, dxo, m) in zip(np.atleast_1d(axs), items):
        lines = [name, tr(f"시료면 픽셀 {dxo:.2f} µm", f"pixel {dxo:.2f} µm")]
        if m.get("dot_um"):
            star = " ◀" if m["dot_um"] == best_dot and len([d for d in dots if d]) > 1 else ""
            lines.append(tr(f"점 크기 {m['dot_um']:.1f} µm ({m['dots_n']}개){star}",
                            f"dot {m['dot_um']:.1f} µm (n={m['dots_n']}){star}"))
        else:
            lines.append(tr("점 크기: 잴 점 없음", "dot: none found"))
        if m.get("noise") is None:
            lines.append(tr("잡음: 공액상 반복 때는 비교 안 함", "noise: n/a with iterations"))
        else:
            star = " ◀" if m["noise"] == min(noises) else ""
            lines.append(tr(f"잡음 {m['noise'] * 100:.2f} %{star}", f"noise {m['noise'] * 100:.2f} %{star}"))
        show(ax, a, dxo, "\n".join(lines), vmin=vmin, vmax=vmax, fontsize=10)
    note = tr("◀: 더 좋은 쪽 (점 크기는 작을수록 선명, 잡음은 작을수록 깨끗)",
              "◀: better (smaller dot = sharper, lower noise = cleaner)")
    fig.text(0.5, 0.01, note, ha="center", fontsize=9, color="dimgray")
    finish(fig, (title + "   " if title else "") + tr(f"채널 비교 (z₂ = {z:.3f} mm, 같은 영역)",
                                                       f"channel comparison (z2 = {z:.3f} mm)"), bottom=0.04)


def bayer_rgb(raw, order, black):
    """Bayer RAW(16비트 눈금) → 절반 크기 RGB (흑레벨 뺀 선형 값, float32). 색 보정 없이 센서가 받은 그대로라
    청색 LED면 파랗게 보인다. G는 두 위치의 평균."""
    h, w = raw.shape
    raw = raw[:h // 2 * 2, :w // 2 * 2].astype(np.float32) - np.float32(black)
    ch = {"R": [], "G": [], "B": []}
    for (dy, dx), c in zip(SITES, order):
        ch.setdefault(c, []).append(raw[dy::2, dx::2])
    out = np.stack([np.mean(ch[c], axis=0) if ch[c] else np.zeros_like(raw[::2, ::2]) for c in "RGB"], axis=-1)
    return np.clip(out, 0, None)


def rgb8(imgs, gamma=2.2):
    """여러 RGB 영상을 같은 눈금(가장 밝은 채널의 99.9 %)으로 8비트로. 채널끼리 비율은 그대로 둔다
    (화이트밸런스 없음). gamma는 화면에서 어두운 곳이 보이게 하는 표시용 보정."""
    top = max(float(np.percentile(im[::4, ::4], 99.9)) for im in imgs) or 1.0
    return [(np.clip(im / top, 0, 1) ** (1 / gamma) * 255 + 0.5).astype(np.uint8) for im in imgs]


def draw_camera(fig, items, dx, title="", note=""):
    """카메라 원본 나란히. items = [(제목, RGB 8비트)], dx = 절반 크기 영상의 센서면 픽셀 µm."""
    korean()
    fig.clear()
    axs = np.atleast_1d(fig.subplots(1, len(items)))
    for ax, (name, img) in zip(axs, items):
        h, w = img.shape[:2]
        ax.imshow(img, extent=(0, w * dx, h * dx, 0), interpolation="nearest")
        ax.set_title(name, fontsize=11)
        ax.set_xticks([])
        ax.set_yticks([])
        scalebar(ax, w * dx, h * dx, color="white")
    if note:
        fig.text(0.5, 0.015, note, ha="center", fontsize=8.5, color="dimgray")
    finish(fig, title, bottom=0.05 if note else 0.0)


def finish(fig, title, bottom=0.0):
    if title:
        fig.suptitle(title, fontsize=11)
    fig.tight_layout(rect=(0, bottom, 1, 0.96 if title else 1))


def save_gif(path, frames, best, zr, size=520, ms=110):
    """z₂를 훑는 리포커싱 GIF. 아래 막대에 지금 z₂(흰색)와 초점(빨강) 위치를 표시한다. 왕복 재생."""
    from PIL import Image, ImageDraw, ImageFont
    vmin = min(limits(a)[0] for _, a, _ in frames)
    vmax = max(limits(a)[1] for _, a, _ in frames)
    try:
        font = ImageFont.load_default(size=22)
    except TypeError:          # 오래된 Pillow
        font = ImageFont.load_default()
    zmin, zmax = zr
    step = abs(frames[1][0] - frames[0][0]) if len(frames) > 1 else 1.0
    imgs = []
    for z, a, _ in frames:
        g = (np.clip((a - vmin) / (vmax - vmin), 0, 1) * 255).astype(np.uint8)
        im = Image.fromarray(g, "L").resize((size, size), Image.BILINEAR).convert("RGB")
        canvas = Image.new("RGB", (size, size + 56), "black")
        canvas.paste(im, (0, 0))
        d = ImageDraw.Draw(canvas)
        d.text((10, size + 4), f"z2 = {z:.3f} mm", fill="white", font=font)
        if abs(z - best) <= 0.5 * step:
            d.text((size - 150, size + 4), "IN FOCUS", fill=(255, 80, 80), font=font)
        y = size + 42
        d.line([(10, y), (size - 10, y)], fill=(120, 120, 120), width=3)

        def xpos(v):
            return 10 + (size - 20) * (v - zmin) / max(zmax - zmin, 1e-9)

        d.line([(xpos(best), y - 8), (xpos(best), y + 8)], fill=(255, 60, 60), width=3)
        d.ellipse([xpos(z) - 6, y - 6, xpos(z) + 6, y + 6], fill="white")
        imgs.append(canvas)
    seq = imgs + imgs[-2:0:-1]
    seq[0].save(path, save_all=True, append_images=seq[1:], duration=ms, loop=0, optimize=True)
