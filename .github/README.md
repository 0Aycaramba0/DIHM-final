# DIHM 기말 프로젝트: 렌즈 없는 디지털 인라인 홀로그래픽 현미경

응용광학실험 기말 프로젝트. Amann et al., *Sci. Rep.* 9, 11260 (2019)의 LED 플랫폼을 Raspberry Pi 3B와 Pi Camera v2로 재현한다. Pi가 홀로그램을 찍고, PC가 Wi-Fi로 받아 각스펙트럼법으로 복원한다.

## 폴더

| 폴더 | 내용 |
| --- | --- |
| `software/` | 프로그램 전부. 촬영(`capture/`), 복원(`reconstruction/`), GUI(`dihm_gui.py`) |
| `document/` | 문서. 처음이면 `사용설명서.md`부터 읽는다 |
| `data/` | 촬영 원본 세션 (Bayer RAW `.npy` + `metadata.json`). **지우지 않는다** |
| `results/` | 세션별 복원 결과 (진폭·위상·카메라 원본·설명용 그림·GIF) |

## 바로 실행

1. 이 저장소를 받는다: `git clone` 또는 Code → Download ZIP
2. Python 3.10 이상을 설치한다
3. `software/run_mac.command`(맥) 또는 `software/run_windows.bat`(윈도우)를 더블클릭한다. 첫 실행 때 `software/.venv`에 필요한 패키지를 설치한다
4. GUI ② 복원 탭에서 세션을 고르면 바로 미리보기·복원이 된다

배포용 zip(`DIHM_GUI_<날짜>.zip`)은 오른쪽 **Releases**에 있다.

## 문서

- `document/사용설명서.md`: 설치, Pi 연결, 촬영, 복원, GUI 사용법
- `document/인수인계.md`: 배경, 논문 사양, 결정 사항
- `document/TODO.md`: 진행 상황
- `document/복원_reconstruction.md`, `document/촬영_capture.md`: 방법 세부
