#!/usr/bin/env python3
"""카메라 원본 그림 만들기 (PC에서 실행): 이미 찍은 세션의 RAW를 보고서용 그림으로 results/<세션>/에 저장한다.
전체 복원(reconstruct.py)도 같은 그림을 함께 저장하므로, 이 명령은 예전에 복원한 결과에 덧붙일 때 쓴다.

  python reconstruction/camera_images.py data/20261202_102317_300mm
  python reconstruction/camera_images.py --all            data/의 모든 촬영 세션

만드는 파일: camera_background.png, camera_sample.png, camera_raw.png (reconstruct.save_camera_images)
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reconstruct as R  # noqa: E402


def main():
    p = argparse.ArgumentParser(description="카메라 원본 그림 만들기", epilog=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("sessions", nargs="*", help="세션 폴더 또는 이름")
    p.add_argument("--all", action="store_true", help="data/의 모든 촬영 세션")
    p.add_argument("--out-root", default=str(R.ROOT / "results"), help="결과 폴더 위치 (기본 results/)")
    a = p.parse_args()
    folders = [R.resolve_session(s) for s in a.sessions]
    if a.all:
        folders += sorted(d for d in (R.ROOT / "data").iterdir() if (d / "metadata.json").exists())
    if not folders:
        p.error("세션을 주거나 --all을 쓰세요.")
    for f in folders:
        if not (f / "metadata.json").exists():
            R.warn(f"세션이 아닙니다: {f}")
            continue
        made = R.save_camera_images(f, Path(a.out_root) / f.name)
        R.log(f"{f.name}: " + (", ".join(made) if made else "Bayer RAW가 아니라 건너뜀"))


if __name__ == "__main__":
    main()
