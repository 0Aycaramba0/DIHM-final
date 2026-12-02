#!/usr/bin/env python3
"""배포용 zip 만들기: software/dist/DIHM_GUI_<날짜>.zip  (프로젝트 폴더에서: python software/packaging/make_bundle.py)

    python packaging/make_bundle.py              시험용 시뮬레이션 데이터 포함
    python packaging/make_bundle.py --no-sample  코드만

받는 쪽은 zip을 풀고 run_windows.bat(윈도우) 또는 run_mac.command(맥)를 더블클릭한다.
처음 실행 때 그 폴더에 .venv를 만들고 패키지를 받는다 (Python 3.10 이상 + tkinter 필요).
"""

import argparse
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # software/
HERE = Path(__file__).resolve().parent
WORK = ROOT.parent                                     # 10_기말_발표/ (data/, document/)
TOP = "DIHM_GUI"

CODE = ["dihm_gui.py",
        "capture/fetch.py", "capture/capture.py",
        "reconstruction/reconstruct.py", "reconstruction/figures.py", "reconstruction/metrics.py",
        "reconstruction/compare_resolution.py", "reconstruction/simulate.py",
        "reconstruction/camera_images.py"]
SAMPLE = "data/sim_default"
# zip 안의 파일 이름은 모두 ASCII로 둔다 (압축 프로그램에 따라 한글 이름이 깨질 수 있어서)
# 문서는 10_기말_발표/document/ 에서 가져와 zip 안에서는 예전 자리·ASCII 이름으로 둔다
DOCS = {"사용설명서.md": "MANUAL_KO.md", "촬영_capture.md": "capture/README.md",
        "복원_reconstruction.md": "reconstruction/README.md"}


def add_bytes(z, arc, data, mode=0o644):
    zi = zipfile.ZipInfo(f"{TOP}/{arc}", date_time=time.localtime()[:6])
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = (0o100000 | mode) << 16     # 일반 파일 + 권한 (맥에서 실행 권한 유지)
    z.writestr(zi, data)


def add_dir(z, arc):
    zi = zipfile.ZipInfo(f"{TOP}/{arc}/", date_time=time.localtime()[:6])
    zi.external_attr = (0o040755 << 16) | 0x10
    z.writestr(zi, b"")


def main():
    p = argparse.ArgumentParser(description="배포용 zip 만들기")
    p.add_argument("--no-sample", action="store_true", help="시험용 시뮬레이션 데이터(data/sim_default) 빼기")
    p.add_argument("--out", help="zip 경로 (기본 dist/DIHM_GUI_<날짜>.zip)")
    args = p.parse_args()

    version = time.strftime("%Y-%m-%d")
    out = Path(args.out) if args.out else ROOT / "dist" / f"DIHM_GUI_{time.strftime('%Y%m%d')}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as z:
        for f in CODE:
            add_bytes(z, f, (ROOT / f).read_bytes())
        for src, arc in DOCS.items():
            add_bytes(z, arc, (WORK / "document" / src).read_bytes())
        add_bytes(z, "requirements.txt", (ROOT / "requirements.txt").read_bytes())   # software/와 같은 실행 파일·목록
        readme = (HERE / "README.txt").read_text(encoding="utf-8").replace("{VERSION}", version)
        # 윈도우 메모장이 확실히 UTF-8로 읽도록 BOM, 줄바꿈 CRLF
        add_bytes(z, "README.txt", b"\xef\xbb\xbf" + readme.replace("\n", "\r\n").encode("utf-8"))
        bat = (ROOT / "run_windows.bat").read_text(encoding="ascii")      # cmd는 ASCII가 안전
        add_bytes(z, "run_windows.bat", bat.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
        add_bytes(z, "run_mac.command", (ROOT / "run_mac.command").read_bytes(), 0o755)
        if not args.no_sample:
            for f in sorted((WORK / SAMPLE).iterdir()):
                if f.is_file():
                    add_bytes(z, f"{SAMPLE}/{f.name}", f.read_bytes())
        add_dir(z, "data")       # 프로그램이 이 폴더를 보고 "배포본"(data/가 안에 있음)으로 안다
        add_dir(z, "results")
    names = zipfile.ZipFile(out).namelist()
    print(f"{out}  ({out.stat().st_size / 1024**2:.1f} MB, 파일 {len(names)}개)")


if __name__ == "__main__":
    main()
