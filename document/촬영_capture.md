# capture: 촬영(Pi)과 전송(PC)

> 폴더: 프로그램은 `software/`, 문서는 `document/`, 촬영 데이터 `data/`·복원 결과 `results/`는 프로젝트 폴더(`10_기말_발표/`) 바로 아래에 있다. 이 문서의 명령과 프로그램 경로(`capture/…`, `reconstruction/…`)는 **`software/` 폴더 기준**이다. `data/<세션>`은 어디서 실행해도 프로젝트의 `data/`를 찾는다. (2026-11-25 정리)

작성일: 2026-11-24 · 상태: 코드 작성 완료, **Pi 실기 시험 전**

| 파일 | 어디서 | 하는 일 |
| --- | --- | --- |
| `capture.py` | Pi 3B | 노출 고정 → 배경·시료 촬영 → `~/dihm_data/<날짜_시각_이름>/` 저장. LED는 기본으로 항상 켜짐(건드리지 않음) |
| `fetch.py` | PC | Wi-Fi·랜선(SSH)으로 세션을 `10_기말_발표/data/`로 가져오기, SSH 키 등록(`setup-key`) |
| `dihm_gui.py` | PC | `fetch.py`와 재구성을 한 창에서 쓰는 GUI |

## 1. Pi 준비 (한 번만)

Raspberry Pi OS Lite(2026-11-25부터 쓰는 OS)에는 picamera2가 없다. 아래를 실행하거나, PC GUI의 '연결 확인' 또는 `python capture/fetch.py setup-pi --host … --user …`로 설치한다.

```bash
sudo apt update
```

```bash
sudo apt install -y python3-picamera2 python3-pil --no-install-recommends
```

`capture.py`를 Pi로 옮기는 방법은 두 가지다.

- 네트워크: PC에서 `scp capture/capture.py <사용자>@<호스트>.local:~/`
- SD 카드: PC에서 SD 카드의 부트 파티션(맥에서는 `bootfs`)에 `capture.py`를 복사한 뒤, Pi에서 `cp /boot/firmware/capture.py ~/`

### Wi-Fi 연결 (Pi 3B)

Pi 3B에는 Wi-Fi가 들어 있다. **2.4 GHz만 된다**(5 GHz 전용 망에는 못 붙는다). PC와 Pi가 **같은 Wi-Fi**에 있어야 SSH로 주고받을 수 있다.

어느 망을 쓸지:

| 망 | 장점 | 주의 |
| --- | --- | --- |
| 휴대폰 핫스팟 | 어디서나 같은 환경, 발표장에서도 그대로 | 아이폰은 "호환성 최대화"를 켜야 2.4 GHz로 열린다 |
| 실험실·개인 공유기 | 안정적 | |
| 학교 Wi-Fi | 따로 준비할 것 없음 | 기기끼리 통신을 막거나 로그인 페이지·기업용 인증(WPA2-Enterprise)이 있으면 안 된다 |
| Pi가 직접 핫스팟 | 외부 망이 필요 없음 | 그동안 Pi는 인터넷이 안 되므로 `apt` 설치를 먼저 끝낸다 |

Pi에 Wi-Fi 등록 (셋 중 하나):

- SD 카드를 다시 기록할 때 Raspberry Pi Imager의 사용자 설정에서 Wi-Fi 이름·비밀번호·국가(KR)를 넣는다.
- 랜선이나 모니터·키보드로 Pi에 들어가 `sudo nmtui` → "Activate a connection"에서 고른다.
- 명령으로: `sudo nmcli device wifi connect "<Wi-Fi 이름>" --ask` (비밀번호를 물으면 입력)

Wi-Fi 절전 때문에 접속이 끊기거나 느려지면 절전을 끈다 (연결 이름은 `nmcli connection show`로 확인):

```bash
sudo nmcli connection modify "<연결 이름>" 802-11-wireless.powersave 2
```

Pi가 직접 핫스팟을 열 때 (PC가 이 Wi-Fi에 접속하고, Pi 주소는 보통 `10.42.0.1`):

```bash
sudo nmcli device wifi hotspot ifname wlan0 ssid DIHM password "<8자 이상 비밀번호>"
```

`.local` 주소가 안 잡히면 IP로 접속한다. Pi의 IP는 Pi에서 `hostname -I`로 보거나, `capture.py`가 촬영을 마칠 때 출력한다.

## 2. 촬영

반드시 sudo 없이 실행한다. sudo로 실행하면 데이터가 `/root/dihm_data`에 저장된다.

노출 맞추기 (저장하지 않음, 숫자를 치면 노출이 바뀐다):

```bash
python3 capture.py check
```

정지 촬영 (배경 → 시료, 각 4장 평균):

```bash
python3 capture.py still -e 20000 -n 4 --name usaf --wavelength 430 --z1 24.09 --z2 5.91 --led-current 125
```

- `--z1`, `--z2`, `--led-current`에는 **실측값**을 넣는다. 위 숫자는 논문 값을 예로 든 것이다.
- LED는 항상 켜져 있다고 보고 프로그램이 건드리지 않는다. 나중에 트랜지스터 구동 회로를 달면 `--led-pin 17`을 붙여 촬영 때만 켠다.
- LED를 끈 암흑 영상은 찍지 않으므로, 실내광이 센서에 들어오지 않게 가린다. LED가 켜진 지 5분이 안 됐으면 밝기 안정을 위해 기다리라고 알려 준다.
- 연속 촬영: `python3 capture.py timelapse --interval 2 --duration 60 ...`
- 동영상: `python3 capture.py video --duration 30 --fps 10 ...` (1920×1080 중앙 크롭, H.264)
- 세션 목록: `python3 capture.py list`

## 3. PC로 옮기기

창으로 하려면 `python dihm_gui.py`의 "1. 가져오기"를 쓴다 (아래와 같은 일을 하고, 이어서 복원까지 한다). GUI는 비밀번호를 물을 수 없으므로 네트워크로 받으려면 처음 한 번 "SSH 키 등록…"을 누른다.

### Wi-Fi·랜선

PC와 Pi를 같은 Wi-Fi에 연결한다(위 "Wi-Fi 연결" 참고). 랜선 직결이나 같은 공유기도 똑같이 된다. 비밀번호를 매번 치지 않으려면 PC에서 한 번 `python capture/fetch.py setup-key --host <호스트>.local --user <사용자>`를 실행한다(윈도우에서도 됨, GUI의 "SSH 키 등록" 버튼과 같음).

연결 도우미와 원격 촬영(2026-11-25, GUI ① Pi 촬영 탭의 버튼과 같음, 자세한 옵션은 `사용설명서.md` 4장):

- `fetch.py find`: 같은 네트워크에서 Pi 찾기 / `fetch.py check`: 연결 확인 / `fetch.py forget-key`: 바뀐 접속 키 지우기 / `fetch.py push`: capture.py를 Pi로 보내기
- `fetch.py shoot --part check|background|sample`: PC에서 Pi의 capture.py를 실행하고 끝나면 가져온다
- 모든 접속은 IPv4로 한다(`hostname.local`이 IPv6 주소로 먼저 잡혀 실패하던 문제)

```bash
python capture/fetch.py net --host <호스트>.local --user <사용자>
```

이 Pi는 `python capture/fetch.py net --host hostname.local --user username`이다 (2026-11-24 SD 카드 기록 때 설정).

- 인자 없이는 가장 최근 세션만 가져온다. `--session 이름`으로 골라 받거나 `--all`로 전부 받는다.
- rsync가 있으면 rsync를 쓰므로 다시 실행해도 바뀐 파일만 받는다.
- 압축은 기본으로 끈다(`--compress`로 켬). 2026-11-25 실측에서 31 MB 세션이 압축 없이 39 s, 압축하면 52 s였다(Pi CPU 속도 제한 상태, 핫스팟). 중간에 끊기면 2번까지 다시 시도한다(`--retries`). rsync는 받던 파일을 이어서 받는다. 윈도우처럼 rsync가 없으면 scp로 처음부터 다시 받는다.
- 15초마다 연결을 확인하고, 1분쯤 응답이 없으면 실패로 끝낸다.
- 예전 명령 이름 `lan`도 그대로 된다.
- 속도(2026-11-25 실측): 핫스팟 Wi-Fi로 RAW 정지 촬영 한 세션(31 MB)을 39 s에 받았다(약 0.8 MB/s). 랜선은 100 Mbps(약 11 MB/s)가 상한이다.

- PC로 옮긴 세션은 Pi에서 지워 공간을 비운다 (`python3 capture.py list`로 남은 공간 확인, `rm -r ~/dihm_data/<세션>`).

## 4. 저장 형식

| 파일 | 내용 |
| --- | --- |
| `background_raw.npy`, `sample_raw.npy` | Bayer RAW 평균. uint16, 배열 모양 (2464, 3280). 10비트 센서 값을 16비트 눈금으로 옮긴 값(× 64) |
| `*_preview.jpg` | 확인용 흑백: RAW에서 가장 밝은 색 픽셀만 골라 대비를 늘림 (2026-11-25부터. 그 전엔 ISP 영상이라 파랗게 포화됨). 재구성에 쓰지 않는다 |
| `metadata.json` | 시각, 요청·실제 노출과 게인, LED 파장·전류, z₁·z₂, Bayer 순서, 흑레벨(16비트 눈금), 채널별 평균·포화 비율, 경고 |
| `frames/`, `frames.csv` | 연속 촬영 프레임과 촬영 시각 |
| `*.h264`, `*_pts.txt` | 동영상과 프레임 시각. `ffmpeg -framerate 10 -i sample.h264 -c copy sample.mp4`로 변환 |

재구성 코드에서 읽을 때:

```python
import json, numpy as np
meta = json.load(open("metadata.json"))
raw = np.load("sample_raw.npy").astype(np.float32) - meta["parts"]["sample"]["black_level_16bit"]
order = meta["raw"]["bayer_order"]   # 예: "RGGB" → raw[0::2, 0::2]가 R
```

## 5. Pi에서 처음 돌릴 때 확인할 것

이 코드는 Pi 실기에서 아직 돌려 보지 않았다. 처음 돌릴 때 아래를 확인하고 결과를 TODO에 적는다.

- [x] `check`가 노출을 바꾸면 신호 비율이 비례해서 바뀌는지 (노출 고정이 실제로 먹는지): 2026-11-25 렌즈 뗀 상태에서 20000 μs → B 7.1 %, 4990 μs → B 1.8 % (비 3.9, 노출 비 4.0). 실제 노출·게인도 요청값대로
- [ ] 전체 해상도 RAW 한 장 촬영 시간, 메모리 오류 여부 (`still -n 4`)
- [ ] `metadata.json`의 `raw.format`, `bayer_order`, `black_level_16bit` 값
- [ ] `timelapse --fmt jpeg` 전체 해상도에서 메모리 오류가 나는지, 실제 최소 간격
- [ ] `video` 1080p 크롭 녹화가 끊기지 않는지
