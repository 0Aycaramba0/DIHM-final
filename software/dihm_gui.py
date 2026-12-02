#!/usr/bin/env python3
"""DIHM 가져오기·복원 GUI (PC에서 실행)

    python dihm_gui.py

왼쪽은 탭 두 개다.
  ① Pi 촬영
     - Pi 연결: Pi 찾기(같은 Wi-Fi에서 자동 검색), 연결 확인(무엇이 문제인지 알려 주고 고칠 수 있으면 고침),
       SSH 키 등록, 촬영 프로그램 보내기
     - 촬영: 노출 확인 → ① 배경 찍기(시료 빼고) → ② 시료 찍기(시료 넣고). Pi에서 capture.py를 실행하고
       끝나면 자동으로 data/로 가져와 ② 복원 탭에서 미리보기까지 한다.
     - 가져오기: 이미 찍은 세션을 받는다
  ② 복원
     - 세션: data/ 안의 세션을 고르면 메타데이터와 정규화 홀로그램을 보여 준다
     - 미리보기: 가운데 영역만 이 창 안에서 계산한다. 오른쪽 아래 z₂ 슬라이더로 초점을 바꿔 볼 수 있다.
     - 전체 복원·저장: reconstruction/reconstruct.py를 실행해 results/<세션>/에 저장하고 결과를 띄운다.
오른쪽 보기: 홀로그램 / 진폭 / 위상 / 초점 곡선 / 처리 단계(RAW → 파란 픽셀 → 홀로그램 → 복원) /
전·후 비교 / 초점 변화(여러 z₂에서 본 같은 영역). 그림은 reconstruction/figures.py가 그린다.
명령줄 프로그램과 같은 함수를 쓰므로 결과는 명령줄로 돌린 것과 같다.
"""

import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:
    v = f"{sys.version_info.major}.{sys.version_info.minor}"
    sys.exit("[오류] 이 파이썬에는 tkinter(GUI 모듈)가 없습니다.\n"
             f"  맥 Homebrew 파이썬이면: brew install python-tk@{v}\n"
             "  윈도우·맥 python.org 설치본에는 들어 있습니다.")

import numpy as np
import matplotlib

matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "reconstruction"))
sys.path.insert(0, str(ROOT / "capture"))
import reconstruct as R  # noqa: E402
import figures as FG  # noqa: E402
import metrics as MT  # noqa: E402
import fetch as F  # noqa: E402

WORK = R.ROOT                  # data/·results/가 있는 곳 (프로젝트는 software/의 한 단계 위)
DATA = WORK / "data"
RESULTS = WORK / "results"
FETCH = ROOT / "capture" / "fetch.py"
RECON = ROOT / "reconstruction" / "reconstruct.py"
SETTINGS = Path.home() / ".dihm_gui.json"
VIEWS = (("camera", "카메라 원본"), ("holo", "홀로그램"), ("amp", "진폭"), ("phase", "위상"), ("focus", "초점 곡선"),
         ("steps", "처리 단계"), ("compare", "전/후"), ("montage", "초점 변화"), ("chan", "채널 비교"))
EXPLAIN = ("camera", "steps", "compare", "montage", "chan")
EXPLAIN_PNG = {"camera": "camera_raw.png", "steps": "steps.png", "compare": "compare.png", "montage": "focus_montage.png",
               "chan": "channel_compare.png"}


def open_path(p):
    p = str(p)
    if sys.platform == "darwin":
        subprocess.run(["open", p], check=False)
    elif sys.platform.startswith("win"):
        os.startfile(p)  # noqa: 윈도우 전용
    else:
        subprocess.run(["xdg-open", p], check=False)


def open_terminal(cmd):
    """명령을 새 터미널 창에서 실행한다 (비밀번호 입력이 필요한 SSH 키 등록용)."""
    cmd = [str(c) for c in cmd]
    if sys.platform.startswith("win"):
        subprocess.Popen(cmd, cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE)
    elif sys.platform == "darwin":
        f = Path(tempfile.gettempdir()) / "dihm_ssh_setup.command"
        f.write_text(f"#!/bin/bash\ncd {shlex.quote(str(ROOT))}\n{shlex.join(cmd)}\n", encoding="utf-8")
        f.chmod(0o755)
        subprocess.run(["open", str(f)], check=False)
    else:
        term = next((t for t in ("x-terminal-emulator", "xterm") if shutil.which(t)), None)
        if term is None:
            raise OSError("터미널 프로그램을 찾지 못했습니다: " + shlex.join(cmd))
        subprocess.Popen([term, "-e"] + cmd, cwd=ROOT)


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(d):
    try:
        SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def fmt(v, unit=""):
    return "?" if v is None else f"{v:g}{unit}"


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.busy = False          # 작업(스레드 또는 하위 프로세스)은 한 번에 하나
        self.proc = None
        self.sessions = []
        self.extra = []            # data/ 밖에서 고른 세션 폴더
        self.prep_key = None       # 불러온 홀로그램의 조건 (같으면 다시 읽지 않는다)
        self.prep = None
        self.side = {}             # 같은 조건에서 채널만 바꾼 준비 결과 (자동 초점·채널 비교용)
        self.rec = None            # 미리보기용 Reconstructor (슬라이더가 씀)
        self.rec_iter = 0
        self.view = {}
        self.img_state = None      # (보기, 크기) 같으면 확대 상태를 유지한 채 영상만 바꾼다
        self.want_z = None
        self.shown_z = None
        self.slider_lock = False
        self.proc_lines = []       # 마지막 하위 프로세스 출력 (촬영 세션 이름 등을 읽는다)
        self.cur_session = None    # 배경을 찍은 세션 (시료를 같은 세션에 찍는다)
        self.auto_preview = False  # 시료 촬영 뒤 자동 미리보기
        self.settings = load_settings()
        FG.korean()

        # reconstruct.py의 출력도 이 창의 기록으로 보낸다
        R.log = lambda msg="": self.q.put(("log", str(msg)))
        R.warn = lambda msg: self.q.put(("log", f"[경고] {msg}"))

        root.title("DIHM 촬영·복원")
        root.geometry("1480x940")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self.on_tk_error
        self.build()
        self.refresh_sessions()
        self.root.after(100, self.poll)

    # ------------------------------------------------------------ 화면 구성

    def build(self):
        pw = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True)
        self.pw = pw
        # 왼쪽: 세로로 스크롤되는 패널 (글꼴이 크거나 창이 낮아도 잘리지 않게)
        leftwrap = ttk.Frame(pw)
        right = ttk.Frame(pw, padding=(0, 6, 6, 6))
        pw.add(leftwrap, weight=0)
        pw.add(right, weight=1)
        st = ttk.Frame(leftwrap, padding=(6, 0, 6, 6))
        st.pack(fill=tk.X, side=tk.BOTTOM)
        self.lcanvas = tk.Canvas(leftwrap, highlightthickness=0, borderwidth=0)
        lsb = ttk.Scrollbar(leftwrap, orient=tk.VERTICAL, command=self.lcanvas.yview)
        self.lcanvas.configure(yscrollcommand=lsb.set)
        lsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.lcanvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left = ttk.Frame(self.lcanvas, padding=6)
        self.left = left
        win = self.lcanvas.create_window((0, 0), window=left, anchor="nw")
        left.bind("<Configure>", lambda e: self.lcanvas.configure(scrollregion=self.lcanvas.bbox("all")))
        self.lcanvas.bind("<Configure>", lambda e: (self.lcanvas.itemconfigure(win, width=e.width),
                                                     self.rewrap(e.width)))
        for w in (self.lcanvas, left):
            w.bind("<Enter>", lambda e: self.root.bind_all("<MouseWheel>", self.on_wheel))
            w.bind("<Leave>", lambda e: self.root.unbind_all("<MouseWheel>"))
        self.wrap_labels = []
        self.tabs = ttk.Notebook(left)
        self.tabs.pack(fill=tk.BOTH, expand=True)
        t1 = ttk.Frame(self.tabs, padding=4)
        t2 = ttk.Frame(self.tabs, padding=4)
        self.tabs.add(t1, text="① Pi 촬영")
        self.tabs.add(t2, text="② 복원")
        self.tab_recon = t2
        self.build_pi(t1)
        self.build_sessions(t2)
        self.build_recon(t2)
        self.pbar = ttk.Progressbar(st, mode="indeterminate", length=100)
        self.pbar.pack(side=tk.LEFT)
        self.status = ttk.Label(st, text="대기")
        self.status.pack(side=tk.LEFT, padx=6, fill=tk.X, expand=True)
        self.build_viewer(right)
        wd = self.settings.get("work_dir")
        if wd and Path(wd).is_dir():
            self.set_work(Path(wd), save=False)
        self.show_work()
        self.tabs.bind("<<NotebookTabChanged>>", lambda e: self.root.after(10, self.fit_left))
        self.root.after(200, self.fit_left)

    def fit_left(self):
        """왼쪽 패널 폭을 내용에 맞춘다 (창 폭의 60 %까지, 경계는 손으로도 끌 수 있다)."""
        self.root.update_idletasks()
        need = self.left.winfo_reqwidth() + 24
        cur = self.pw.sashpos(0)
        limit = int(self.root.winfo_width() * 0.6) or need
        if cur < need:
            self.pw.sashpos(0, min(need, limit))
        self.lcanvas.configure(scrollregion=self.lcanvas.bbox("all"))

    def rewrap(self, width):
        """설명 글자의 줄바꿈 폭을 패널 폭에 맞춘다."""
        for lab in self.wrap_labels:
            lab.configure(wraplength=max(200, width - 50))

    def on_wheel(self, e):
        if self.lcanvas.yview() == (0.0, 1.0):
            return
        step = -1 * (e.delta // 120 if abs(e.delta) >= 120 else (1 if e.delta > 0 else -1))
        self.lcanvas.yview_scroll(step, "units")

    def build_pi(self, parent):
        s = self.settings
        # --- 연결
        f = ttk.LabelFrame(parent, text="Pi 연결 (같은 Wi-Fi)", padding=6)
        f.pack(fill=tk.X)
        self.host = tk.StringVar(value=s.get("host", "hostname.local"))
        self.user = tk.StringVar(value=s.get("user", "username"))
        self.port = tk.StringVar(value=s.get("port", ""))
        g = ttk.Frame(f)
        g.pack(fill=tk.X)
        g.columnconfigure(1, weight=1)
        ttk.Label(g, text="호스트").grid(row=0, column=0, sticky="w", padx=(0, 4))
        ttk.Entry(g, textvariable=self.host, width=14).grid(row=0, column=1, sticky="ew")
        self.find_btn = ttk.Button(g, text="Pi 찾기", command=self.do_find)
        self.find_btn.grid(row=0, column=2, padx=(4, 0))
        ttk.Label(g, text="사용자").grid(row=1, column=0, sticky="w", padx=(0, 4))
        ttk.Entry(g, textvariable=self.user, width=14).grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Label(g, text="포트").grid(row=2, column=0, sticky="w", padx=(0, 4))
        pf = ttk.Frame(g)
        pf.grid(row=2, column=1, columnspan=2, sticky="w")
        ttk.Entry(pf, textvariable=self.port, width=6).pack(side=tk.LEFT)
        ttk.Label(pf, text="보통 비움", foreground="gray").pack(side=tk.LEFT, padx=4)
        b = ttk.Frame(f)
        b.pack(fill=tk.X, pady=(4, 0))
        for c in range(2):
            b.columnconfigure(c, weight=1, uniform="cb")
        self.check_btn = ttk.Button(b, text="연결 확인", command=self.do_check)
        self.check_btn.grid(row=0, column=0, sticky="ew", padx=(0, 2))
        ttk.Button(b, text="SSH 키 등록", command=self.do_setup_key).grid(row=0, column=1, sticky="ew")
        self.push_btn = ttk.Button(b, text="촬영 프로그램을 Pi로 보내기", command=self.do_push)
        self.push_btn.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        self.conn_label = tk.Label(f, text="처음이면: Pi 찾기 → 연결 확인", fg="gray", justify=tk.LEFT,
                                   wraplength=300, anchor="w")
        self.conn_label.pack(fill=tk.X, pady=(4, 0))
        self.wrap_labels.append(self.conn_label)

        # --- 촬영
        f = ttk.LabelFrame(parent, text="촬영 (Pi에서 찍고 자동으로 가져옴)", padding=6)
        f.pack(fill=tk.X, pady=(6, 0))
        self.sh = {k: tk.StringVar(value=str(s.get("shoot", {}).get(k, d))) for k, d in (
            ("exposure", 100000), ("frames", 4), ("name", "sample"), ("wavelength", 430),
            ("z1", 24.09), ("z2", 5.91), ("led", ""), ("note", ""))}
        g = ttk.Frame(f)
        g.pack(fill=tk.X)
        g.columnconfigure(1, weight=1)
        rows = (("노출 (μs)", "exposure", ""), ("평균 장 수", "frames", ""),
                ("세션 이름", "name", "예: hair"), ("파장 (nm)", "wavelength", ""),
                ("z₁ 광원–시료 (mm)", "z1", "논문 24.09"), ("z₂ 시료–센서 (mm)", "z2", "논문 5.91"),
                ("LED 전류 (mA)", "led", "잰 값"), ("메모", "note", ""))
        for i, (lab, key, note) in enumerate(rows):
            ttk.Label(g, text=lab).grid(row=i, column=0, sticky="w", padx=(0, 4))
            ttk.Entry(g, textvariable=self.sh[key], width=10).grid(row=i, column=1, sticky="ew", pady=1)
            if note:
                ttk.Label(g, text=note, foreground="gray").grid(row=i, column=2, sticky="w", padx=(4, 0))
        self.expo_btn = ttk.Button(f, text="노출 확인 (저장 안 함)", command=lambda: self.do_shoot("check"))
        self.expo_btn.pack(fill=tk.X, pady=(5, 0))
        self.bg_btn = ttk.Button(f, text="① 배경 찍기 (시료 빼고)", command=lambda: self.do_shoot("background"))
        self.bg_btn.pack(fill=tk.X, pady=(3, 0))
        self.sm_btn = ttk.Button(f, text="② 시료 찍기 (시료 넣고)", command=lambda: self.do_shoot("sample"))
        self.sm_btn.pack(fill=tk.X, pady=(3, 0))
        r = ttk.Frame(f)
        r.pack(fill=tk.X, pady=(3, 0))
        ttk.Button(r, text="새 세션", command=self.new_session).pack(side=tk.RIGHT)
        self.cur_label = ttk.Label(r, text="현재 세션: 없음 (배경을 찍으면 새로 만듦)", foreground="gray",
                                   wraplength=220, justify=tk.LEFT)
        self.cur_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # --- 가져오기
        f = ttk.LabelFrame(parent, text="가져오기 (Pi에 있는 세션)", padding=6)
        f.pack(fill=tk.X, pady=(6, 0))
        self.lan_all = tk.BooleanVar(value=False)
        self.compress = tk.BooleanVar(value=s.get("compress", False))
        rr = ttk.Frame(f)
        rr.pack(fill=tk.X)
        ttk.Radiobutton(rr, text="가장 최근", variable=self.lan_all, value=False).pack(side=tk.LEFT)
        ttk.Radiobutton(rr, text="전부", variable=self.lan_all, value=True).pack(side=tk.LEFT, padx=4)
        ttk.Checkbutton(rr, text="압축", variable=self.compress).pack(side=tk.LEFT)
        self.fetch_btn = ttk.Button(f, text="가져오기", command=self.do_fetch)
        self.fetch_btn.pack(fill=tk.X, pady=(3, 0))

    def build_sessions(self, parent):
        f = ttk.LabelFrame(parent, text="2. 세션", padding=6)
        f.pack(fill=tk.X, pady=(6, 0))
        lf = ttk.Frame(f)
        lf.pack(fill=tk.X)
        self.lst = tk.Listbox(lf, height=7, exportselection=False, activestyle="none")
        sb = ttk.Scrollbar(lf, orient=tk.VERTICAL, command=self.lst.yview)
        self.lst.configure(yscrollcommand=sb.set)
        self.lst.pack(side=tk.LEFT, fill=tk.X, expand=True)
        sb.pack(side=tk.LEFT, fill=tk.Y)
        self.lst.bind("<<ListboxSelect>>", lambda e: self.on_select())
        b = ttk.Frame(f)
        b.pack(fill=tk.X, pady=(3, 0))
        ttk.Button(b, text="새로고침", command=self.refresh_sessions).pack(side=tk.LEFT)
        ttk.Button(b, text="다른 세션·결과 열기…", command=self.add_folder).pack(side=tk.LEFT, padx=3)
        ttk.Button(b, text="폴더 열기", command=lambda: self.session and open_path(self.session)).pack(side=tk.LEFT)
        w = ttk.Frame(f)
        w.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(w, text="바꾸기…", command=self.choose_work).pack(side=tk.RIGHT)
        self.work_label = ttk.Label(w, text="", foreground="gray", justify=tk.LEFT, wraplength=240)
        self.work_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.info = ttk.Label(f, text="", justify=tk.LEFT, wraplength=300)
        self.info.pack(fill=tk.X, pady=(4, 0))
        self.wrap_labels.append(self.info)

    def build_recon(self, parent):
        f = ttk.LabelFrame(parent, text="3. 복원", padding=6)
        f.pack(fill=tk.X, pady=(6, 0))
        self.wl = tk.StringVar()
        self.z1 = tk.StringVar()
        self.z2 = tk.StringVar()
        self.sample = tk.StringVar()
        self.channel = tk.StringVar(value="auto")
        self.plane = tk.BooleanVar(value=False)
        self.fmode = tk.StringVar(value="auto")
        self.fz = tk.StringVar()
        self.zmin = tk.StringVar()
        self.zmax = tk.StringVar()
        self.iters = tk.StringVar(value="0")
        self.psize = tk.StringVar(value="1024")
        self.stack = tk.BooleanVar(value=False)

        g = ttk.Frame(f)
        g.pack(fill=tk.X)
        row = 0

        def entry(label, var, width=9, note=""):
            nonlocal row
            ttk.Label(g, text=label).grid(row=row, column=0, sticky="w")
            ttk.Entry(g, textvariable=var, width=width).grid(row=row, column=1, sticky="w", pady=1)
            if note:
                ttk.Label(g, text=note, foreground="gray").grid(row=row, column=2, sticky="w")
            row += 1

        entry("파장 (nm)", self.wl)
        entry("z₁ 광원–시료 (mm)", self.z1, note="실측값")
        entry("z₂ 시료–센서 (mm)", self.z2, note="실측값")
        ttk.Label(g, text="채널").grid(row=row, column=0, sticky="w")
        ttk.Combobox(g, textvariable=self.channel, values=["auto", "all", "R", "G", "B"],
                     width=6, state="readonly").grid(row=row, column=1, sticky="w")
        row += 1
        ttk.Label(g, text="시료 파일 (선택)").grid(row=row, column=0, sticky="w")
        sf = ttk.Frame(g)
        sf.grid(row=row, column=1, columnspan=2, sticky="w")
        ttk.Entry(sf, textvariable=self.sample, width=14).pack(side=tk.LEFT)
        ttk.Button(sf, text="…", width=2, command=self.pick_sample).pack(side=tk.LEFT)
        row += 1
        ttk.Checkbutton(g, text="평면파로 계산 (점광원 배율 보정 안 함)", variable=self.plane).grid(
            row=row, column=0, columnspan=3, sticky="w")
        row += 1

        ttk.Separator(f).pack(fill=tk.X, pady=4)
        g2 = ttk.Frame(f)
        g2.pack(fill=tk.X)
        ttk.Label(g2, text="초점").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(g2, text="자동", variable=self.fmode, value="auto").grid(row=0, column=1, sticky="w")
        ttk.Radiobutton(g2, text="직접 z₂ =", variable=self.fmode, value="manual").grid(row=0, column=2, sticky="w")
        ttk.Entry(g2, textvariable=self.fz, width=7).grid(row=0, column=3, sticky="w")
        ttk.Label(g2, text="mm").grid(row=0, column=4, sticky="w")
        ttk.Label(g2, text="탐색 범위\n(빈칸: z₂±50%)").grid(row=1, column=0, sticky="w")
        ttk.Entry(g2, textvariable=self.zmin, width=6).grid(row=1, column=1, sticky="w")
        ttk.Label(g2, text="~").grid(row=1, column=2, sticky="e")
        ttk.Entry(g2, textvariable=self.zmax, width=7).grid(row=1, column=3, sticky="w")
        ttk.Label(g2, text="mm").grid(row=1, column=4, sticky="w")
        ttk.Label(g2, text="공액상 반복").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(g2, textvariable=self.iters, from_=0, to=200, width=5).grid(row=2, column=1, sticky="w")
        ttk.Label(g2, text="회 (0: 끔, 20 정도 권장)", foreground="gray").grid(row=2, column=2, columnspan=3, sticky="w")
        ttk.Label(g2, text="미리보기 크기").grid(row=3, column=0, sticky="w")
        ttk.Combobox(g2, textvariable=self.psize, values=["512", "1024", "2048"], width=6,
                     state="readonly").grid(row=3, column=1, sticky="w")
        ttk.Label(g2, text="픽셀 (가운데)", foreground="gray").grid(row=3, column=2, columnspan=3, sticky="w")
        ttk.Checkbutton(g2, text="전체 복원 때 초점 주변 11면도 저장", variable=self.stack).grid(
            row=4, column=0, columnspan=5, sticky="w")

        b = ttk.Frame(f)
        b.pack(fill=tk.X, pady=(6, 0))
        self.prev_btn = ttk.Button(b, text="미리보기", command=self.do_preview)
        self.prev_btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.full_btn = ttk.Button(b, text="전체 복원·저장", command=self.do_full)
        self.full_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=3)
        self.stop_btn = ttk.Button(b, text="중지", command=self.do_stop, state=tk.DISABLED, width=5)
        self.stop_btn.pack(side=tk.LEFT)
        b2 = ttk.Frame(f)
        b2.pack(fill=tk.X, pady=(3, 0))
        ttk.Button(b2, text="결과 폴더 열기", command=self.open_results).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(b2, text="리포커싱 동영상(GIF)", command=self.open_gif).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(3, 0))
        ttk.Label(f, text="전체 복원·저장 때 설명용 그림(처리 단계·전/후·초점 변화)과 GIF도 함께 저장됩니다.",
                  foreground="gray", wraplength=300).pack(fill=tk.X, pady=(3, 0))
        self.wrap_labels.append(f.winfo_children()[-1])

    def build_viewer(self, parent):
        top = ttk.Frame(parent)
        top.pack(fill=tk.X)
        self.mode = tk.StringVar(value="holo")
        for key, lab in VIEWS:
            ttk.Radiobutton(top, text=lab, variable=self.mode, value=key, command=self.draw).pack(side=tk.LEFT, padx=(0, 8))
        self.src_label = ttk.Label(top, text="", foreground="gray")
        self.src_label.pack(side=tk.LEFT, padx=10)

        vp = ttk.PanedWindow(parent, orient=tk.VERTICAL)
        vp.pack(fill=tk.BOTH, expand=True)
        fig_frame = ttk.Frame(vp)
        log_frame = ttk.Frame(vp)
        vp.add(fig_frame, weight=4)
        vp.add(log_frame, weight=1)

        self.fig = Figure(figsize=(8, 6), dpi=100)
        self.canvas = FigureCanvasTkAgg(self.fig, master=fig_frame)
        tb = NavigationToolbar2Tk(self.canvas, fig_frame, pack_toolbar=False)
        tb.update()
        tb.pack(side=tk.BOTTOM, fill=tk.X)
        zf = ttk.Frame(fig_frame)
        zf.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(zf, text="z₂ (mm)").pack(side=tk.LEFT)
        self.zscale = tk.Scale(zf, from_=1.0, to=10.0, resolution=0.001, orient=tk.HORIZONTAL,
                               showvalue=False, command=self.on_slider, state=tk.DISABLED)
        self.zscale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.zlabel = ttk.Label(zf, text="미리보기를 하면 초점을 움직일 수 있습니다", width=44)
        self.zlabel.pack(side=tk.LEFT)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        self.log_txt = tk.Text(log_frame, height=9, wrap=tk.WORD, font="TkFixedFont")
        lsb = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=lsb.set, state=tk.DISABLED)
        self.log_txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        lsb.pack(side=tk.LEFT, fill=tk.Y)
        self.blank("세션을 고르세요")

    # ------------------------------------------------------------ 공통

    def log(self, msg):
        t = self.log_txt
        t.configure(state=tk.NORMAL)
        t.insert(tk.END, msg + "\n")
        n = int(t.index("end-1c").split(".")[0])
        if n > 5000:
            t.delete("1.0", f"{n - 5000}.0")
        t.see(tk.END)
        t.configure(state=tk.DISABLED)

    def set_busy(self, busy, text=None):
        self.busy = busy
        st = tk.DISABLED if busy else tk.NORMAL
        for b in (self.fetch_btn, self.prev_btn, self.full_btn, self.find_btn, self.check_btn,
                  self.push_btn, self.expo_btn, self.bg_btn, self.sm_btn):
            b.configure(state=st)
        self.stop_btn.configure(state=tk.NORMAL if (busy and self.proc) else tk.DISABLED)
        if busy:
            self.pbar.start(12)
        else:
            self.pbar.stop()
        self.status.configure(text=text or ("작업 중…" if busy else "대기"))

    def run_job(self, name, text, fn, *a):
        """무거운 계산을 스레드에서 돌린다. 결과는 큐로 받아 화면 스레드에서 처리한다."""
        if self.busy:
            return False
        self.set_busy(True, text)

        def target():
            try:
                self.q.put(("job_ok", name, fn(*a)))
            except SystemExit as e:          # reconstruct.die()
                self.q.put(("job_err", name, str(e)))
            except MemoryError:
                self.q.put(("job_err", name, "[오류] 메모리가 모자랍니다. 미리보기 크기를 줄이세요."))
            except Exception as e:  # noqa: BLE001
                self.q.put(("log", traceback.format_exc()))
                self.q.put(("job_err", name, f"[오류] {type(e).__name__}: {e}"))

        threading.Thread(target=target, daemon=True).start()
        return True

    def run_proc(self, text, cmd, on_done):
        """명령줄 프로그램을 하위 프로세스로 돌리고 출력을 기록 창에 흘린다."""
        if self.busy:
            return
        self.log("\n$ " + " ".join(str(c) for c in cmd))
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            self.proc = subprocess.Popen([str(c) for c in cmd], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, encoding="utf-8", errors="replace", bufsize=1,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            self.log(f"[오류] 실행 실패: {e}")
            return
        self.set_busy(True, text)
        proc = self.proc
        self.proc_lines = []
        lines = self.proc_lines

        def reader():
            for line in proc.stdout:
                lines.append(line.rstrip("\n"))
                self.q.put(("log", line.rstrip("\n")))
            self.q.put(("proc_end", proc.wait(), on_done))

        threading.Thread(target=reader, daemon=True).start()

    def poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self.log(item[1])
                elif kind == "proc_end":
                    _, rc, on_done = item
                    self.proc = None
                    self.set_busy(False)
                    if rc != 0:
                        self.log(f"[끝남: 오류 코드 {rc}]")
                        self.status.configure(text="실패 (아래 기록 참고)")
                    on_done(rc)
                elif kind == "job_ok":
                    _, name, res = item
                    self.set_busy(False)
                    getattr(self, f"after_{name}")(res)
                    self.maybe_refocus()
                elif kind == "job_err":
                    _, name, msg = item
                    self.set_busy(False, "실패 (아래 기록 참고)")
                    self.log(msg)
                    if name != "refocus":
                        messagebox.showerror("오류", msg.replace("[오류] ", ""))
        except queue.Empty:
            pass
        self.root.after(80, self.poll)

    def on_tk_error(self, exc, val, tb):
        msg = "".join(traceback.format_exception(exc, val, tb))
        self.log(msg)
        messagebox.showerror("오류", f"{exc.__name__}: {val}\n(자세한 내용은 아래 기록 창)")

    def on_close(self):
        if self.proc:
            self.proc.terminate()
        self.root.destroy()

    # ------------------------------------------------------------ ① Pi 연결·촬영

    def conn(self, title="연결"):
        """화면의 호스트·사용자·포트 → fetch.py 인자 목록. 잘못됐으면 None."""
        host, user, port = self.host.get().strip(), self.user.get().strip(), self.port.get().strip()
        if not host:
            messagebox.showwarning(title, "Pi 호스트(예: hostname.local 또는 IP)를 넣거나 'Pi 찾기'를 누르세요.")
            return None
        if port and not port.isdigit():
            messagebox.showwarning(title, "포트는 숫자여야 합니다 (보통 비워 둡니다).")
            return None
        self.settings.update(host=host, user=user, port=port)
        for old in ("source", "volume"):      # 예전 SD 카드 설정
            self.settings.pop(old, None)
        save_settings(self.settings)
        a = ["--host", host]
        if user:
            a += ["--user", user]
        if port:
            a += ["--port", port]
        return a

    def set_conn(self, text, color="gray"):
        self.conn_label.configure(text=text, fg=color)

    def do_find(self):
        hint = self.host.get().strip()
        hint = hint if hint and not hint[0].isdigit() else "hostname.local"
        self.set_conn("같은 네트워크에서 찾는 중… (약 10초)")
        self.run_job("find", "Pi 찾는 중…", F.find_pis, hint, lambda m: self.q.put(("log", m)))

    def after_find(self, res):
        pis = [r for r in res if r["is_pi"] and not r.get("ssh_closed")]
        if not res:
            self.set_conn("찾지 못했습니다. Pi가 켜져 있고 이 PC와 같은 Wi-Fi인지 확인하세요. "
                          "Pi를 막 켰다면 2–3분 뒤 다시 찾으세요.", "red")
            return
        for r in res:
            self.log(f"  {r['ip']:<16} {'Pi로 보임' if r['is_pi'] else '다른 기기':<8} {r['name']} {r.get('banner', '')}")
        cands = pis or [r for r in res if not r.get("ssh_closed")]
        if len(cands) == 1:
            pick = cands[0]
        elif cands:
            pick = self.choose_host(cands)
            if pick is None:
                return
        else:
            self.set_conn("Pi는 보이지만 SSH가 닫혀 있습니다 (부팅 중이거나 SSH 꺼짐). 잠시 뒤 다시 찾으세요.", "red")
            return
        self.host.set(pick["ip"])
        self.set_conn(f"찾음: {pick['ip']} {pick['name']}  → '연결 확인'을 누르세요", "dark green")

    def choose_host(self, cands):
        """찾은 기기가 여럿일 때 고르는 작은 창."""
        win = tk.Toplevel(self.root)
        win.title("Pi 고르기")
        win.transient(self.root)
        ttk.Label(win, text="SSH가 열린 기기가 여럿입니다. Pi를 고르세요.", padding=6).pack()
        lb = tk.Listbox(win, width=60, height=min(10, len(cands)))
        for r in cands:
            lb.insert(tk.END, f"{r['ip']:<16} {'Pi로 보임' if r['is_pi'] else '다른 기기'}  {r['name']}  {r.get('banner', '')}")
        lb.selection_set(0)
        lb.pack(padx=6)
        out = {}

        def ok():
            sel = lb.curselection()
            out["r"] = cands[sel[0]] if sel else None
            win.destroy()

        ttk.Button(win, text="선택", command=ok).pack(pady=6)
        win.grab_set()
        self.root.wait_window(win)
        return out.get("r")

    def do_check(self):
        a = self.conn("연결 확인")
        if a is None:
            return
        self.set_conn("확인 중…")
        port = int(self.port.get()) if self.port.get().strip() else None
        self.run_job("check", "연결 확인 중…", F.diagnose, self.host.get().strip(), self.user.get().strip() or None, port)

    def after_check(self, r):
        code, msg, ip = r
        self.log(msg)
        self.set_conn(msg, "dark green" if code == "ok" else "red")
        host = self.host.get().strip()
        if code == "hostkey":
            if messagebox.askyesno("접속 키가 바뀜",
                                   msg + "\n\n이 PC에 저장된 예전 키를 지우고 다시 확인할까요?\n"
                                   "(Pi를 다시 설치하지 않았는데 이 메시지가 나오면 '아니요'를 누르고 확인하세요.)"):
                done = F.forget_host(host)
                self.log("예전 키를 지웠습니다: " + (", ".join(done) or "없음"))
                self.root.after(100, self.do_check)
        elif code == "nokey":
            if messagebox.askyesno("SSH 키", msg + "\n\n지금 등록할까요? 새 창에서 Pi 비밀번호를 한 번 입력합니다."):
                self.do_setup_key()
        elif code == "ok" and ("capture.py가 없습니다" in msg or "picamera2가 없습니다" in msg):
            if "picamera2가 없습니다" in msg and messagebox.askyesno(
                    "Pi 패키지", "Pi에 카메라 패키지(picamera2)가 없습니다. 새 창에서 설치할까요?\n"
                    "(Pi가 인터넷에 연결돼 있어야 하고, sudo 비밀번호를 물으면 그 창에서 입력합니다.)"):
                self.do_setup_pi()
            if "capture.py가 없습니다" in msg and messagebox.askyesno("촬영 프로그램", "Pi에 capture.py가 없습니다. 지금 보낼까요?"):
                self.do_push()
        elif code == "ok" and ip and ip != host:
            self.log(f"  참고: '{host}' 대신 IP {ip}를 쓰면 더 확실합니다.")

    def do_setup_pi(self):
        a = self.conn("Pi 패키지 설치")
        if a is None:
            return
        try:
            open_terminal([sys.executable, FETCH, "setup-pi"] + a + ["--pause"])
        except OSError as e:
            messagebox.showerror("Pi 패키지 설치", str(e))
            return
        self.set_conn("새 창에서 Pi 패키지를 설치합니다. 끝나면 '연결 확인'을 다시 누르세요.", "dark orange")

    def do_push(self):
        a = self.conn("프로그램 보내기")
        if a is None:
            return

        def done(rc):
            if rc == 0:
                self.set_conn("촬영 프로그램(capture.py)을 Pi로 보냈습니다.", "dark green")

        self.run_proc("capture.py 보내는 중…", [sys.executable, FETCH, "push"] + a, done)

    def new_session(self):
        self.cur_session = None
        self.cur_label.configure(text="현재 세션: 없음 (배경을 찍으면 새로 만듦)", foreground="gray")

    def shoot_values(self):
        """촬영 칸 값 확인. 잘못됐으면 None."""
        v = {k: var.get().strip() for k, var in self.sh.items()}
        try:
            e, n = int(float(v["exposure"])), int(v["frames"])
            nums = {k: (float(v[k]) if v[k] else None) for k in ("wavelength", "z1", "z2", "led")}
        except ValueError:
            messagebox.showwarning("촬영", "노출·장 수·파장·거리·전류 칸에는 숫자를 넣으세요.")
            return None
        if not (100 <= e <= 10_000_000) or not (1 <= n <= 50):
            messagebox.showwarning("촬영", "노출은 100–10000000 μs, 장 수는 1–50 사이로 넣으세요.")
            return None
        name = F.re.sub(r"[^\w\-]", "_", v["name"])[:40] if v["name"] else ""
        self.settings["shoot"] = {k: var.get() for k, var in self.sh.items()}
        save_settings(self.settings)
        return e, n, name, nums, v["note"]

    def do_shoot(self, part):
        a = self.conn("촬영")
        if a is None:
            return
        vals = self.shoot_values()
        if vals is None:
            return
        e, n, name, nums, note = vals
        cmd = [sys.executable, FETCH, "--dest", DATA, "shoot"] + a + ["--part", part, "-e", str(e), "-n", str(n)]
        if part == "sample":
            if self.cur_session:
                cmd += ["--session", self.cur_session]
            elif not messagebox.askyesno("시료 찍기", "이번 세션의 배경을 아직 찍지 않았습니다.\n"
                                         "배경 없이 시료만 새 세션으로 찍을까요?\n"
                                         "(복원은 되지만, 먼지·조명 무늬가 남습니다. 나중에 같은 자리에서 배경을 찍어도 됩니다.)"):
                return
        if part != "check" and not (part == "sample" and self.cur_session):
            cmd += ["--name", name or part]
        if part != "check":
            for k, opt in (("wavelength", "--wavelength"), ("z1", "--z1"), ("z2", "--z2"), ("led", "--led-current")):
                if nums[k] is not None:
                    cmd += [opt, f"{nums[k]:g}"]
            if note:
                cmd += ["--note", note]

        def done(rc):
            if rc != 0:
                self.set_conn("촬영 실패: 아래 기록을 보세요. 연결 문제면 '연결 확인'을 누르세요.", "red")
                return
            if part == "check":
                hint = next((ln for ln in self.proc_lines if "노출 약" in ln), None)
                if hint:
                    m = F.re.search(r"노출 약 (\d+)", hint)
                    if m and messagebox.askyesno("노출", f"가장 밝은 색을 약 40 %로 맞추려면 노출 약 {m.group(1)} μs입니다.\n"
                                                 "노출 칸을 이 값으로 바꿀까요?"):
                        self.sh["exposure"].set(m.group(1))
                return
            sess = next((ln.split("=", 1)[1] for ln in reversed(self.proc_lines) if ln.startswith("SESSION=")), None)
            self.refresh_sessions()
            if not sess:
                return
            if part == "background":
                self.cur_session = sess
                self.cur_label.configure(text=f"현재 세션: {sess}  (배경 완료 → 시료를 넣고 ②)", foreground="dark green")
                self.status.configure(text="배경 완료. 시료를 넣고 ② 시료 찍기")
            else:
                self.cur_label.configure(text=f"현재 세션: {sess}  (시료 완료)", foreground="dark green")
                self.tabs.select(self.tab_recon)
                self.auto_preview = any(p.name == sess for p in self.sessions)
                self.select_name(sess)

        text = {"check": "Pi에서 노출 확인 중…", "background": "배경 촬영·가져오는 중…",
                "sample": "시료 촬영·가져오는 중…"}[part]
        self.run_proc(text, cmd, done)

    def do_setup_key(self):
        host = self.host.get().strip()
        if not host:
            messagebox.showwarning("SSH 키 등록", "Pi 호스트(예: hostname.local 또는 IP)를 넣으세요.")
            return
        cmd = [sys.executable, FETCH, "setup-key", "--host", host, "--pause"]
        if self.user.get().strip():
            cmd += ["--user", self.user.get().strip()]
        if self.port.get().strip().isdigit():
            cmd += ["--port", self.port.get().strip()]
        try:
            open_terminal(cmd)
        except OSError as e:
            messagebox.showerror("SSH 키 등록", str(e))
            return
        self.log("새 터미널 창에서 SSH 키를 등록합니다. 그 창에서 Pi 비밀번호를 입력한 뒤 '연결 확인'을 누르세요.")
        self.set_conn("새 창에서 Pi 비밀번호를 입력한 뒤 '연결 확인'을 누르세요.", "dark orange")

    def do_fetch(self):
        a = self.conn("가져오기")
        if a is None:
            return
        cmd = [sys.executable, FETCH, "--dest", DATA, "net"] + a + ["--batch"]
        if self.compress.get():
            cmd.append("--compress")
        if self.lan_all.get():
            cmd.append("--all")
        self.settings.update(compress=self.compress.get())
        save_settings(self.settings)
        before = {p.name for p in self.list_data()}

        def done(rc):
            self.refresh_sessions()
            new = sorted({p.name for p in self.list_data()} - before)
            if rc == 0:
                self.status.configure(text=f"가져오기 끝 (새 세션 {len(new)}개)")
            if new:
                self.tabs.select(self.tab_recon)
                self.select_name(new[-1])

        self.run_proc("가져오는 중…", cmd, done)

    # ------------------------------------------------------------ 2. 세션

    @staticmethod
    def list_data():
        if not DATA.is_dir():
            return []
        return [d for d in DATA.iterdir() if d.is_dir() and (d / "metadata.json").exists()]

    @staticmethod
    def is_result_only(p):
        """원본 데이터 없이 복원 결과(reconstruction.json)만 있는 폴더."""
        return not (p / "metadata.json").exists() and (p / "reconstruction.json").exists()

    def results_dir(self, s):
        return s if self.is_result_only(s) else RESULTS / s.name

    def list_results_only(self, data_names):
        """results/ 안에서 data/에 원본이 없는 이전 결과."""
        if not RESULTS.is_dir():
            return []
        return [d for d in RESULTS.iterdir()
                if d.is_dir() and (d / "reconstruction.json").exists() and d.name not in data_names]

    # ------------------------------------------------------------ 작업 폴더 (data/, results/)

    def show_work(self):
        self.work_label.configure(text=f"작업 폴더: {WORK}\n(data/ 촬영 원본, results/ 복원 결과)")

    def set_work(self, path, save=True):
        global WORK, DATA, RESULTS
        WORK, DATA, RESULTS = path, path / "data", path / "results"
        if save:
            self.settings["work_dir"] = str(path)
            save_settings(self.settings)

    def choose_work(self):
        d = filedialog.askdirectory(title="작업 폴더 (data/와 results/가 있거나 만들 폴더)", initialdir=str(WORK))
        if not d:
            return
        p = Path(d)
        if p.name in ("data", "results") and not (p / "data").is_dir():
            p = p.parent          # data/나 results/ 자체를 골랐으면 그 위
        if not (p / "data").is_dir() and not messagebox.askyesno(
                "작업 폴더", f"{p}에 data/ 폴더가 없습니다.\n여기를 작업 폴더로 쓸까요? (촬영하면 data/, 복원하면 results/가 생깁니다)"):
            return
        self.set_work(p)
        self.extra = []
        self.show_work()
        self.refresh_sessions()
        self.blank("세션을 고르세요")

    @property
    def session(self):
        sel = self.lst.curselection()
        return self.sessions[sel[0]] if sel else None

    def refresh_sessions(self):
        cur = self.session
        data = self.list_data()
        res_only = self.list_results_only({p.name for p in data})
        found = sorted(data + res_only, key=lambda p: p.name, reverse=True)
        self.sessions = list(dict.fromkeys(found + self.extra))
        self.lst.delete(0, tk.END)
        for p in self.sessions:
            tag = "  (결과만)" if self.is_result_only(p) else ""
            where = "" if p.parent in (DATA, RESULTS) else f"  ({p.parent})"
            self.lst.insert(tk.END, p.name + tag + where)
        if cur in self.sessions:
            i = self.sessions.index(cur)
            self.lst.selection_set(i)
            self.lst.see(i)

    def select_name(self, name):
        for i, p in enumerate(self.sessions):
            if p.name == name:
                self.lst.selection_clear(0, tk.END)
                self.lst.selection_set(i)
                self.lst.see(i)
                self.on_select()
                return

    def add_folder(self):
        d = filedialog.askdirectory(title="세션 폴더(metadata.json) 또는 결과 폴더(reconstruction.json)",
                                    initialdir=str(WORK))
        if not d:
            return
        p = Path(d)
        if not (p / "metadata.json").exists() and not (p / "reconstruction.json").exists():
            messagebox.showwarning("열기", f"{p}에 metadata.json(촬영 세션)도 reconstruction.json(복원 결과)도 없습니다.")
            return
        if p not in self.sessions:
            self.extra.append(p)
        self.refresh_sessions()
        self.select_name(p.name)

    def on_select(self):
        s = self.session
        if s is None:
            return
        if self.is_result_only(s):
            self.rec = None
            self.zscale.configure(state=tk.DISABLED)
            self.info.configure(text=f"저장된 복원 결과만 있습니다 (원본 데이터 없음): {s}\n"
                                     "보기만 할 수 있고 다시 복원할 수는 없습니다.")
            self.show_results(s)
            return
        try:
            meta = json.loads((s / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            self.info.configure(text=f"metadata.json을 읽지 못함: {e}")
            return
        led, geo, req = meta.get("led", {}), meta.get("geometry_mm", {}), meta.get("requested", {})
        wl, z1, z2 = led.get("wavelength_nm"), geo.get("z1_source_to_sample"), geo.get("z2_sample_to_sensor")
        self.wl.set("" if wl is None else f"{wl:g}")
        self.z1.set("" if z1 is None else f"{z1:g}")
        self.z2.set("" if z2 is None else f"{z2:g}")
        self.sample.set("")
        lines = [f"{meta.get('mode', '?')} · 파장 {fmt(wl, ' nm')} · z₁ {fmt(z1, ' mm')} · z₂ {fmt(z2, ' mm')}"]
        if req.get("exposure_us") is not None:
            cur = led.get("current_mA_measured", led.get("current_ma"))
            up = led.get("pi_uptime_s")
            warm = f" (켜진 지 {up // 60}분)" if led.get("control") == "always_on" and up is not None else ""
            lines.append(f"노출 {req.get('exposure_us')} μs · 게인 {req.get('analogue_gain', '?')} · "
                         f"LED {fmt(cur, ' mA')}{warm}")
        if meta.get("simulated"):
            lines.append("시뮬레이션 데이터 (정답과 비교 결과가 기록에 나옴)")
        if meta.get("note"):
            lines.append(f"메모: {meta['note']}")
        for w in meta.get("warnings", []):
            lines.append(f"[경고] {w}")
        if (self.results_dir(s) / "reconstruction.json").exists():
            lines.append(f"저장된 결과 있음: results/{s.name}")
        self.info.configure(text="\n".join(lines))
        self.rec = None
        self.zscale.configure(state=tk.DISABLED)
        if (self.results_dir(s) / "reconstruction.json").exists():
            self.show_results(self.results_dir(s))
        else:
            self.blank("불러오는 중…")
            if not self.do_load():
                self.src_label.configure(text="다른 작업 중: 끝난 뒤 미리보기를 누르세요")

    def pick_sample(self):
        s = self.session
        f = filedialog.askopenfilename(title="시료 영상 (.npy)", initialdir=str(s) if s else str(DATA),
                                       filetypes=[("NumPy RAW", "*.npy"), ("모든 파일", "*")])
        if f:
            self.sample.set(f)

    # ------------------------------------------------------------ 3. 복원

    def recon_args(self, full):
        """화면 값을 reconstruct.py 명령줄 인자로 바꾼다 (미리보기와 전체 복원이 같은 인자를 쓴다)."""
        s = self.session
        if s is None:
            messagebox.showwarning("복원", "세션을 먼저 고르세요.")
            return None
        if self.is_result_only(s):
            messagebox.showinfo("복원", "이 항목은 저장된 결과만 있고 원본 촬영 데이터가 없어 다시 복원할 수 없습니다.")
            return None
        a = [str(s)]

        def num(var, name, cast=float):
            v = var.get().strip()
            try:
                return cast(v) if v else None
            except ValueError:
                raise ValueError(f"'{name}' 칸의 값 '{v}'이(가) 숫자가 아닙니다.") from None

        try:
            vals = {}
            for opt, var, name in (("--wavelength", self.wl, "파장"), ("--z1", self.z1, "z₁ 광원–시료"),
                                   ("--z2", self.z2, "z₂ 시료–센서")):
                vals[opt] = num(var, name)
                if vals[opt] is not None:
                    a += [opt, f"{vals[opt]:g}"]
            if self.sample.get().strip():
                a += ["--sample", self.sample.get().strip()]
            a += ["--channel", self.channel.get()]
            if self.plane.get():
                a.append("--plane-wave")
            if self.fmode.get() == "manual":
                fz = num(self.fz, "직접 z₂")
                if fz is None:
                    raise ValueError("초점을 '직접'으로 골랐는데 z₂ 칸이 비어 있습니다.")
                a += ["--focus", f"{fz:g}"]
            zmin, zmax = num(self.zmin, "탐색 범위 왼쪽"), num(self.zmax, "탐색 범위 오른쪽")
            if zmin is not None or zmax is not None:
                # 한 칸만 넣었으면 다른 쪽은 기본값(z₂ ± 50 %, z₂를 모르면 0.3–10 mm)으로 채운다
                z2 = vals["--z2"]
                if zmin is None:
                    zmin = 0.5 * z2 if z2 else 0.3
                if zmax is None:
                    zmax = 1.5 * z2 if z2 else 10.0
                if not 0 < zmin < zmax:
                    raise ValueError(f"탐색 범위가 이상합니다: {zmin:g} ~ {zmax:g} mm (왼쪽 < 오른쪽, 0보다 커야 함).")
                a += ["--zrange", f"{zmin:g}", f"{zmax:g}"]
            it = num(self.iters, "공액상 반복", int) or 0
        except ValueError as e:
            messagebox.showwarning("복원", f"{e}\n(빈칸으로 두면 기본값을 씁니다.)")
            return None
        if it:
            a += ["--iterations", str(it)]
        if full and self.stack.get():
            a += ["--stack", "11"]
        return a

    def parse(self, a):
        return R.build_parser().parse_args(a)

    def ensure_prep(self, args):
        key = (args.session, args.sample, args.wavelength, args.z1, args.z2, args.channel, args.plane_wave)
        if key != self.prep_key:
            self.prep = R.prepare(args)
            self.prep_key = key
            self.side = {}
        return self.prep

    def side_prep(self, args, channel):
        """채널만 바꾼 준비 결과 (한 번 만들면 보관)."""
        if channel not in self.side:
            self.side[channel] = R.prepare_channel(args, channel)
        return self.side[channel]

    def do_load(self):
        a = self.recon_args(False)
        if a is None:
            return False
        args = self.parse(a)
        return self.run_job("load", "홀로그램 불러오는 중…", self.ensure_prep, args)

    def after_load(self, P):
        self.view = {"holo": (P.holo, P.dx), "amp": None, "phase": None, "focus": None,
                     "title": f"{P.name}  {P.wl_nm:g} nm  ch {P.channel}"}
        self.src_label.configure(text=f"정규화 홀로그램 (센서 전체 {P.holo.shape[1]}×{P.holo.shape[0]})")
        self.mode.set("holo")
        self.img_state = None
        self.draw()
        if self.auto_preview:
            self.auto_preview = False
            self.root.after(50, self.do_preview)

    def do_preview(self):
        a = self.recon_args(False)
        if a is None:
            return
        args = self.parse(a)
        size = int(self.psize.get())
        auto = args.focus is None

        def job():
            P = self.ensure_prep(args)
            h, w = P.holo.shape
            n = min(size, h, w) // 2 * 2
            y0, x0 = (h - n) // 2, (w - n) // 2
            crop = P.holo[y0:y0 + n, x0:x0 + n]
            zmin, zmax = R.focus_range(args, P)
            focus = None
            alt = R.other_channel(P)
            if auto:
                # 모든 픽셀이면 초점은 가장 밝은 한 색으로 찾는다 (같은 물리 영역)
                PF = self.side_prep(args, alt) if P.channel == "all" and alt else P
                nf = int(n * P.dx / PF.dx) // 2 * 2
                R.log(f"자동 초점: z₂ {zmin:.3f}–{zmax:.3f} mm, 가운데 {nf} 픽셀"
                      + (f" ({PF.channel} 픽셀로 찾음)" if PF is not P else ""))
                best, coarse, fine = R.autofocus(PF.holo, PF.dx, P.wl, P.z1_fixed, P.L, zmin, zmax,
                                                 args.steps, args.metric, nf, args.pad)
                focus = (coarse, fine, best)
                R.log(f"  가장 선명한 z₂ = {best:.3f} mm")
            else:
                best = args.focus
            rec = R.Reconstructor(crop, P.dx, P.wl, P.z1_fixed, P.L, args.pad)
            U, M, dxo = rec.field(best, args.iterations)
            # 설명용: 구조가 뚜렷한 영역과 여러 z₂에서 본 그 영역 (초점 변화 보기)
            amp = np.abs(U)
            roi = FG.pick_roi(amp, min(400, n // 2 * 2))
            zr = (min(zmin, best), max(zmax, best))
            frames = FG.roi_frames(rec.field, FG.focus_zs(best, zr), (roi[0], roi[1]), roi[2])
            # 채널 비교: 같은 물리 영역을 반대쪽 채널로도 복원
            chan = None
            if alt:
                PA = self.side_prep(args, alt)
                roi_phys = ((y0 + roi[0]) * P.dx, (x0 + roi[1]) * P.dx, roi[2] * P.dx)
                a2, d2, arec, aloc, an = R.region_amp(PA, roi_phys, best, args.iterations, args.pad, True)
                chan = dict(main=R.channel_name(P.channel), alt=R.channel_name(alt), amp=a2, dxo=d2,
                            rec=arec, loc=aloc, n=an, z=best)
            return dict(P=P, rec=rec, iters=args.iterations, crop=crop, n=n, U=U, M=M, dxo=dxo,
                        z=best, zr=zr, focus=focus, off=(y0, x0), roi=roi, frames=frames, chan=chan)

        self.run_job("preview", "미리보기 계산 중…", job)

    def after_preview(self, r):
        P = r["P"]
        self.rec, self.rec_iter = r["rec"], r["iters"]
        self.view = {"holo": (r["crop"], P.dx), "focus": r["focus"],
                     "title": f"{P.name}  {P.wl_nm:g} nm  ch {P.channel}",
                     "explain": dict(P=P, off=r["off"], roi=r["roi"], frames=r["frames"], best=r["z"]),
                     "chan": r["chan"]}
        self.set_field(r["U"], r["M"], r["dxo"], r["z"])
        self.src_label.configure(text=f"미리보기: 가운데 {r['n']}×{r['n']} 픽셀"
                                 + (f", 반복 {r['iters']}회" if r["iters"] else ""))
        self.slider_lock = True
        self.zscale.configure(state=tk.NORMAL, from_=round(r["zr"][0], 3), to=round(r["zr"][1], 3))
        self.zscale.set(round(r["z"], 3))
        self.slider_lock = False
        self.want_z = self.shown_z = r["z"]
        if self.mode.get() == "holo":
            self.mode.set("amp")
        self.img_state = None
        self.draw()

    def set_field(self, U, M, dxo, z):
        self.view["amp"] = (np.abs(U).astype(np.float32), dxo)
        self.view["phase"] = (np.angle(U).astype(np.float32), dxo)
        self.view["z"], self.view["M"] = z, M
        self.zlabel.configure(text=f"z₂ = {z:.3f} mm · M = {M:.4f} · 시료면 픽셀 {dxo:.3f} μm")

    def on_slider(self, val):
        z = float(val)
        # Tk는 값을 코드로 바꿀 때도 나중에 command를 부른다: 이미 보이는 z면 무시
        if self.slider_lock or self.rec is None or (self.shown_z is not None and abs(z - self.shown_z) < 5e-4):
            return
        self.fmode.set("manual")
        self.fz.set(f"{z:.3f}")
        self.want_z = z
        self.root.after(120, self.maybe_refocus)

    def maybe_refocus(self):
        if self.busy or self.rec is None or self.want_z is None or self.want_z == self.shown_z:
            return
        z = self.want_z
        rec, it = self.rec, self.rec_iter
        ch = self.view.get("chan") if self.mode.get() == "chan" else None

        def job():
            U, M, dxo = rec.field(z, it)
            if ch:                         # 채널 비교를 보고 있으면 반대쪽도 같은 z₂로
                Ua, _, da = ch["rec"].field(z, it)
                (ly, lx), n = ch["loc"], ch["n"]
                ch["amp"], ch["dxo"], ch["z"] = np.abs(Ua[ly:ly + n, lx:lx + n]).astype(np.float32), da, z
            return U, M, dxo, z

        self.run_job("refocus", f"z₂ = {z:.3f} mm 계산 중…", job)

    def after_refocus(self, r):
        U, M, dxo, z = r
        self.shown_z = z
        self.set_field(U, M, dxo, z)
        if self.mode.get() in ("holo", "focus"):
            self.mode.set("amp")
        self.draw()

    def do_full(self):
        a = self.recon_args(True)
        if a is None:
            return
        name = Path(a[0]).name
        if self.sample.get().strip():
            self.log("[알림] 시료 파일을 따로 골라도 결과 폴더는 results/<세션 이름>입니다. 덮어쓰지 않으려면 결과 폴더 이름을 바꿔 두세요.")

        def done(rc):
            if rc == 0:
                self.status.configure(text=f"저장: results/{name}")
                self.show_results(RESULTS / name)

        self.run_proc("전체 복원 중… (전체 센서는 수십 초, 메모리 수 GB)",
                      [sys.executable, RECON] + a + ["--out", RESULTS / name], done)

    def do_stop(self):
        if self.proc:
            self.proc.terminate()
            self.log("[중지 요청]")

    def open_results(self):
        s = self.session
        d = self.results_dir(s) if s else RESULTS
        open_path(d if d.exists() else RESULTS if RESULTS.exists() else WORK)

    def open_gif(self):
        s = self.session
        g = self.results_dir(s) / "refocus.gif" if s else None
        if g and g.exists():
            open_path(g)
        else:
            messagebox.showinfo("리포커싱 동영상", "이 세션은 아직 GIF가 없습니다. '전체 복원·저장'을 하면 만들어집니다.")

    def show_results(self, out):
        """결과 폴더(results/<이름>/ 등)의 PNG와 reconstruction.json을 읽어 띄운다."""
        from PIL import Image
        out = Path(out)
        name = out.name
        try:
            info = json.loads((out / "reconstruction.json").read_text(encoding="utf-8"))
            amp = np.asarray(Image.open(out / "amplitude.png"), np.float32) / 255
            ph = np.asarray(Image.open(out / "phase.png"), np.float32) / 255 * 2 * np.pi - np.pi
            holo = np.asarray(Image.open(out / "hologram.png"), np.float32) / 255
        except (OSError, ValueError, KeyError) as e:
            self.log(f"[오류] 결과를 읽지 못했습니다: {e}")
            return
        focus = None
        csv_path = out / "focus_curve.csv"
        if csv_path.exists():
            rows = [ln.split(",") for ln in csv_path.read_text().splitlines()[1:] if ln.strip()]
            c = [(float(z), float(s)) for z, s, p in rows if p == "coarse"]
            f = [(float(z), float(s)) for z, s, p in rows if p == "fine"]
            focus = (tuple(np.array(v) for v in zip(*c)), tuple(np.array(v) for v in zip(*f)), info["z2_best_mm"])
        self.view = {"holo": (holo, info["hologram_pixel_um"]), "amp": (amp, info["object_pixel_um"]),
                     "phase": (ph, info["object_pixel_um"]), "focus": focus,
                     "z": info["z2_best_mm"], "M": info["magnification"],
                     "title": f"{name}  {info['wavelength_nm']:g} nm  ch {info['channel']}",
                     "png": {k: out / f for k, f in EXPLAIN_PNG.items() if (out / f).exists()}}
        it = info.get("iterations") or 0
        self.src_label.configure(text=f"저장된 결과: results/{name} ({info.get('created', '')}"
                                 + (f", 반복 {it}회" if it else "") + ")")
        self.zlabel.configure(text=f"z₂ = {info['z2_best_mm']:.3f} mm · M = {info['magnification']:.4f} · "
                              f"시료면 픽셀 {info['object_pixel_um']:.3f} μm")
        if self.mode.get() == "holo":
            self.mode.set("amp")
        self.img_state = None
        self.draw()

    # ------------------------------------------------------------ 그리기

    def blank(self, text):
        self.view = {}
        self.fig.clear()
        self.img_state = None
        self.canvas.draw_idle()
        self.src_label.configure(text=text)

    def draw_explain(self, mode):
        """처리 단계 / 전·후 / 초점 변화. 미리보기면 그 자리에서 그리고, 저장된 결과면 PNG를 띄운다."""
        v = self.view
        self.img_state = None
        ex = v.get("explain")
        amp = v.get("amp")
        if mode == "camera":
            self.draw_camera()
            return
        if ex and amp is not None:
            P, (oy, ox), roi = ex["P"], ex["off"], ex["roi"]
            holo = v["holo"][0]
            if mode == "steps":
                FG.draw_steps(self.fig, P.raw, P.order, P.channel, P.chan, holo, amp[0], P.pixel, P.dx, amp[1],
                              v.get("z", ex["best"]), v.get("title", ""), roi, offset=(oy, ox))
            elif mode == "compare":
                FG.draw_compare(self.fig, holo, amp[0], P.dx, amp[1], roi, v.get("z", ex["best"]), v.get("title", ""))
            elif mode == "chan":
                ch = v.get("chan")
                if not ch:
                    self.fig.clear()
                    ax = self.fig.add_subplot(111)
                    ax.text(0.5, 0.5, "Bayer RAW가 아니라 채널 비교를 할 수 없습니다", ha="center", va="center",
                            transform=ax.transAxes)
                    ax.set_axis_off()
                else:
                    zc = v.get("z", ex["best"])
                    if abs(ch.get("z", zc) - zc) > 1e-6:      # 다른 보기에서 z₂를 바꿨으면 반대쪽도 맞춘다
                        Ua, _, da = ch["rec"].field(zc, self.rec_iter)
                        (ly, lx), nn = ch["loc"], ch["n"]
                        ch["amp"], ch["dxo"], ch["z"] = np.abs(Ua[ly:ly + nn, lx:lx + nn]).astype(np.float32), da, zc
                    y0, x0, n = roi
                    a1 = amp[0][y0:y0 + n, x0:x0 + n]
                    single_first = P.channel != "all"     # 점은 한 색 영상에서 찾는다
                    pair = [(a1, amp[1]), (ch["amp"], ch["dxo"])]
                    ms, _ = MT.compare(pair if single_first else pair[::-1])
                    ms = ms if single_first else ms[::-1]
                    if self.rec_iter:
                        for m in ms:
                            m["noise"] = None
                    FG.draw_channels(self.fig, [(ch["main"] + " (지금 설정)", a1, amp[1], ms[0]),
                                                (ch["alt"], ch["amp"], ch["dxo"], ms[1])],
                                     v.get("z", ex["best"]), v.get("title", ""))
            else:
                curve = None if not v.get("focus") else (v["focus"][0], v["focus"][1])
                FG.draw_focus(self.fig, ex["frames"], ex["best"], curve, title=v.get("title", ""))
        elif v.get("png", {}).get(mode):
            from PIL import Image
            self.fig.clear()
            ax = self.fig.add_axes([0, 0, 1, 1])
            ax.imshow(np.asarray(Image.open(v["png"][mode])))
            ax.set_axis_off()
        else:
            self.fig.clear()
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "미리보기를 누르거나, 전체 복원·저장을 하면 나옵니다", ha="center", va="center",
                    transform=ax.transAxes)
            ax.set_axis_off()
        self.canvas.draw_idle()

    def draw_camera(self):
        """카메라 원본(배경·시료 RAW를 색 그대로). 저장된 camera_raw.png가 있으면 그것, 없으면 세션 RAW에서 바로."""
        v, s = self.view, self.session
        self.fig.clear()
        png = v.get("png", {}).get("camera")
        if png:
            from PIL import Image
            ax = self.fig.add_axes([0, 0, 1, 1])
            ax.imshow(np.asarray(Image.open(png)))
            ax.set_axis_off()
        elif s is not None and not self.is_result_only(s):
            try:
                meta = json.loads((s / "metadata.json").read_text(encoding="utf-8"))
                order, parts = meta["raw"]["bayer_order"], meta["parts"]
                names = [p for p in ("background", "sample") if p in parts]
                rgbs = [FG.bayer_rgb(np.load(s / parts[p]["file"]), order, parts[p].get("black_level_16bit", 4096.0))
                        for p in names]
                lab = {"background": "배경 (시료 없음)", "sample": "시료"}
                FG.draw_camera(self.fig, [(lab[p], im) for p, im in zip(names, FG.rgb8(rgbs))],
                               2 * float(meta.get("pixel_pitch_um", 1.12)), f"카메라 원본  {s.name}",
                               "RAW를 색 보정 없이 2×2로 합친 영상 (표시용 감마 2.2). 전체 복원·저장 때 camera_raw.png로도 저장")
            except (OSError, KeyError, ValueError) as e:
                ax = self.fig.add_subplot(111)
                ax.text(0.5, 0.5, f"카메라 원본을 읽지 못했습니다: {e}", ha="center", va="center", transform=ax.transAxes)
                ax.set_axis_off()
        else:
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "원본 촬영 데이터가 없습니다", ha="center", va="center", transform=ax.transAxes)
            ax.set_axis_off()
        self.canvas.draw_idle()

    def draw(self):
        mode = self.mode.get()
        v = self.view
        if not v:
            return
        if mode in EXPLAIN:
            self.draw_explain(mode)
            return
        if mode == "focus":
            self.img_state = None
            self.fig.clear()
            ax = self.fig.add_subplot(111)
            if not v.get("focus"):
                ax.text(0.5, 0.5, "no focus curve (autofocus not used)", ha="center", va="center",
                        transform=ax.transAxes)
                ax.set_axis_off()
            else:
                (cz, cs), (fz, fs), best = v["focus"]
                ax.plot(cz, cs, "o-", ms=3, label="coarse")
                ax.plot(fz, fs, ".-", ms=3, label="fine")
                ax.axvline(best, color="r", ls="--", lw=1, label=f"best z2 = {best:.3f} mm")
                if v.get("z") is not None and abs(v["z"] - best) > 1e-6:
                    ax.axvline(v["z"], color="gray", ls=":", lw=1, label=f"shown z2 = {v['z']:.3f} mm")
                ax.set_xlabel("z2 (sample-sensor, mm)")
                ax.set_ylabel("sharpness (ToG)")
                ax.legend(fontsize=8)
            self.canvas.draw_idle()
            return
        item = v.get(mode)
        if item is None:
            self.img_state = None
            self.fig.clear()
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "press Preview (미리보기)", ha="center", va="center", transform=ax.transAxes)
            ax.set_axis_off()
            self.canvas.draw_idle()
            return
        arr, dx = item
        h, w = arr.shape
        ext = (0, w * dx, h * dx, 0)
        if mode == "phase":
            # 약한 위상 물체가 보이도록 0을 가운데 두고 데이터 범위에 맞춘다 (최대 ±π)
            lim = float(np.percentile(np.abs(arr[::4, ::4]), 99.5))
            lim = min(max(lim, 0.1), np.pi)
            cmap, vmin, vmax, lab = "RdBu_r", -lim, lim, "rad"
        else:
            sub = arr[::4, ::4]
            vmin, vmax = (float(x) for x in np.percentile(sub, [0.5, 99.5]))
            cmap, lab = "gray", None
        name = {"holo": "Hologram (sensor plane)", "amp": "Amplitude", "phase": "Phase"}[mode]
        title = f"{name}   {v.get('title', '')}"
        if mode != "holo" and v.get("z") is not None:
            title += f"   z2 = {v['z']:.3f} mm"
        state = (mode, arr.shape, round(dx, 6))
        if self.img_state and self.img_state[0] == state:
            _, ax, im = self.img_state
            im.set_data(arr)
            im.set_clim(vmin, vmax)
            ax.set_title(title, fontsize=9)
        else:
            self.fig.clear()
            ax = self.fig.add_subplot(111)
            im = ax.imshow(arr, cmap=cmap, vmin=vmin, vmax=vmax, extent=ext, interpolation="nearest")
            ax.set_xlabel("x (µm)")
            ax.set_ylabel("y (µm)")
            ax.set_title(title, fontsize=9)
            cb = self.fig.colorbar(im, ax=ax, fraction=0.035, pad=0.01)
            if lab:
                cb.set_label(lab)
            self.fig.tight_layout()
            self.img_state = (state, ax, im)
        self.canvas.draw_idle()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
