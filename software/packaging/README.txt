DIHM 가져오기·복원 GUI  (버전: {VERSION})
=========================================

렌즈 없는 디지털 인라인 홀로그래픽 현미경(DIHM)의 촬영 데이터를 Raspberry Pi에서
PC로 가져오고(Wi-Fi·랜선), 각스펙트럼법으로 복원해 진폭·위상 영상을 보는 프로그램.


1. 준비 (처음 한 번)
--------------------
Python 3.10 이상이 필요하다. GUI 모듈(tkinter)이 들어 있어야 한다.

  윈도우: https://www.python.org/downloads/windows/ 에서 설치.
          설치 옵션의 "tcl/tk and IDLE"는 켜 둔다(기본값).
  맥:     https://www.python.org/downloads/macos/ 에서 설치 (tkinter 포함).
          Homebrew 파이썬을 쓰면 tkinter를 따로 설치: brew install python-tk

처음 실행할 때 이 폴더 안에 .venv(가상환경)를 만들고 numpy, matplotlib, pillow를
받는다(인터넷 필요, 수 분). 두 번째부터는 바로 열린다.


2. 실행
-------
  윈도우: run_windows.bat 더블클릭
          "Windows의 PC 보호" 창이 뜨면 "추가 정보" → "실행"
  맥:     run_mac.command 더블클릭
          "확인되지 않은 개발자" 경고가 뜨면 파일을 오른쪽 클릭 → "열기" → "열기"
          (안 되면 시스템 설정 → 개인정보 보호 및 보안 → "그래도 열기")

검은 창(터미널)이 같이 열린다. GUI를 쓰는 동안 닫지 않는다. 오류가 나면 이 창과
GUI 아래쪽 기록 창에 내용이 나온다.

zip을 푼 폴더에서 실행한다 (zip 안에서 바로 열면 안 된다). 폴더 위치는 어디든 되지만,
데이터가 이 폴더 안 data/, results/에 쌓이므로 넉넉한 곳에 둔다.


3. 쓰는 순서
------------
  ① Pi 촬영 탭 (Pi와 PC를 같은 Wi-Fi에. 휴대폰 핫스팟이면 2.4 GHz)
     - "Pi 찾기" → "연결 확인". 처음이면 SSH 키를 등록할지 묻는다(새 창에서 Pi 비밀번호 한 번).
       Pi를 다시 설치해 접속 키가 바뀌었다고 나오면 예전 키를 지울지 묻는다.
     - "노출 확인" → 시료를 빼고 "① 배경 찍기" → 시료를 넣고 "② 시료 찍기".
       찍으면 자동으로 data/로 가져와 ② 복원 탭에서 미리보기까지 한다.
     - 이미 찍은 세션은 아래 "가져오기"로 받는다.
  ② 복원 탭
     - 세션: 목록에서 고르면 메타데이터와 홀로그램이 나온다.
     - 미리보기: 가운데 영역만 빠르게 계산. 아래 z₂ 슬라이더로 초점을 바꿔 본다.
     - 전체 복원·저장: results/<세션>/에 PNG(스케일바 포함), 초점 곡선, 계산 값(JSON),
       카메라 원본(camera_raw.png), 설명용 그림(처리 단계·전/후·초점 변화)과 리포커싱 동영상(refocus.gif) 저장.
     - 오른쪽 보기 "카메라 원본", "처리 단계", "전/후", "초점 변화"로 계산 과정을 보여 줄 수 있다.
       전체 센서를 "all" 채널로 하면 메모리를 수 GB 쓴다. 8 GB 이하 PC는 미리보기 크기나
       채널(auto)을 조절한다.

data/sim_default는 시험용 시뮬레이션 데이터다(정답 z₂ = 5.91 mm). 처음 설치한 뒤
이것으로 미리보기와 전체 복원이 되는지 확인할 수 있다.


4. 폴더 구성
------------
  run_windows.bat, run_mac.command   실행
  MANUAL_KO.md                       자세한 사용 설명서 (Pi 준비, 촬영, 가져오기, 복원, 문제 해결)
  dihm_gui.py                        GUI
  capture/fetch.py                   가져오기 (명령줄로도 쓸 수 있음: python capture/fetch.py -h)
  capture/capture.py                 Pi에서 돌리는 촬영 프로그램 (PC에서는 실행하지 않음. Pi로 복사해 쓴다)
  capture/README.md                  Pi 준비·촬영 방법
  reconstruction/reconstruct.py      복원 (명령줄: python reconstruction/reconstruct.py data/<세션>)
  reconstruction/simulate.py         시험용 홀로그램 생성
  reconstruction/README.md           복원 방법과 검증 결과
  data/, results/                    가져온 데이터, 복원 결과

명령줄로 쓸 때는 .venv의 파이썬을 쓴다.
  윈도우: .venv\Scripts\python.exe reconstruction\reconstruct.py data\sim_default
  맥:     .venv/bin/python reconstruction/reconstruct.py data/sim_default


5. 문제 해결
------------
  - 패키지를 다시 설치하려면 .venv 폴더를 지우고 다시 실행한다.
  - Wi-Fi·랜선 가져오기가 "SSH 실패"로 끝나면: 호스트 이름 대신 Pi의 IP를 넣어 본다
    (Pi에서 hostname -I). 윈도우에서 .local 주소가 안 찾아지는 경우가 있다.
    PC와 Pi가 같은 Wi-Fi인지 확인한다. 학교 Wi-Fi는 기기끼리 통신을 막는 경우가 있다.
  - 윈도우에서 ssh가 없다고 나오면: 설정 → 시스템 → 선택적 기능 → "OpenSSH 클라이언트" 추가.
