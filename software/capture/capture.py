#!/usr/bin/env python3
"""DIHM 촬영 프로그램 (Raspberry Pi 3 Model B + Pi Camera v2, picamera2)

Pi에서 sudo 없이 실행한다. 배경(시료 없음)과 시료 홀로그램을 찍어
~/dihm_data/<날짜_시각_이름>/ 에 저장한다. 노출·게인·색 게인은 고정하고,
자동 노출·자동 화이트밸런스·노이즈 제거·샤프닝은 끈다.

LED
  기본은 "항상 켜짐"이다. LED를 Pi의 5 V(또는 다른 전원)에 저항으로 바로 연결해
  전원이 들어오면 계속 켜져 있는 구성을 가정하고, 프로그램은 LED를 건드리지 않는다.
  트랜지스터·MOSFET 구동 회로를 달면 --led-pin 17 처럼 GPIO를 주어 촬영 때만 켠다.

PC로 옮기기 (Wi-Fi·랜선)
  PC에서  python capture/fetch.py net --host <Pi 호스트명>.local --user <사용자>

하위 명령
  check      노출 맞추기. 한 장씩 찍어 Bayer 채널별 밝기·포화를 보여 준다 (저장 안 함)
  still      정지 촬영. 배경 → 시료, 각 N장을 평균해 RAW로 저장
  timelapse  배경을 찍은 뒤 시료를 일정 간격으로 전체 해상도 연속 촬영
  video      배경·시료를 1920×1080 중앙 크롭(픽셀 1.12 μm 유지) H.264로 녹화
  list       저장된 세션 목록과 남은 저장 공간

저장 형식
  background_raw.npy, sample_raw.npy
      Bayer RAW 평균 (uint16, 높이 2464 × 너비 3280). 센서 값(10비트)을 16비트
      눈금으로 옮긴 값이다 (10비트 값 × 64). 여러 장 평균으로 생긴 소수 부분이
      하위 비트에 남는다. metadata.json의 흑레벨(black_level_16bit)도 같은 눈금이다.
  *_preview.jpg   확인용 흑백 영상: RAW에서 가장 밝은 색 픽셀만 골라 대비를 늘린 것
                  (재구성에 쓰지 않는다)
  metadata.json   촬영 조건, 실제 노출, 채널별 통계, 경고
"""

import argparse
import datetime as dt
import getpass
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

FULL_SIZE = (3280, 2464)      # IMX219 전체 해상도
VIDEO_SIZE = (1920, 1080)     # IMX219 중앙 크롭 모드 (H.264 한계 안)
PREVIEW_SIZE = (1640, 1232)   # 확인용 JPEG 크기
LATEST_FILE = "LATEST"        # 가장 최근 세션 이름 (fetch.py net이 읽음)
SAT_LEVEL = int(0.97 * 65535)  # 16비트 눈금에서 이 값 이상이면 포화로 본다
LOW_DISK = 500 * 1024**2      # 저장 공간이 이보다 적으면 촬영 전에 경고 (SD 카드 8 GB)


# ---------------------------------------------------------------- 출력 도우미

def log(msg=""):
    print(msg, flush=True)


def warn(msg, warnings=None):
    print(f"[경고] {msg}", flush=True)
    if warnings is not None and msg not in warnings:
        warnings.append(msg)


def die(msg):
    sys.exit(f"[오류] {msg}")


def mb(nbytes):
    return f"{nbytes / 1024**2:.1f} MB"


def now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


def dir_size(path):
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())


# ---------------------------------------------------------------- 세션 폴더

def safe_name(name):
    return re.sub(r"[^\w\-]+", "_", name).strip("_")


def data_root(args):
    return Path(args.data_root).expanduser()


def open_session(args):
    root = data_root(args)
    if getattr(args, "session", None):
        path = root / args.session
        if not path.is_dir():
            die(f"세션 폴더가 없습니다: {path}")
        return path
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    name = safe_name(args.name) if args.name else ""
    path = root / (f"{stamp}_{name}" if name else stamp)
    path.mkdir(parents=True, exist_ok=False)
    return path


def load_meta(session):
    p = session / "metadata.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save_meta(session, meta):
    p = session / "metadata.json"
    tmp = p.with_name("metadata.json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    tmp.replace(p)


def base_meta(args, mode):
    return {
        "program": "capture.py",
        "mode": mode,
        "created": now_iso(),
        "host": socket.gethostname(),
        "led": {
            "wavelength_nm": args.wavelength,
            "current_mA_measured": args.led_current,
            "control": "gpio" if args.led_pin is not None else "always_on",
            "gpio_pin": args.led_pin,
            # 항상 켜짐이면 LED는 Pi 전원과 함께 켜졌으므로, 부팅 후 시간 ≈ LED가 켜져 있던 시간
            "pi_uptime_s": pi_uptime(),
        },
        "geometry_mm": {"z1_source_to_sample": args.z1,
                        "z2_sample_to_sensor": args.z2},
        "pixel_pitch_um": 1.12,
        "note": args.note,
        "requested": {"exposure_us": args.exposure,
                      "analogue_gain": args.gain,
                      "colour_gains": list(args.awb_gains)},
        "warnings": [],
    }


def check_inputs(args, warnings):
    if args.wavelength is None:
        warn("--wavelength(LED 파장 nm)를 넣지 않았습니다. 재구성 전에 metadata.json에 적어 주세요.",
             warnings)
    if args.z1 is None or args.z2 is None:
        warn("--z1, --z2(mm)를 넣지 않았습니다. 실측값을 metadata.json에 적어 주세요.", warnings)
    root = data_root(args)
    free = shutil.disk_usage(root if root.exists() else Path.home()).free
    if free < LOW_DISK:
        warn(f"Pi 저장 공간이 {mb(free)} 남았습니다. PC로 옮긴 세션을 지우세요 (python3 capture.py list).",
             warnings)


# ---------------------------------------------------------------- LED

def pi_uptime():
    """부팅 후 지난 시간 s (리눅스가 아니면 None)."""
    try:
        return round(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


class Led:
    """LED. 기본은 항상 켜짐(프로그램이 건드리지 않음). --led-pin을 주면 그 GPIO로
    구동 회로(트랜지스터/MOSFET)를 켜고 끈다. GPIO 핀에 LED를 바로 연결하면 안 된다."""

    def __init__(self, args):
        self.dev = None
        self.warmup = args.led_warmup
        if args.led_pin is None:
            return
        try:
            from gpiozero import DigitalOutputDevice
        except ImportError:
            die("gpiozero가 없습니다: sudo apt install python3-gpiozero  (LED가 항상 켜진 구성이면 --led-pin을 빼세요)")
        self.dev = DigitalOutputDevice(args.led_pin, initial_value=False)

    def on(self):
        if self.dev is None:
            up = pi_uptime()
            log("LED: 항상 켜짐 구성 (프로그램이 제어하지 않음)"
                + (f". Pi가 켜진 지 {up // 60}분" if up is not None else ""))
            if up is not None and up < 300:
                log("  LED가 켜진 지 얼마 안 됐습니다. 밝기가 안정되도록 몇 분 뒤에 찍는 편이 좋습니다.")
            return
        if not self.dev.value:
            self.dev.on()
            log(f"LED 켬 ({self.dev.pin}). 밝기 안정화를 위해 {self.warmup:g} s 기다립니다.")
            time.sleep(self.warmup)

    def close(self):
        if self.dev is not None:
            self.dev.off()
            self.dev.close()
            self.dev = None


# ---------------------------------------------------------------- 카메라

def open_camera():
    # libcamera의 INFO 기록(스트림 설정 줄)이 결과를 가리지 않게 경고 이상만 보인다
    os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:WARN")
    try:
        from picamera2 import Picamera2
    except ImportError:
        die("picamera2가 없습니다 (Raspberry Pi OS Lite에는 기본으로 없음):\n"
            "      sudo apt update && sudo apt install -y python3-picamera2 python3-pil --no-install-recommends\n"
            "      또는 PC GUI의 '연결 확인'에서 설치 창을 연다")
    if not Picamera2.global_camera_info():
        die("카메라가 인식되지 않습니다. 케이블 방향을 확인하고 rpicam-hello --list-cameras 를 실행해 보세요.")
    return Picamera2()


class Rig:
    """카메라와 LED를 함께 열고, 끝나거나 중단되면 함께 닫는다."""

    def __init__(self, args):
        self.led = Led(args)
        try:
            self.picam2 = open_camera()
        except BaseException:
            self.led.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for step in (self.picam2.stop_encoder, self.picam2.stop, self.picam2.close):
            try:
                step()
            except Exception:
                pass
        self.led.close()
        return False


def find_mode(picam2, size):
    for mode in picam2.sensor_modes:
        if tuple(mode["size"]) == tuple(size):
            return mode
    die(f"센서 모드 {size}가 없습니다. 가능한 모드: {[tuple(m['size']) for m in picam2.sensor_modes]}")


def fixed_controls(args, frame_us):
    c = {
        "AeEnable": False,
        "AwbEnable": False,
        "ExposureTime": int(args.exposure),
        "AnalogueGain": float(args.gain),
        "ColourGains": tuple(float(g) for g in args.awb_gains),
        "Sharpness": 0.0,
        "FrameDurationLimits": (int(frame_us), int(frame_us)),
    }
    try:
        from libcamera import controls as lc
        c["NoiseReductionMode"] = lc.draft.NoiseReductionModeEnum.Off
    except (ImportError, AttributeError):
        pass
    return c


def supported(picam2, wanted, warnings=None):
    """카메라가 지원하는 컨트롤만 남긴다 (지원 안 하는 컨트롤은 시작 오류를 낸다)."""
    avail = picam2.camera_controls
    out = {k: v for k, v in wanted.items() if k in avail}
    skipped = sorted(set(wanted) - set(out))
    if skipped:
        warn(f"이 카메라가 지원하지 않아 건너뛴 컨트롤: {', '.join(skipped)}", warnings)
    return out


def configure_still(picam2, args, main_size, warnings):
    """전체 해상도 RAW + 확인용 main 스트림. (raw 설정, 비트 깊이)를 돌려준다."""
    mode = find_mode(picam2, FULL_SIZE)
    raw_fmt = mode.get("unpacked") or str(mode["format"]).replace("_CSI2P", "")
    cfg = picam2.create_still_configuration(
        main={"size": main_size, "format": "RGB888"},
        raw={"size": FULL_SIZE, "format": raw_fmt},
        buffer_count=2,
        queue=False,   # Enter 이전에 찍힌 프레임이 섞이지 않도록
        controls=supported(picam2, fixed_controls(args, args.exposure + 1000), warnings),
    )
    picam2.configure(cfg)
    raw_cfg = picam2.camera_configuration()["raw"]
    if "CSI2P" in str(raw_cfg["format"]):
        die(f"RAW가 압축(packed) 형식으로 설정됐습니다: {raw_cfg['format']}")
    return raw_cfg, int(mode["bit_depth"])


def raw_meta(raw_cfg, bits):
    return {"format": str(raw_cfg["format"]),
            "bayer_order": bayer_order(raw_cfg["format"]),
            "size_wh": list(raw_cfg["size"]),
            "sensor_bit_depth": bits,
            "storage": "uint16 .npy, 배열 모양 (높이, 너비), 16비트 눈금 (10비트 값 × 64)"}


def bayer_order(fmt):
    m = re.match(r"S([RGB]{4})\d+", str(fmt))
    return m.group(1) if m else "????"


def actual_from(md):
    keys = ("ExposureTime", "AnalogueGain", "DigitalGain", "ColourGains",
            "FrameDuration", "SensorBlackLevels", "SensorTimestamp")
    return {k: md[k] for k in keys if k in md}


def settle(picam2, args, warnings=None, max_frames=20):
    """고정한 노출·게인이 실제로 적용될 때까지 프레임을 버린다."""
    md = {}
    for _ in range(max_frames):
        md = picam2.capture_metadata()
        exp, gain = md.get("ExposureTime", 0), md.get("AnalogueGain", 0)
        if abs(exp - args.exposure) <= max(0.05 * args.exposure, 100) and abs(gain - args.gain) < 0.05:
            return md
    warn(f"노출이 요청값과 다릅니다: 요청 {args.exposure} μs / 게인 {args.gain}, "
         f"실제 {md.get('ExposureTime')} μs / 게인 {md.get('AnalogueGain')}", warnings)
    return md


def discard(picam2, n):
    for _ in range(n):
        picam2.capture_metadata()


def raw_frame(req, raw_cfg):
    """요청에서 RAW 한 장을 (높이, 너비) uint16 배열로 꺼낸다 (센서 값 그대로)."""
    arr = req.make_array("raw")
    w, h = raw_cfg["size"]
    if arr.dtype != np.uint16:
        arr = arr.view(np.uint16)
    return arr[:h, :w]


def left_aligned(raw, bits):
    """16비트 상자 안에서 센서 값이 위쪽 비트에 붙어 있는지 (하위 비트가 모두 0이고 최댓값이 큼)."""
    low = (1 << (16 - bits)) - 1
    return int(raw.max()) >= (1 << bits) and not np.any(raw[::7, ::7] & low)


def to16(raw, bits):
    """센서 값을 16비트 눈금으로 옮긴다. 이미 왼쪽 정렬된 데이터면 그대로 둔다."""
    if left_aligned(raw, bits):
        return raw.copy()
    return (raw << (16 - bits)).astype(np.uint16)


def capture_raw_mean(picam2, raw_cfg, bits, n, dng_path=None, keep_dir=None):
    """RAW n장을 찍어 평균(16비트 눈금)을 낸다."""
    w, h = raw_cfg["size"]
    acc = np.zeros((h, w), np.uint32)
    preview, md0, aligned = None, {}, None
    t0 = time.monotonic()
    for i in range(n):
        req = picam2.capture_request()
        try:
            raw = raw_frame(req, raw_cfg)
            acc += raw
            if aligned is None:
                aligned = left_aligned(raw, bits)
            if i == 0:
                md0 = req.get_metadata()
                # 미리보기는 RAW에서 만든다 (raw_preview). ISP 영상(make_image)은 PIL이 필요하고
                # 시간도 들어서 만들지 않는다 (Lite에 PIL이 없어도 촬영되게).
                if dng_path is not None:
                    req.save_dng(str(dng_path))
            if keep_dir is not None:
                keep_dir.mkdir(parents=True, exist_ok=True)
                np.save(keep_dir / f"frame_{i:03d}.npy", to16(raw, bits))
        finally:
            req.release()
        if n > 1:
            log(f"  {i + 1}/{n}장")
    scale = 1.0 if aligned else float(1 << (16 - bits))
    mean16 = acc.astype(np.float32)
    mean16 *= np.float32(scale / n)
    mean16 += np.float32(0.5)
    np.clip(mean16, 0, 65535, out=mean16)
    info = {"n_frames": n,
            "capture_seconds": round(time.monotonic() - t0, 2),
            "scale_to_16bit": scale}
    return mean16.astype(np.uint16), preview, md0, info


def black_level(md):
    levels = md.get("SensorBlackLevels")
    if levels:
        return float(np.mean(levels)), "SensorBlackLevels"
    return 4096.0, "가정값 (IMX219 10비트 64 × 64)"


def bayer_stats(img16, order, black):
    """2×2 Bayer 위치별 평균·최대·포화 비율."""
    out = {}
    count = {}
    for k, (dy, dx) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1))):
        c = order[k] if order != "????" else f"P{k}"
        count[c] = count.get(c, 0) + 1
        key = c if order.count(c) <= 1 else f"{c}{count[c]}"
        sub = img16[dy::2, dx::2]
        mean = float(sub.mean())
        out[key] = {
            "mean": round(mean, 1),
            "signal_frac": round(max(mean - black, 0.0) / (65535 - black), 4),
            "max": int(sub.max()),
            "saturated_frac": round(np.count_nonzero(sub >= SAT_LEVEL) / sub.size, 6),
        }
    return out


def print_stats(label, stats):
    log(f"  [{label}] 채널   신호(흑레벨 뺀 값 / 최대)   최대값   포화 픽셀")
    for key, s in stats.items():
        log(f"           {key:<4}  {s['signal_frac'] * 100:6.1f} %"
            f"               {s['max']:6d}   {s['saturated_frac'] * 100:.3f} %")


def judge(label, stats, warnings=None, exposure=None):
    """포화·어두움 경고. 노출을 맞출 때 참고할 값도 돌려준다."""
    brightest = max(s["signal_frac"] for s in stats.values())
    sat = max(s["saturated_frac"] for s in stats.values())
    if sat > 0.001:
        warn(f"{label}: 포화 픽셀 {sat * 100:.2f} % → 노출을 줄이세요.", warnings)
    elif brightest < 0.05:
        warn(f"{label}: 너무 어둡습니다 (가장 밝은 채널 신호 {brightest * 100:.1f} %) → 노출을 늘리세요.",
             warnings)
    if exposure and brightest > 0 and sat <= 0.001:
        # 간섭무늬 밝은 곳이 평균의 2배 가까이 되므로 평균을 40 % 근처에 둔다.
        return int(exposure * 0.4 / brightest)
    return None


def raw_preview(img16, order, black):
    """확인용 흑백 영상 (PIL). 가장 밝은 Bayer 위치(청색 LED면 B)만 골라 0.5–99.5 % 범위로 늘린다.
    ISP 영상은 색 게인 때문에 한 색이 포화돼 보일 수 있어 RAW에서 바로 만든다."""
    from PIL import Image
    sites = ((0, 0), (0, 1), (1, 0), (1, 1))
    k = int(np.argmax([float(img16[dy::2, dx::2].mean()) for dy, dx in sites]))
    dy, dx = sites[k]
    a = img16[dy::2, dx::2].astype(np.float32) - np.float32(black)
    lo, hi = np.percentile(a[::4, ::4], [0.5, 99.5])
    a = np.clip((a - lo) / max(float(hi - lo), 1.0), 0, 1)
    return Image.fromarray((a * 255 + 0.5).astype(np.uint8), "L"), (order[k] if order != "????" else f"P{k}")


def save_part(session, part, mean16, preview, md, info, raw_cfg, meta, warnings):
    np.save(session / f"{part}_raw.npy", mean16)
    entry = {"file": f"{part}_raw.npy", "captured": now_iso(), **info}
    black, source = black_level(md)
    try:
        img, ch = raw_preview(mean16, bayer_order(raw_cfg["format"]), black)
        img.save(session / f"{part}_preview.jpg", quality=90)
        entry["preview"] = f"{part}_preview.jpg"
        entry["preview_note"] = f"RAW {ch} 픽셀 흑백, 대비 늘림"
    except Exception as e:  # noqa: BLE001  미리보기 실패가 촬영을 막지 않게
        warn(f"미리보기 저장 실패: {e}", warnings)
    stats = bayer_stats(mean16, bayer_order(raw_cfg["format"]), black)
    print_stats(part, stats)
    judge(part, stats, warnings)
    entry.update({"black_level_16bit": black, "black_level_source": source,
                  "actual": actual_from(md), "stats": stats})
    meta.setdefault("parts", {})[part] = entry


def prompt(args, msg):
    if args.no_prompt:
        return
    try:
        input(f"\n>> {msg} 준비되면 Enter (취소: Ctrl+C) ")
    except EOFError:
        die("키보드 입력을 받을 수 없습니다. 자동 실행이면 --no-prompt를 쓰세요.")


PROMPTS = {
    "background": "시료를 빼세요 (빈 슬라이드·커버글라스만 두면 더 좋습니다).",
    "sample": "시료를 넣으세요.",
}


# ---------------------------------------------------------------- 마무리

def local_ips():
    """Pi의 IP 주소들 (Wi-Fi·랜선). 못 구하면 빈 목록."""
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [a for a in out.split() if "." in a]  # IPv4만


def finish(session, args, warnings):
    (session.parent / LATEST_FILE).write_text(session.name + "\n", encoding="utf-8")
    log(f"\n저장 완료: {session}  ({mb(dir_size(session))})")
    if warnings:
        log(f"경고 {len(warnings)}개 (metadata.json의 warnings 참고)")
    log(f"Pi 남은 저장 공간: {mb(shutil.disk_usage(session).free)}")
    log("PC로 옮기기 (Wi-Fi·랜선):")
    host = socket.gethostname().removesuffix(".local")
    log(f"  (PC에서) python capture/fetch.py net --host {host}.local --user {getpass.getuser()} --session {session.name}")
    ips = local_ips()
    if ips:
        log(f"  .local 주소가 안 되면 --host에 IP를 넣으세요: {', '.join(ips)}")


# ---------------------------------------------------------------- 하위 명령

def cmd_check(args):
    with Rig(args) as rig:
        picam2 = rig.picam2
        raw_cfg, bits = configure_still(picam2, args, PREVIEW_SIZE, None)
        picam2.start()
        rig.led.on()
        settle(picam2, args)
        while True:
            discard(picam2, 1)
            mean16, preview, md, _ = capture_raw_mean(picam2, raw_cfg, bits, 1)
            black, _ = black_level(md)
            stats = bayer_stats(mean16, bayer_order(raw_cfg["format"]), black)
            log(f"\n실제 노출 {md.get('ExposureTime')} μs, 게인 {md.get('AnalogueGain', 0):.2f}")
            print_stats("확인", stats)
            hint = judge("확인", stats, None, md.get("ExposureTime"))
            if hint:
                log(f"  참고: 가장 밝은 채널을 40 %에 두려면 노출 약 {hint} μs")
            if args.save_preview:
                out = Path(args.save_preview).expanduser()
                raw_preview(mean16, bayer_order(raw_cfg["format"]), black)[0].save(out, quality=90)
                log(f"  미리보기 저장: {out} (RAW 흑백)")
            if args.no_prompt:
                break
            ans = input("Enter=다시 찍기, 숫자=새 노출(μs), q=끝: ").strip().lower()
            if ans == "q":
                break
            if ans:
                try:
                    args.exposure = int(float(ans))
                except ValueError:
                    continue
                fd = args.exposure + 1000
                picam2.set_controls(supported(picam2, {"ExposureTime": args.exposure,
                                                       "FrameDurationLimits": (fd, fd)}))
                settle(picam2, args)
    log(f"\n촬영할 때:  python3 capture.py still --exposure {args.exposure} ...")


def cmd_still(args):
    session = open_session(args)
    meta = load_meta(session)
    if meta is None:
        meta = base_meta(args, "still")
    elif meta.get("requested", {}).get("exposure_us") != args.exposure:
        warn(f"기존 세션과 노출이 다릅니다 (기존 {meta['requested'].get('exposure_us')} μs, 지금 {args.exposure} μs). "
             "배경과 시료는 같은 노출로 찍어야 합니다.", meta.setdefault("warnings", []))
    warnings = meta.setdefault("warnings", [])
    check_inputs(args, warnings)
    parts = [args.only] if args.only else ["background", "sample"]
    log(f"세션: {session}")
    with Rig(args) as rig:
        picam2 = rig.picam2
        raw_cfg, bits = configure_still(picam2, args, PREVIEW_SIZE, warnings)
        meta["raw"] = raw_meta(raw_cfg, bits)
        picam2.start()
        rig.led.on()
        settle(picam2, args, warnings)
        for part in parts:
            prompt(args, PROMPTS[part])
            discard(picam2, args.discard)
            log(f"{part} 촬영 ({args.frames}장)")
            mean16, preview, md, info = capture_raw_mean(
                picam2, raw_cfg, bits, args.frames,
                dng_path=session / f"{part}_first.dng" if args.dng else None,
                keep_dir=session / "frames" / part if args.keep_frames else None)
            save_part(session, part, mean16, preview, md, info, raw_cfg, meta, warnings)
            save_meta(session, meta)
    finish(session, args, warnings)


def cmd_timelapse(args):
    session = open_session(args)
    meta = base_meta(args, "timelapse")
    warnings = meta["warnings"]
    check_inputs(args, warnings)
    count = args.count or max(1, math.ceil(args.duration / args.interval))
    per_frame = 2 * FULL_SIZE[0] * FULL_SIZE[1] if args.fmt == "npy" else 3 * 1024**2
    log(f"세션: {session}\n연속 촬영 {count}장, 간격 {args.interval:g} s, 형식 {args.fmt} "
        f"(예상 용량 약 {mb(count * per_frame)}{', JPEG는 대략값' if args.fmt == 'jpeg' else ''})")
    with Rig(args) as rig:
        picam2 = rig.picam2
        main_size = FULL_SIZE if args.fmt == "jpeg" else PREVIEW_SIZE
        raw_cfg, bits = configure_still(picam2, args, main_size, warnings)
        picam2.options["quality"] = args.quality
        meta["raw"] = raw_meta(raw_cfg, bits)
        picam2.start()
        rig.led.on()
        settle(picam2, args, warnings)
        if not args.no_background:
            prompt(args, PROMPTS["background"])
            discard(picam2, args.discard)
            log(f"background 촬영 ({args.frames}장)")
            mean16, preview, md, info = capture_raw_mean(picam2, raw_cfg, bits, args.frames)
            save_part(session, "background", mean16, preview, md, info, raw_cfg, meta, warnings)
            save_meta(session, meta)
        prompt(args, PROMPTS["sample"] + " 연속 촬영을 시작합니다.")
        discard(picam2, args.discard)
        frames_dir = session / "frames"
        frames_dir.mkdir()
        rows, late = [], 0
        t0 = time.monotonic()
        for i in range(count):
            target = t0 + i * args.interval
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif -delay > 0.5 * args.interval:
                late += 1
            req = picam2.capture_request()
            try:
                md = req.get_metadata()
                t = time.monotonic() - t0
                name = f"frame_{i:04d}.{args.fmt}"
                if args.fmt == "npy":
                    np.save(frames_dir / name, to16(raw_frame(req, raw_cfg), bits))
                else:
                    req.save("main", str(frames_dir / name))
            finally:
                req.release()
            rows.append(f"{i},{name},{t:.3f},{md.get('SensorTimestamp', '')},{md.get('ExposureTime', '')}")
            log(f"  {i + 1}/{count}  t = {t:.1f} s")
        (session / "frames.csv").write_text(
            "index,file,t_s,sensor_timestamp_ns,exposure_us\n" + "\n".join(rows) + "\n", encoding="utf-8")
        if late:
            warn(f"{late}장이 목표 시각보다 늦었습니다. Pi 저장 속도보다 간격이 짧습니다 (--interval을 늘리거나 --fmt jpeg).",
                 warnings)
        meta["timelapse"] = {
            "n_frames": count, "interval_s": args.interval, "format": args.fmt,
            "jpeg_quality": args.quality if args.fmt == "jpeg" else None,
            "frame_note": ("npy: Bayer RAW, 16비트 눈금 (background_raw.npy와 같음)" if args.fmt == "npy"
                           else "jpeg: ISP 처리 영상 (RGB, 압축). 재구성 정밀도는 RAW보다 낮음"),
            "elapsed_s": round(time.monotonic() - t0, 2), "late_frames": late,
        }
        save_meta(session, meta)
    finish(session, args, warnings)


def cmd_video(args):
    frame_us = int(round(1e6 / args.fps))
    if args.exposure > frame_us - 500:
        die(f"노출 {args.exposure} μs가 프레임 간격 {frame_us} μs보다 깁니다. --fps를 낮추거나 노출을 줄이세요.")
    try:
        from picamera2.encoders import H264Encoder
        from picamera2.outputs import FileOutput
    except ImportError:
        die("picamera2가 없습니다 (Raspberry Pi OS Lite에는 기본으로 없음):\n"
            "      sudo apt update && sudo apt install -y python3-picamera2 python3-pil --no-install-recommends\n"
            "      또는 PC GUI의 '연결 확인'에서 설치 창을 연다")
    session = open_session(args)
    meta = base_meta(args, "video")
    warnings = meta["warnings"]
    check_inputs(args, warnings)
    log(f"세션: {session}")
    with Rig(args) as rig:
        picam2 = rig.picam2
        find_mode(picam2, VIDEO_SIZE)
        cfg = picam2.create_video_configuration(
            main={"size": VIDEO_SIZE, "format": "YUV420"},
            raw={"size": VIDEO_SIZE},   # 1920×1080 중앙 크롭 센서 모드를 고른다
            controls=supported(picam2, fixed_controls(args, frame_us), warnings),
        )
        picam2.configure(cfg)
        picam2.start()
        rig.led.on()
        md = settle(picam2, args, warnings)
        meta["video"] = {"size_wh": list(VIDEO_SIZE), "fps": args.fps, "bitrate": args.bitrate,
                         "sensor_crop": "중앙 크롭, 픽셀 1.12 μm 유지",
                         "actual": actual_from(md),
                         "convert_hint": f"ffmpeg -framerate {args.fps:g} -i sample.h264 -c copy sample.mp4"}
        plan = [("background", args.bg_seconds), ("sample", args.duration)]
        for part, secs in plan:
            if secs <= 0:
                continue
            prompt(args, PROMPTS[part] + f" {secs:g} s 녹화합니다.")
            discard(picam2, args.discard)
            path = session / f"{part}.h264"
            picam2.start_encoder(H264Encoder(bitrate=args.bitrate),
                                 FileOutput(str(path), pts=str(session / f"{part}_pts.txt")))
            log(f"{part} 녹화 중 ...")
            time.sleep(secs)
            picam2.stop_encoder()
            meta.setdefault("parts", {})[part] = {
                "file": path.name, "pts": f"{part}_pts.txt", "seconds": secs,
                "size_bytes": path.stat().st_size, "captured": now_iso()}
            save_meta(session, meta)
    finish(session, args, warnings)


def list_sessions(root):
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir())


def cmd_list(args):
    root = data_root(args)
    sessions = list_sessions(root)
    if not sessions:
        log(f"저장된 세션이 없습니다: {root}")
    for s in sessions:
        meta = load_meta(s) or {}
        log(f"{s.name:<40} {meta.get('mode', '?'):<10} {mb(dir_size(s)):>10}")
    where = root if root.exists() else Path.home()
    log(f"\n남은 저장 공간: {mb(shutil.disk_usage(where).free)}")
    if sessions:
        log(f"PC로 옮긴 세션은 지워서 공간을 비우세요: rm -r {root}/<세션 이름>")


# ---------------------------------------------------------------- 명령줄

def build_parser():
    p = argparse.ArgumentParser(
        description="DIHM 촬영 (Raspberry Pi + Pi Camera v2, picamera2)",
        epilog="PC로 옮기기: PC에서 python capture/fetch.py net --host <호스트>.local --user <사용자>",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-root", default="~/dihm_data", help="세션 저장 위치 (기본 ~/dihm_data)")
    sub = p.add_subparsers(dest="cmd", required=True)

    cam = argparse.ArgumentParser(add_help=False)
    g = cam.add_argument_group("카메라·LED")
    g.add_argument("-e", "--exposure", type=int, default=20000, help="노출 시간 μs (기본 20000)")
    g.add_argument("--gain", type=float, default=1.0, help="아날로그 게인 (기본 1.0)")
    g.add_argument("--awb-gains", type=float, nargs=2, default=(1.0, 1.0), metavar=("R", "B"),
                   help="고정 색 게인. RAW에는 영향 없고 연속 촬영 JPEG·동영상에만 적용 (기본 1 1. 논문 스크립트는 1 3이었으나 청색 LED에서 파랑이 포화됨)")
    g.add_argument("--led-pin", type=int, metavar="BCM",
                   help="LED 구동 회로를 켜고 끌 GPIO (BCM 번호, 예: 17). 생략하면 LED는 항상 켜짐으로 보고 건드리지 않는다")
    g.add_argument("--no-led", action="store_true", help=argparse.SUPPRESS)  # 예전 옵션: 지금은 기본 동작과 같음
    g.add_argument("--led-warmup", type=float, default=2.0, help="--led-pin으로 LED를 켠 뒤 기다릴 시간 s (기본 2)")
    g.add_argument("--discard", type=int, default=2, help="Enter 뒤 버릴 프레임 수 (기본 2)")
    g.add_argument("--no-prompt", action="store_true", help="Enter를 기다리지 않음 (원격 자동 실행용)")

    rec = argparse.ArgumentParser(add_help=False)
    g = rec.add_argument_group("기록")
    g.add_argument("--name", help="세션 이름 (예: usaf, beads). 폴더 이름 끝에 붙는다")
    g.add_argument("--wavelength", type=float, help="LED 중심 파장 nm")
    g.add_argument("--led-current", type=float, help="LED 전류 실측값 mA")
    g.add_argument("--z1", type=float, help="광원(핀홀)–시료 거리 mm (실측)")
    g.add_argument("--z2", type=float, help="시료–센서 거리 mm (실측)")
    g.add_argument("--note", default="", help="메모")

    s = sub.add_parser("check", parents=[cam], help="노출 맞추기 (저장 안 함)")
    s.add_argument("--save-preview", metavar="PATH", help="매번 미리보기 JPEG를 이 경로에 덮어쓴다")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("still", parents=[cam, rec], help="정지 촬영: 배경 → 시료")
    s.add_argument("-n", "--frames", type=int, default=1, help="배경·시료 각각 평균할 장 수 (기본 1)")
    s.add_argument("--only", choices=["background", "sample"], help="둘 중 하나만 찍기")
    s.add_argument("--session", help="기존 세션 폴더 이름에 이어서 저장 (--only와 함께)")
    s.add_argument("--keep-frames", action="store_true", help="평균 전 낱장 RAW도 frames/에 저장 (장당 약 16 MB)")
    s.add_argument("--dng", action="store_true", help="첫 장을 DNG로도 저장 (장당 약 16 MB)")
    s.set_defaults(func=cmd_still)

    s = sub.add_parser("timelapse", parents=[cam, rec], help="전체 해상도 연속 촬영")
    s.add_argument("--interval", type=float, default=2.0, help="촬영 간격 s (기본 2)")
    s.add_argument("--duration", type=float, default=60.0, help="촬영 시간 s (기본 60)")
    s.add_argument("--count", type=int, help="장 수 (주면 --duration 무시)")
    s.add_argument("--fmt", choices=["jpeg", "npy"], default="jpeg",
                   help="jpeg: 빠르고 작음 / npy: Bayer RAW, 장당 약 16 MB (기본 jpeg)")
    s.add_argument("--quality", type=int, default=95, help="JPEG 품질 (기본 95)")
    s.add_argument("-n", "--frames", type=int, default=1, help="배경을 평균할 장 수 (기본 1)")
    s.add_argument("--no-background", action="store_true", help="배경 촬영 생략")
    s.set_defaults(func=cmd_timelapse)

    s = sub.add_parser("video", parents=[cam, rec], help="1920×1080 크롭 H.264 녹화")
    s.add_argument("--duration", type=float, default=30.0, help="시료 녹화 시간 s (기본 30)")
    s.add_argument("--bg-seconds", type=float, default=2.0, help="배경 녹화 시간 s, 0이면 생략 (기본 2)")
    s.add_argument("--fps", type=float, default=10.0, help="초당 프레임 (기본 10)")
    s.add_argument("--bitrate", type=int, default=25_000_000, help="H.264 비트레이트 bps (기본 25000000)")
    s.set_defaults(func=cmd_video)

    s = sub.add_parser("list", help="저장된 세션 목록")
    s.set_defaults(func=cmd_list)

    return p


def main():
    args = build_parser().parse_args()
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        warn("root(sudo)로 실행 중입니다. 데이터가 /root/dihm_data에 저장됩니다. sudo 없이 실행하세요.")
    try:
        args.func(args)
    except KeyboardInterrupt:
        log("\n중단했습니다. 그때까지 찍은 파일은 세션 폴더에 남아 있습니다.")
        sys.exit(130)


if __name__ == "__main__":
    main()
