#!/usr/bin/env python3
"""Pi에서 찍은 DIHM 세션을 PC의 data/ 폴더로 가져온다 (PC에서 실행).

네트워크 (Wi-Fi 또는 랜선, SSH. PC와 Pi가 같은 네트워크에 있어야 한다)
  python capture/fetch.py net --host hostname.local --user username          가장 최근 세션
  python capture/fetch.py net --host hostname.local --session 20261124_153000_usaf
  python capture/fetch.py net --host hostname.local --all     전부 (rsync면 바뀐 것만)
  끊기면 이어서 다시 받는다(--retries). 압축은 기본으로 끈다(--compress로 켬).
  2026-11-25 실측: 31 MB 세션을 압축 없이 39 s, 압축하면 52 s (Pi CPU 속도 제한 상태, 핫스팟).
  예전 이름 lan도 그대로 쓸 수 있다.

비밀번호 없이 접속하기 (한 번만, 맥·윈도우 공통)
  python capture/fetch.py setup-key --host hostname.local --user username
  PC에 SSH 키가 없으면 만들고, Pi 비밀번호를 한 번 물은 뒤 키를 Pi에 등록한다.

연결 도우미
  python capture/fetch.py find                       같은 네트워크에서 Pi 찾기 (SSH 포트·MAC 주소)
  python capture/fetch.py check --host ... --user ...  연결 확인 (무엇이 문제인지 알려 줌)
  python capture/fetch.py forget-key --host ...      Pi를 다시 설치해 접속 키가 바뀌었을 때 예전 키 지우기
  python capture/fetch.py push --host ... --user ... 촬영 프로그램(capture.py)을 Pi로 보내기
  python capture/fetch.py setup-pi --host ... --user ...  Pi에 카메라 패키지(picamera2 등) 설치 (sudo 비밀번호를 물을 수 있음)

원격 촬영 (Pi에 접속해 capture.py를 실행하고, 끝나면 가져온다)
  python capture/fetch.py shoot --host ... --user ... --part check -e 100000          노출 확인 (저장 안 함)
  python capture/fetch.py shoot --host ... --user ... --part background --name hair  배경 (새 세션)
  python capture/fetch.py shoot --host ... --user ... --part sample --session <세션>  같은 세션에 시료
  모든 접속은 IPv4로 한다 (hostname.local이 IPv6 주소로 먼저 잡혀 실패하는 일을 막음).

Pi 쪽 경로는 capture.py와 맞춰져 있다: 홈의 dihm_data/.
"""

import argparse
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SOFTWARE = Path(__file__).resolve().parent.parent     # software/ (프로그램 폴더)
# reconstruct.work_root와 같은 규칙: 프로그램 폴더 안 data/ → 한 단계 위 data/ → 둘 다 없으면 프로그램 폴더
DEST_DEFAULT = (SOFTWARE if (SOFTWARE / "data").is_dir() or not (SOFTWARE.parent / "data").is_dir()
                else SOFTWARE.parent) / "data"
REMOTE_ROOT = "dihm_data"
LATEST_FILE = "LATEST"
CAPTURE_PY = Path(__file__).resolve().parent / "capture.py"
# Raspberry Pi 재단 MAC 주소 앞자리 (Pi 3B의 내장 Wi-Fi·랜은 b8:27:eb)
PI_OUI = ("b8:27:eb", "dc:a6:32", "e4:5f:01", "d8:3a:dd", "2c:cf:67", "28:cd:c1")
JUNK = ("._", ".DS_Store")  # 맥이 만드는 부속 파일 (크기 셀 때 뺀다)


def log(msg=""):
    print(msg, flush=True)


def die(msg):
    sys.exit(f"[오류] {msg}")


def mb(nbytes):
    return f"{nbytes / 1024**2:.1f} MB"


def is_junk(name):
    return name.startswith(JUNK)


def data_size(path):
    """맥이 만드는 ._ 파일 등은 빼고 센다."""
    path = Path(path)
    return sum(f.stat().st_size for f in path.rglob("*")
               if f.is_file() and not any(is_junk(p) for p in f.relative_to(path).parts))


def check_name(name):
    if not re.fullmatch(r"[\w\-]+", name):
        die(f"세션 이름이 이상합니다: {name!r}")
    return name


def summarize(session):
    meta_path = session / "metadata.json"
    if not meta_path.exists():
        log(f"  {session.name}: metadata.json 없음")
        return
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    req = meta.get("requested", {})
    led = meta.get("led", {})
    geo = meta.get("geometry_mm", {})
    log(f"  {session.name}: {meta.get('mode')}, 노출 {req.get('exposure_us')} μs, "
        f"파장 {led.get('wavelength_nm')} nm, z1 {geo.get('z1_source_to_sample')} mm, "
        f"z2 {geo.get('z2_sample_to_sensor')} mm, {mb(data_size(session))}")
    for w in meta.get("warnings", []):
        log(f"    [경고] {w}")


def show_previews(sessions):
    for s in sessions:
        for img in sorted(s.glob("*_preview.jpg")):
            if sys.platform == "darwin":
                subprocess.run(["open", str(img)], check=False)
            elif sys.platform.startswith("win"):
                os.startfile(str(img))  # noqa: windows 전용
            else:
                subprocess.run(["xdg-open", str(img)], check=False)


# ---------------------------------------------------------------- 네트워크 (Wi-Fi·랜선)

def ssh_target(args):
    return f"{args.user}@{args.host}" if args.user else args.host


def ssh_opts(args):
    """ssh·scp 공통 옵션. --batch면 비밀번호를 묻지 않고 바로 실패한다 (GUI용)."""
    # Wi-Fi가 잠깐 끊겨도 바로 끊지 않고, 완전히 끊기면 약 1분 안에 실패로 끝낸다
    # AddressFamily=inet: IPv4로만 접속 (.local 이름이 IPv6 링크 로컬 주소로 먼저 잡혀 실패하는 일을 막음)
    opts = ["-o", "AddressFamily=inet", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
    if args.batch:
        # 처음 접속하는 Pi의 호스트 키는 받아 두고(바뀐 키는 여전히 거부), 비밀번호는 묻지 않는다
        opts += ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
    return opts


def ssh_run(args, remote_cmd):
    cmd = ["ssh"] + ssh_opts(args) + (["-p", str(args.port)] if args.port else []) + [ssh_target(args), remote_cmd]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        die(f"SSH 실패 ({' '.join(cmd)}):\n{r.stderr.strip()}{ssh_hint(args, r.stderr)}")
    return r.stdout


def ssh_hint(args, stderr):
    """ssh 오류 문구를 보고 다음에 할 일을 알려 준다."""
    who = f" --host {args.host}" + (f" --user {args.user}" if args.user else "")
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in stderr:
        return ("\n      Pi의 접속 키가 바뀌었습니다 (OS를 다시 설치했으면 정상). 예전 키를 지우세요:\n"
                f"      GUI의 '연결 확인' 또는  python capture/fetch.py forget-key{who}")
    if "Permission denied" in stderr:
        return ("\n      비밀번호 없이 접속하도록 SSH 키를 등록하세요: GUI의 'SSH 키 등록' 버튼 또는\n"
                f"      python capture/fetch.py setup-key{who}")
    if "Could not resolve" in stderr or "nodename nor servname" in stderr:
        return "\n      주소를 찾지 못했습니다. 같은 Wi-Fi인지 확인하고, 'Pi 찾기'로 IP를 찾아 넣어 보세요."
    if "timed out" in stderr or "No route" in stderr or "refused" in stderr:
        return "\n      Pi가 꺼져 있거나 다른 네트워크에 있습니다. 같은 Wi-Fi인지, Pi 부팅이 끝났는지 확인하세요."
    return ""


# ---------------------------------------------------------------- 연결 도우미

def ipv4_of(host, timeout=4.0):
    """호스트 이름의 IPv4 주소 (못 찾으면 None)."""
    try:
        ipaddress.IPv4Address(host)
        return host
    except ValueError:
        pass
    old = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    try:
        infos = socket.getaddrinfo(host, 22, socket.AF_INET, socket.SOCK_STREAM)
        return infos[0][4][0] if infos else None
    except OSError:
        return None
    finally:
        socket.setdefaulttimeout(old)


def port_open(ip, port=22, timeout=1.0):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def ssh_banner(ip, port=22, timeout=0.8):
    """SSH 서버가 처음 보내는 인사말 (예: SSH-2.0-OpenSSH_10.0p2 Debian-7). 포트가 닫혔으면 None."""
    try:
        with socket.create_connection((ip, port), timeout=timeout) as c:
            c.settimeout(1.5)
            try:
                return c.recv(128).decode("ascii", "replace").strip() or "SSH"
            except OSError:
                return "SSH"
    except OSError:
        return None


def local_ipv4():
    """이 PC의 IPv4 주소 (기본 경로 쪽). 패킷은 보내지 않는다."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def arp_table():
    """IP → MAC (소문자, 두 자리씩 콜론). 맥·윈도우·리눅스의 arp -a 출력을 읽는다."""
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for line in out.splitlines():
        ip = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
        mac = re.search(r"([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})", line)
        if ip and mac:
            parts = re.split(r"[:-]", mac.group(1).lower())
            table[ip.group(1)] = ":".join(p.zfill(2) for p in parts)
    return table


def find_pis(host_hint="hostname.local", log_fn=log):
    """같은 네트워크(/24)에서 SSH 포트가 열린 기기를 찾고, Raspberry Pi로 보이는 것을 앞에 둔다.
    Pi 판별: MAC 앞자리(Raspberry Pi 재단) 또는 SSH 인사말의 Debian/Raspbian.
    (맥의 Homebrew 파이썬은 ARP 표가 비어 보이는 경우가 있어 인사말도 함께 본다.)
    [{"ip", "mac", "is_pi", "name", "banner"}] 를 돌려준다."""
    found = {}
    names = {}
    if host_hint:
        ip = ipv4_of(host_hint, 3.0)
        if ip:
            names[ip] = host_hint
            b = ssh_banner(ip)
            if b:
                found[ip] = b
                log_fn(f"  {host_hint} → {ip} (SSH 열림)")
    me = local_ipv4()
    if me:
        net = ipaddress.ip_network(f"{me}/24", strict=False)
        log_fn(f"  {net} 를 훑는 중 (약 10초)…")
        hosts = [str(h) for h in net.hosts() if str(h) != me and str(h) not in found]
        with ThreadPoolExecutor(max_workers=64) as ex:
            for h, b in zip(hosts, ex.map(ssh_banner, hosts)):
                if b:
                    found[h] = b
    else:
        log_fn("  이 PC의 IPv4 주소를 알 수 없습니다 (네트워크 연결 확인).")
    arp = arp_table()
    res = []
    for ip, banner in found.items():
        mac = arp.get(ip, "")
        debian = bool(re.search(r"Debian|Raspbian", banner))
        res.append({"ip": ip, "mac": mac, "is_pi": mac.startswith(PI_OUI) or debian,
                    "name": names.get(ip, ""), "banner": banner})
    # SSH는 안 열렸어도 Pi MAC이 보이면 알려 준다 (부팅 중 등)
    for ip, mac in arp.items():
        if mac.startswith(PI_OUI) and ip not in found:
            res.append({"ip": ip, "mac": mac, "is_pi": True, "name": "", "ssh_closed": True})
    res.sort(key=lambda r: (not r["is_pi"], r.get("ssh_closed", False), ipaddress.ip_address(r["ip"])))
    return res


def diagnose(host, user=None, port=None):
    """연결 상태를 단계별로 확인한다. (코드, 설명, IPv4) 를 돌려준다.
    코드: ok / resolve / port / hostkey / nokey / ssh"""
    ip = ipv4_of(host)
    if ip is None:
        return "resolve", f"'{host}'의 주소를 찾지 못했습니다. 같은 Wi-Fi인지 확인하거나 'Pi 찾기'로 IP를 찾으세요.", None
    if not port_open(ip, port or 22, 4.0):
        return "port", (f"{host} ({ip})의 SSH 포트에 연결되지 않습니다. Pi가 꺼져 있거나, 부팅 중이거나, "
                        "다른 네트워크에 있습니다."), ip
    target = f"{user}@{ip}" if user else ip
    cmd = (["ssh", "-o", "AddressFamily=inet", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new"] + (["-p", str(port)] if port else [])
           + [target, "echo ok; hostname; test -f capture.py && echo has_capture || echo no_capture; "
                      "python3 -c 'import picamera2' 2>/dev/null && echo has_picam || echo no_picam"])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode == 0:
        lines = r.stdout.split()
        name = lines[1] if len(lines) > 1 else "?"
        extra = "" if "has_capture" in lines else " 단, Pi 홈 폴더에 capture.py가 없습니다 ('촬영 프로그램 보내기')."
        if "no_picam" in lines:
            extra += " 그리고 Pi에 카메라 패키지 picamera2가 없습니다 (Lite면 정상, 'Pi 패키지 설치')."
        return "ok", f"연결됨: {target} (Pi 이름 {name}).{extra}", ip
    err = r.stderr
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in err:
        return "hostkey", ("Pi의 접속 키가 바뀌었습니다. OS를 다시 설치했다면 정상입니다. "
                           "예전 키를 지우면 다시 연결됩니다."), ip
    if "Permission denied" in err:
        return "nokey", "연결은 되지만 SSH 키가 등록되지 않았습니다. 'SSH 키 등록'을 한 번 하세요.", ip
    return "ssh", f"SSH 오류: {err.strip()[-300:]}", ip


def forget_host(host):
    """known_hosts에서 이 Pi의 예전 키를 지운다 (이름과 IPv4 둘 다)."""
    names = [host]
    ip = ipv4_of(host)
    if ip and ip != host:
        names.append(ip)
    done = []
    for n in names:
        r = subprocess.run(["ssh-keygen", "-R", n], capture_output=True, text=True)
        if r.returncode == 0 and "not found" not in (r.stdout + r.stderr):
            done.append(n)
    return done


def cmd_find(args):
    log("Pi 찾기")
    res = find_pis(args.hint, log)
    if not res:
        log("SSH가 열린 기기를 찾지 못했습니다. Pi가 켜져 있고 이 PC와 같은 Wi-Fi인지 확인하세요.")
        return
    for r in res:
        tag = "Pi로 보임" if r["is_pi"] else "다른 기기"
        extra = "  (SSH 닫힘: 부팅 중이거나 SSH 꺼짐)" if r.get("ssh_closed") else ""
        log(f"  {r['ip']:<16} {tag:<8} {r['name']:<15} {r.get('banner', '')}{extra}")


def cmd_check(args):
    code, msg, ip = diagnose(args.host, args.user, args.port)
    log(msg)
    if code == "hostkey":
        log(f"  지우려면: python capture/fetch.py forget-key --host {args.host}")
    if code != "ok":
        sys.exit(1)


def cmd_forget_key(args):
    done = forget_host(args.host)
    log("예전 키를 지웠습니다: " + ", ".join(done) if done else "known_hosts에 지울 키가 없습니다.")


def cmd_push(args):
    """capture.py를 Pi 홈 폴더로 보낸다."""
    cmd = ["scp"] + ssh_opts(args) + (["-P", str(args.port)] if args.port else [])
    cmd += [str(CAPTURE_PY), f"{ssh_target(args)}:capture.py"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        die(f"보내기 실패:\n{r.stderr.strip()}{ssh_hint(args, r.stderr)}")
    log(f"보냄: {CAPTURE_PY.name} → {ssh_target(args)}:~/capture.py")


PI_PACKAGES = "python3-picamera2 python3-pil"


def cmd_setup_pi(args):
    """Pi에 카메라 패키지를 설치한다. sudo 비밀번호를 물으면 이 창에서 입력한다 (새 창에서 연다)."""
    remote = (f"sudo apt-get update && sudo apt-get install -y {PI_PACKAGES} --no-install-recommends"
              " && python3 -c 'import picamera2; print(\"picamera2 설치 확인\")'")
    cmd = (["ssh", "-t", "-o", "AddressFamily=inet", "-o", "ConnectTimeout=8"]
           + (["-p", str(args.port)] if args.port else []) + [ssh_target(args), remote])
    log(f"Pi에 설치: {PI_PACKAGES}  (인터넷 필요, 몇 분 걸릴 수 있음)")
    log("sudo 비밀번호를 물으면 Pi 사용자 비밀번호를 입력하세요 (입력해도 화면에 보이지 않습니다).")
    if subprocess.run(cmd).returncode != 0:
        die("설치 실패. Pi가 인터넷에 연결돼 있는지(Wi-Fi), 위 메시지를 확인하세요.")
    log("설치 끝.")


def cmd_shoot(args):
    """Pi에서 capture.py를 실행한다. check가 아니면 끝난 뒤 그 세션을 가져온다."""
    q = shlex.quote
    if args.part == "check":
        remote = f"cd ~ && python3 capture.py check --no-prompt -e {int(args.exposure)}"
    else:
        remote = (f"cd ~ && python3 capture.py still --only {args.part} --no-prompt "
                  f"-e {int(args.exposure)} -n {int(args.frames)}")
        if args.session:
            remote += f" --session {q(check_name(args.session))}"
        elif args.name:
            remote += f" --name {q(args.name)}"
        for opt, v in (("--wavelength", args.wavelength), ("--z1", args.z1), ("--z2", args.z2),
                       ("--led-current", args.led_current)):
            if v is not None:
                remote += f" {opt} {float(v):g}"
        if args.note:
            remote += f" --note {q(args.note)}"
    cmd = ["ssh"] + ssh_opts(args) + (["-p", str(args.port)] if args.port else []) + [ssh_target(args), remote]
    log(f"Pi에서 실행: {remote}")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    session, out = None, []
    for line in proc.stdout:
        line = line.rstrip("\n")
        out.append(line)
        log(line)
        m = re.search(r"세션: .*/(\S+)$", line)
        if m:
            session = m.group(1)
    rc = proc.wait()
    if rc != 0:
        text = "\n".join(out)
        if "can't open file" in text or "No such file" in text:
            die("Pi 홈 폴더에 capture.py가 없습니다. GUI의 '촬영 프로그램 보내기' 또는 "
                f"python capture/fetch.py push --host {args.host}" + (f" --user {args.user}" if args.user else ""))
        die(f"Pi에서 촬영 실패 (코드 {rc}).{ssh_hint(args, text)}")
    if args.part == "check":
        return
    if not session:
        die("세션 이름을 찾지 못했습니다 (capture.py 출력 확인).")
    log(f"SESSION={session}")
    if args.no_fetch:
        return
    log("\n가져오는 중…")
    args.session, args.all = [session], False
    cmd_net(args)


def remote_sessions(args):
    out = ssh_run(args, f"find {REMOTE_ROOT} -mindepth 1 -maxdepth 1 -type d -printf '%f\\n'")
    return sorted(check_name(n) for n in out.split())


def remote_latest(args):
    name = ssh_run(args, f"cat {REMOTE_ROOT}/{LATEST_FILE}").strip()
    if not name:
        die("Pi에 최근 세션 기록이 없습니다.")
    return check_name(name)


def transfer(cmd, name, retries):
    """전송 명령을 실행하고, 실패하면 retries번까지 다시 시도한다 (rsync는 받던 데서 이어 받음)."""
    for attempt in range(retries + 1):
        if attempt:
            log(f"  다시 시도 {attempt}/{retries}: {name}")
            time.sleep(3)
        if subprocess.run(cmd).returncode == 0:
            return
    die(f"전송 실패 ({retries + 1}번 시도): {' '.join(cmd)}\n"
        "      Wi-Fi 신호, PC와 Pi가 같은 네트워크인지 확인하세요.")


def cmd_net(args):
    if args.all:
        names = remote_sessions(args)
    elif args.session:
        names = [check_name(n) for n in args.session]
    else:
        names = [remote_latest(args)]
    if not names:
        log("Pi에 세션이 없습니다.")
        return
    dest = Path(args.dest).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    use_rsync = shutil.which("rsync") is not None and not args.scp
    target = ssh_target(args)
    got = []
    for name in names:
        dst = dest / name
        if use_rsync:
            cmd = ["rsync", "-a", "--partial"] + (["-z"] if args.compress else [])
            cmd += ["-e", " ".join(["ssh"] + ssh_opts(args) + (["-p", str(args.port)] if args.port else []))]
            cmd += [f"{target}:{REMOTE_ROOT}/{name}/", f"{dst}/"]
        else:
            if dst.exists() and not args.overwrite:
                log(f"  이미 있음, 건너뜀: {name}  (다시 받으려면 --overwrite)")
                got.append(dst)
                continue
            cmd = ["scp", "-r"] + (["-C"] if args.compress else []) + ssh_opts(args)
            cmd += ["-P", str(args.port)] if args.port else []
            cmd += [f"{target}:{REMOTE_ROOT}/{name}", str(dest)]
        log(f"  받는 중: {name}")
        transfer(cmd, name, args.retries)
        got.append(dst)
    log("\n가져온 세션:")
    for d in got:
        summarize(d)
    if args.show:
        show_previews(got)


def cmd_setup_key(args):
    """PC의 SSH 공개 키를 Pi의 ~/.ssh/authorized_keys에 등록한다 (ssh-copy-id 대신, 윈도우에서도 됨)."""
    ssh_dir = Path.home() / ".ssh"
    pubs = [ssh_dir / f"{n}.pub" for n in ("id_ed25519", "id_ecdsa", "id_rsa")]
    pub = next((p for p in pubs if p.exists()), None)
    if pub is None:
        key = ssh_dir / "id_ed25519"
        if key.exists():
            die(f"{key}는 있는데 {key}.pub가 없습니다. 직접 확인하세요.")
        ssh_dir.mkdir(mode=0o700, exist_ok=True)
        log(f"PC에 SSH 키가 없어 새로 만듭니다: {key}")
        if subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-q", "-f", str(key)]).returncode != 0:
            die("ssh-keygen 실패 (OpenSSH 클라이언트가 설치돼 있는지 확인)")
        pub = key.with_name(key.name + ".pub")
    k = pub.read_text(encoding="utf-8").strip()
    q = shlex.quote(k)
    remote = ("umask 077; mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && "
              f"(grep -qxF {q} ~/.ssh/authorized_keys || echo {q} >> ~/.ssh/authorized_keys)")
    port = ["-p", str(args.port)] if args.port else []
    base = ["ssh", "-o", "AddressFamily=inet", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new"] + port
    log(f"공개 키 {pub}를 {ssh_target(args)}에 등록합니다.")
    log("Pi 사용자 비밀번호를 물으면 입력하세요 (입력해도 화면에 보이지 않습니다).")
    if subprocess.run(base + [ssh_target(args), remote]).returncode != 0:
        die("등록 실패. 호스트·사용자 이름과 비밀번호를 확인하세요.")
    ok = subprocess.run(base + ["-o", "BatchMode=yes", ssh_target(args), "true"]).returncode == 0
    log("확인: 이제 비밀번호 없이 접속됩니다." if ok else "[경고] 등록은 했지만 비밀번호 없는 접속 확인에 실패했습니다.")


# ---------------------------------------------------------------- 명령줄

def build_parser():
    p = argparse.ArgumentParser(description="Pi의 DIHM 세션을 PC data/ 폴더로 가져오기",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dest", default=str(DEST_DEFAULT), help=f"저장 위치 (기본 {DEST_DEFAULT})")
    p.add_argument("--show", action="store_true", help="가져온 뒤 미리보기 JPEG 열기")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("net", aliases=["lan", "wifi"], help="네트워크(Wi-Fi·랜선, SSH)로 가져오기")
    s.add_argument("--host", required=True, help="Pi 주소 (예: hostname.local 또는 IP)")
    s.add_argument("--user", help="Pi 사용자 이름 (생략하면 ~/.ssh/config 또는 PC 사용자 이름)")
    s.add_argument("--port", type=int, help="SSH 포트")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--session", nargs="+", help="세션 폴더 이름 (생략하면 가장 최근 세션)")
    g.add_argument("--all", action="store_true", help="모든 세션")
    s.add_argument("--scp", action="store_true", help="rsync 대신 scp 사용")
    s.add_argument("--overwrite", action="store_true", help="scp일 때 이미 있어도 다시 받기")
    s.add_argument("--batch", action="store_true", help="비밀번호를 묻지 않음 (SSH 키 필요, GUI에서 씀)")
    s.add_argument("--compress", dest="compress", action="store_true", default=False,
                   help="압축해서 보내기 (기본 끔. Pi CPU가 느리면 오히려 느려진다: 실측 39 s → 52 s)")
    s.add_argument("--no-compress", dest="compress", action="store_false", help=argparse.SUPPRESS)  # 예전 옵션
    s.add_argument("--retries", type=int, default=2, help="전송이 끊기면 다시 시도할 횟수 (기본 2)")
    s.set_defaults(func=cmd_net)

    def conn(sp, required=True):
        sp.add_argument("--host", required=required, help="Pi 주소 (예: hostname.local 또는 IP)")
        sp.add_argument("--user", help="Pi 사용자 이름")
        sp.add_argument("--port", type=int, help="SSH 포트")

    s = sub.add_parser("find", help="같은 네트워크에서 Pi 찾기")
    s.add_argument("--hint", default="hostname.local", help="먼저 확인할 이름 (기본 hostname.local)")
    s.set_defaults(func=cmd_find)

    s = sub.add_parser("check", help="연결 확인 (무엇이 문제인지 알려 줌)")
    conn(s)
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("forget-key", help="Pi를 다시 설치해 접속 키가 바뀌었을 때 예전 키 지우기")
    s.add_argument("--host", required=True, help="Pi 주소")
    s.set_defaults(func=cmd_forget_key)

    s = sub.add_parser("push", help="촬영 프로그램(capture.py)을 Pi 홈 폴더로 보내기")
    conn(s)
    s.set_defaults(func=cmd_push, batch=True)

    s = sub.add_parser("setup-pi", help="Pi에 카메라 패키지(picamera2 등) 설치 (OS를 새로 깔았을 때)")
    conn(s)
    s.add_argument("--pause", action="store_true", help="끝나면 Enter를 기다림 (새 창에서 열 때)")
    s.set_defaults(func=cmd_setup_pi)

    s = sub.add_parser("shoot", help="Pi에서 촬영하고 가져오기 (원격 실행)")
    conn(s)
    s.add_argument("--part", required=True, choices=["check", "background", "sample"],
                   help="check: 노출 확인(저장 안 함) / background: 배경 / sample: 시료")
    s.add_argument("-e", "--exposure", type=int, default=100000, help="노출 μs (기본 100000)")
    s.add_argument("-n", "--frames", type=int, default=4, help="평균할 장 수 (기본 4)")
    s.add_argument("--session", help="이어서 찍을 세션 이름 (시료를 배경과 같은 세션에)")
    s.add_argument("--name", help="새 세션 이름 (예: hair)")
    s.add_argument("--wavelength", type=float, help="LED 파장 nm")
    s.add_argument("--z1", type=float, help="광원–시료 mm")
    s.add_argument("--z2", type=float, help="시료–센서 mm")
    s.add_argument("--led-current", type=float, help="LED 전류 mA")
    s.add_argument("--note", help="메모")
    s.add_argument("--no-fetch", action="store_true", help="찍기만 하고 가져오지 않음")
    s.add_argument("--retries", type=int, default=2, help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_shoot, batch=True, compress=False, scp=False, overwrite=False, show=False)

    s = sub.add_parser("setup-key", help="비밀번호 없이 접속하도록 SSH 키를 Pi에 등록 (한 번만)")
    s.add_argument("--host", required=True, help="Pi 주소")
    s.add_argument("--user", help="Pi 사용자 이름")
    s.add_argument("--port", type=int, help="SSH 포트")
    s.add_argument("--pause", action="store_true", help="끝나면 Enter를 기다림 (새 창에서 열 때)")
    s.set_defaults(func=cmd_setup_key)
    return p


def main():
    args = build_parser().parse_args()
    if not getattr(args, "pause", False):
        args.func(args)
        return
    code = 0   # 새 창에서 열었을 때: 오류 문구를 먼저 보여 주고 Enter를 기다린다
    try:
        args.func(args)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, flush=True)
            code = 1
        else:
            code = e.code or 0
    try:
        input("\nEnter를 누르면 창이 닫힙니다.")
    except EOFError:
        pass
    sys.exit(code)


if __name__ == "__main__":
    main()
