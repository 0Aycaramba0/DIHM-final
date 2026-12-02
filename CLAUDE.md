# 기말_발표 작업 안내 (Claude Code용)

이 폴더는 응용광학실험 기말 프로젝트(렌즈 없는 디지털 인라인 홀로그래픽 현미경 재현)의 작업 폴더다.

## 먼저 읽을 것

- 프로젝트의 배경, 논문 사양, 결정 사항, 미결정 사항, 다음 할 일은 아래 인수인계 문서에 있다. 작업을 시작하기 전에 반드시 읽는다.

@document/인수인계.md

- 할 일 목록은 아래 TODO에 있다. 작업을 마치면 해당 항목을 `[x]`로 바꾸고 결과를 한 줄 적는다.

@document/TODO.md

- 레포트나 발표 자료의 본문을 작성할 때는 상위 폴더의 작성 원칙을 따른다: `../project.md`

## 작업 원칙

- 답변과 문서는 한국어로 쓴다.
- 논문 수치(2장)와 우리가 계산한 추정(5장)을 구분한다. 측정하지 않은 값, 실험실 장비 사양, 부품 구매 여부를 지어내지 않는다. 모르면 사용자에게 묻는다.
- 결정 사항이 바뀌면 `document/인수인계.md`의 3장(결정 사항)과 4장(미결정 사항)을, 할 일 진행은 `document/TODO.md`를 갱신하고 각 파일 상단 날짜를 고친다.
- 하드웨어는 Raspberry Pi 3 Model B + Pi Camera v2다(2026-11-24 정정, 처음엔 Pi 2B로 잘못 알았음). Pi OS는 Raspberry Pi OS Lite로 한다(2026-11-25 오후 결정, 오전의 데스크톱판에서 바꿈). Lite에는 picamera2가 없어 `fetch.py setup-pi`로 설치한다. Pi에서 돌릴 코드는 CPU 1.2 GHz 4코어, RAM 1 GB, SD 카드 8 GB를 전제로 하고, Pi 쪽은 numpy·picamera2만 필요하게 둔다(PIL은 미리보기용, 없어도 촬영됨). 재구성 같은 무거운 계산은 PC에서 한다.
- PC–Pi 전송은 Pi 3B 내장 Wi-Fi(2.4 GHz)로 한다(랜선도 됨). SD 카드로 옮기는 기능은 2026-11-25에 뺐다.
- LED는 트랜지스터 없이 항상 켜 둔다(2026-11-25). `capture.py`는 기본으로 LED를 건드리지 않고, `--led-pin`을 줄 때만 GPIO로 켜고 끈다. Pi 접속: `ssh username@hostname.local`
- Python 환경은 상위 폴더(02_응용광학실험)의 `.venv`와 `requirements.txt`를 쓴다 (`software/`에서는 `../../.venv/bin/python`). 새 패키지가 필요하면 추가 전에 알린다.
  - GUI(`dihm_gui.py`)는 tkinter가 필요하다. 이 맥의 Homebrew 파이썬에는 `brew install python-tk@3.14`로 설치해 두었다(2026-11-24).
- 배포본(`software/dist/`)은 `python software/packaging/make_bundle.py`로 다시 만든다. 코드를 고치면 배포 전에 다시 빌드한다.
- `software/`는 폴더째 다른 컴퓨터(맥·윈도우)로 복사해 쓸 수 있게 둔다: 경로는 `Path(__file__)` 기준으로만 쓰고, 작업 폴더(data·results)는 `reconstruct.work_root` 규칙(안 → 한 단계 위 → 없으면 안에 만듦)이나 GUI "작업 폴더 바꾸기"로 정한다.
- 폴더 규칙(2026-11-25 정리): 프로그램은 `software/`, md 문서는 `document/`(이 `CLAUDE.md`만 예외로 맨 위), 촬영 데이터 `data/`와 복원 결과 `results/`는 맨 위. **`data/`의 측정 데이터는 지우거나 옮기지 않는다.** 프로그램은 `software/` 안에 `data/`가 없으면 한 단계 위의 `data/`·`results/`를 쓴다(배포본은 자기 폴더 안).

## 폴더 구성

```
10_기말_발표/
├── CLAUDE.md          Claude Code 안내 (맨 위에 있어야 읽힘)
├── .github/README.md  GitHub 첫 화면 소개 (2026-12-02, 공개 저장소 DIHM-final)
├── .gitignore         git에 넣지 않을 것 (임시 파일, software/dist/)
├── software/          프로그램 전부
│   ├── run_mac.command      GUI 실행, 맥 (더블클릭). 이 맥에서는 ../../.venv를 씀, 다른 맥이면 software/.venv 자동 설치
│   ├── run_windows.bat      GUI 실행, 윈도우 (더블클릭, software/.venv 자동 설치)
│   ├── requirements.txt     파이썬 패키지 목록 (실행 파일·배포본이 같이 씀)
│   ├── dihm_gui.py          촬영·복원 GUI
│   ├── capture/             capture.py(Pi 촬영), fetch.py(가져오기·연결 도우미·원격 촬영)
│   ├── reconstruction/      reconstruct.py, figures.py, metrics.py, compare_resolution.py, simulate.py
│   ├── packaging/           배포본 안내문 README.txt, 빌드 스크립트 make_bundle.py
│   └── dist/                빌드한 배포 zip (만든 결과물, 직접 고치지 않는다)
├── document/          md 문서
│   ├── 사용설명서.md        팀원용 설명서. 프로그램 옵션을 바꾸면 같이 고친다
│   ├── 인수인계.md, TODO.md
│   ├── 촬영_capture.md      촬영·전송 세부 (예전 capture/README.md)
│   ├── 복원_reconstruction.md  복원 방법·검증·해상도 비교 (예전 reconstruction/README.md)
│   ├── check.md             실험 첫날 점검표
│   └── hardware/            부품 목록, 핀홀 대안, 광섬유 축소 구성
├── data/              촬영 원본 세션 (지우지 않는다). sim_default는 시뮬레이션 시험 데이터
└── results/           복원 결과(세션별), resolution_compare/ (설정별 해상도 비교)
```

- `report/` : 레포트·발표 자료 (아직 없음, 필요할 때 맨 위에 만든다)
