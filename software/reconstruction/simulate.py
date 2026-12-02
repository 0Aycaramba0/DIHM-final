#!/usr/bin/env python3
"""재구성 코드 검증용 시뮬레이션 홀로그램 만들기 (PC에서 실행)

점광원에서 나온 구면파가 시료를 비추고, 시료를 지난 빛이 z₂만큼 전파해 센서에 닿는
과정을 각스펙트럼법으로 직접 계산한다. Fresnel 스케일링을 쓰지 않고 구면파를 그대로
전파하므로, reconstruct.py의 배율 보정을 독립적으로 확인할 수 있다.

시료: 폭을 아는 불투명 막대 묶음(세 줄, 세로·가로)과 반투명 원판.
센서: 1.12 μm 픽셀(계산은 더 촘촘한 격자에서 한 뒤 픽셀 면적으로 평균), Bayer RGGB,
      10비트 양자화, 산탄 잡음, 흑레벨 64(10비트).

결과는 capture.py 세션과 같은 형식이고 정답(truth.json, truth.png)이 더 들어 있다.
  python reconstruction/simulate.py                       → data/sim_default/
  python reconstruction/reconstruct.py data/sim_default   → 정답과 비교까지 출력
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reconstruct import PIXEL_UM, ROOT, asm_kernel, fast_len, log  # noqa: E402

BLACK16 = 4096          # 흑레벨 64 (10비트) × 64
FULL16 = 1023 * 64      # 10비트 최댓값의 16비트 눈금


def make_target(X, Y, fov):
    """시료면 투과율 t(x, y)와 정답 목록. X, Y: 시료면 좌표 (μm)."""
    t = np.ones(np.broadcast(X, Y).shape, np.complex64)
    groups, disks = [], []
    widths = [1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0]
    xs = np.linspace(-0.35, 0.35, len(widths)) * fov
    for w, cx in zip(widths, xs):
        for orient, cy in (("v", -0.17 * fov), ("h", -0.04 * fov)):
            for k in (-1, 0, 1):
                if orient == "v":
                    bar = (np.abs(X - (cx + 2 * k * w)) < w / 2) & (np.abs(Y - cy) < 2.5 * w)
                else:
                    bar = (np.abs(Y - (cy + 2 * k * w)) < w / 2) & (np.abs(X - cx) < 2.5 * w)
                t[bar] = 0
            groups.append({"width_um": w, "orient": orient, "center_um": [float(cx), float(cy)]})
    for d, cx in zip([4.0, 6.5, 10.0, 20.0], np.linspace(-0.3, 0.3, 4) * fov):
        cy = 0.17 * fov
        disk = (X - cx) ** 2 + (Y - cy) ** 2 < (d / 2) ** 2
        t[disk] = np.complex64(0.5 * np.exp(1j * 1.0))   # 진폭 0.5, 위상 1 rad
        disks.append({"diameter_um": d, "center_um": [float(cx), float(cy)],
                      "amplitude": 0.5, "phase_rad": 1.0})
    return t, groups, disks


def simulate(args):
    os_ = args.oversample
    n_px = args.size - args.size % 2
    p = PIXEL_UM / os_                      # 계산 격자 간격 (μm)
    n = n_px * os_
    npad = fast_len(n * 1.5)
    wl = args.wavelength / 1000.0
    z1, z2 = args.z1 * 1000.0, args.z2 * 1000.0
    M = (z1 + z2) / z1 if z1 > 0 else 1.0
    fov_obj = n * p / M                     # 센서 시야를 시료면으로 옮긴 크기

    c = (np.arange(npad) - (npad - 1) / 2) * p
    X, Y = c[None, :], c[:, None]
    if z1 > 0:   # 구면파 조명 (정확한 거리, 상수 위상 제외)
        r2 = X * X + Y * Y
        illum = np.exp(1j * 2 * np.pi / wl * (np.sqrt(r2 + z1 * z1) - z1)) * (z1 / np.sqrt(r2 + z1 * z1))
        illum = illum.astype(np.complex64)
    else:
        illum = np.ones((npad, npad), np.complex64)
    t, groups, disks = make_target(X, Y, fov_obj)

    H = asm_kernel((npad, npad), p, wl, z2)
    sl = slice((npad - n) // 2, (npad - n) // 2 + n)

    def sensor_intensity(field):
        U = np.fft.ifft2(np.fft.fft2(field) * H)[sl, sl]
        I = (np.abs(U) ** 2).astype(np.float32)
        return I.reshape(n_px, os_, n_px, os_).mean(axis=(1, 3))   # 픽셀 면적 평균

    log(f"계산 격자 {npad}×{npad}, 간격 {p:.3f} μm, M = {M:.4f}, 시료면 시야 {fov_obj:.0f} μm")
    I_s = sensor_intensity(illum * t)
    I_b = sensor_intensity(illum)
    scale = 1.0 / float(I_b.mean())
    I_s *= scale
    I_b *= scale

    rng = np.random.default_rng(args.seed)
    gains = np.array(args.bayer_gains, np.float32)
    gain_map = np.empty((n_px, n_px), np.float32)
    for k, (dy, dx) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1))):
        gain_map[dy::2, dx::2] = gains[k]
    peak = args.signal * (FULL16 - BLACK16) / gains.max()

    def to_raw(I):
        v = gain_map * I * peak
        v = v + rng.normal(0, 1, v.shape).astype(np.float32) * np.sqrt(np.maximum(v, 0) * peak) * args.noise
        raw10 = np.clip(np.rint((v + BLACK16) / 64), 0, 1023)
        return (raw10 * 64).astype(np.uint16)

    out = Path(args.out) if args.out else ROOT / "data" / f"sim_{args.name}"
    out.mkdir(parents=True, exist_ok=True)
    np.save(out / "sample_raw.npy", to_raw(I_s))
    np.save(out / "background_raw.npy", to_raw(I_b))

    from PIL import Image
    crop = np.abs(t[sl, sl])
    Image.fromarray((crop * 255).astype(np.uint8)).save(out / "truth.png")
    Image.fromarray((np.clip(I_s / I_b / 2, 0, 1) * 255).astype(np.uint8)).save(out / "hologram_ideal.png")

    meta = {
        "program": "simulate.py", "mode": "still", "simulated": True,
        "led": {"wavelength_nm": args.wavelength},
        "geometry_mm": {"z1_source_to_sample": args.z1 if z1 > 0 else None,
                        "z2_sample_to_sensor": args.z2 + args.z2_error},
        "pixel_pitch_um": PIXEL_UM,
        "raw": {"bayer_order": "RGGB", "sensor_bit_depth": 10, "size_wh": [n_px, n_px],
                "storage": "uint16 .npy, 16비트 눈금 (10비트 값 × 64)"},
        "parts": {part: {"file": f"{part}_raw.npy", "black_level_16bit": float(BLACK16)}
                  for part in ("background", "sample")},
        "note": f"시뮬레이션. metadata의 z2에는 오차 {args.z2_error:+g} mm를 일부러 넣었다." if args.z2_error else "시뮬레이션",
        "warnings": [],
    }
    (out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    truth = {"z1_mm": args.z1, "z2_mm": args.z2, "M": M, "wavelength_nm": args.wavelength,
             "object_fov_um": fov_obj, "sim_grid_um": p, "bayer_gains_RGGB": list(args.bayer_gains),
             "background_signal_frac_strongest": args.signal, "noise": args.noise,
             "groups": groups, "disks": disks}
    (out / "truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"저장: {out}")


def main():
    p = argparse.ArgumentParser(description="DIHM 시뮬레이션 홀로그램", epilog=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", default="default", help="data/sim_<이름>/ 에 저장 (기본 default)")
    p.add_argument("--out", help="저장 폴더를 직접 지정")
    p.add_argument("--wavelength", type=float, default=430.0, help="파장 nm (기본 430, 논문)")
    p.add_argument("--z1", type=float, default=24.09, help="광원–시료 mm, 0이면 평면파 (기본 24.09, 논문)")
    p.add_argument("--z2", type=float, default=5.91, help="시료–센서 mm (기본 5.91, 논문)")
    p.add_argument("--z2-error", type=float, default=0.0, help="metadata에 적을 z₂ 오차 mm (자동 초점 시험용)")
    p.add_argument("--size", type=int, default=1024, help="센서 영역 픽셀 (정사각형, 기본 1024)")
    p.add_argument("--oversample", type=int, default=2, help="픽셀당 계산 격자 수 (기본 2)")
    p.add_argument("--bayer-gains", type=float, nargs=4, default=(0.05, 0.3, 0.3, 1.0),
                   metavar=("R", "G1", "G2", "B"), help="Bayer 위치별 감도 (기본 청색 LED 가정 0.05 0.3 0.3 1)")
    p.add_argument("--signal", type=float, default=0.4, help="가장 센 채널의 배경 밝기 / 최대 (기본 0.4)")
    p.add_argument("--noise", type=float, default=0.01, help="산탄 잡음 크기 (최대 밝기에서 상대값, 기본 0.01)")
    p.add_argument("--seed", type=int, default=0)
    simulate(p.parse_args())


if __name__ == "__main__":
    main()
