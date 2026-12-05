# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""BC 명령 창 공통 부품 — BC_TOOL 표준(작업표시줄 아이콘·AppID), 어두운 색, 설정 입력 폼.

창마다 AppUserModelID를 다르게 해 작업표시줄에서 섞이지 않게 한다.
"""

import base64
import ctypes
import logging
import os
import tkinter as tk
from tkinter import ttk, messagebox

from .icon_b64 import ICON_B64
from .paths import DATA, LOGS
from . import settings as S

VERSION_NUM = "1.0.0"  # 패키지 버전(install.py의 플러그인 AppVersion과 같게)
VERSION = "BC v" + VERSION_NUM

BG = "#1E1F22"
PANEL = "#25262A"
HEAD = "#313338"
FG = "#E8EAED"
ACCENT = "#F2C94C"
STATUS = "#A8C7FA"
ENTRY = "#2B2D30"
FONT = ("맑은 고딕", 9)
FONT_B = ("맑은 고딕", 9, "bold")


def setup_logging(name: str):
    logging.basicConfig(filename=os.path.join(LOGS, name + ".log"), level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s", encoding="utf-8")


def app_id(name: str):
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BC.%s.%s" % (name, VERSION_NUM))
    except Exception:
        pass


def apply_icon(win):
    """제목표시줄·작업표시줄 아이콘(다중 해상도 .ico에서 크기별로 골라 Win32로 직접 붙인다).
    Tk는 창이 다시 뜰 때(처음 표시·최소화 후 복원·숨김 후 표시) 자기 아이콘을 다시 붙인다. 아무것도 알려 두지 않으면
    기본 깃털, iconbitmap만 알려 두면 작은 그림을 늘린 흐린 아이콘이 되므로, 창이 뜰 때마다 크기별 아이콘을 다시 붙인다."""
    try:
        # PC별 폴더에 한 번만 쓰고 다시 쓴다(창마다 %TEMP%에 쌓이지 않게 —)
        path = os.path.join(DATA, "bc_icon.ico")
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(base64.b64decode(ICON_B64))
        try:  # Tk가 다시 붙일 아이콘도 크기별 그림으로 — 작은 그림을 늘린 흐린 아이콘이 되지 않게
            from PIL import Image, ImageTk
            ico = Image.open(path)
            photos = []
            for size in sorted(ico.info.get("sizes", {(32, 32)}), reverse=True):
                ico.size = size
                photos.append(ImageTk.PhotoImage(ico.convert("RGBA"), master=win))
            win.iconphoto(True, *photos)
            win._bc_photos = photos
        except Exception as e:  # noqa: BLE001 — 그림을 못 만들면 .ico 그대로(작업표시줄에서는 흐릴 수 있음)
            logging.warning("아이콘 그림 만들기 실패: %s", e)
            win.iconbitmap(default=path)
        u = ctypes.windll.user32
        hs = u.LoadImageW(0, path, 1, u.GetSystemMetrics(49), u.GetSystemMetrics(50), 0x10)
        hl = u.LoadImageW(0, path, 1, u.GetSystemMetrics(11), u.GetSystemMetrics(12), 0x10)
        win._bc_icons = (hs, hl)  # 핸들을 창이 살아 있는 동안 쥐고 있는다

        def put(_event=None):
            hwnd = u.GetParent(win.winfo_id()) or win.winfo_id()
            if hs:
                u.SendMessageW(hwnd, 0x0080, 0, hs)
            if hl:
                u.SendMessageW(hwnd, 0x0080, 1, hl)

        def on_map(event):
            if event.widget is win:
                win.after_idle(put)  # Tk가 자기 아이콘을 붙인 다음에

        win.update_idletasks()
        put()
        win.bind("<Map>", on_map, add="+")
    except Exception as e:
        logging.warning("아이콘 적용 실패: %s", e)


def styles(win):
    st = ttk.Style(win)
    st.theme_use("clam")
    st.configure("TCombobox", fieldbackground=ENTRY, background="#383A3E", foreground="#FFFFFF", arrowcolor=FG,
                 selectbackground=ENTRY, selectforeground="#FFFFFF")
    # clam 테마는 읽기 전용(state="readonly") 드롭다운의 바탕을 밝게 바꿔 흰 글씨가 안 보인다 — 상태별로 다시 정한다
    st.map("TCombobox",
           fieldbackground=[("readonly", ENTRY), ("disabled", BG)],
           foreground=[("disabled", "#7A7C80"), ("readonly", "#FFFFFF")],
           selectbackground=[("readonly", ENTRY)], selectforeground=[("readonly", "#FFFFFF")],
           background=[("active", "#4A4D52"), ("readonly", "#383A3E")],
           arrowcolor=[("disabled", "#7A7C80"), ("!disabled", FG)])
    # 펼친 목록(Listbox)도 어둡게
    win.option_add("*TCombobox*Listbox.background", ENTRY)
    win.option_add("*TCombobox*Listbox.foreground", "#FFFFFF")
    win.option_add("*TCombobox*Listbox.selectBackground", "#3E5879")
    win.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
    win.option_add("*TCombobox*Listbox.font", FONT)
    st.configure("Vertical.TScrollbar", background="#383A3E", troughcolor=PANEL, bordercolor=PANEL, arrowcolor=FG)
    st.configure("Treeview", background=ENTRY, foreground=FG, fieldbackground=ENTRY, rowheight=24, font=FONT)
    st.configure("Treeview.Heading", background="#383A3E", foreground=ACCENT, font=FONT_B)


class BaseWindow(tk.Tk):
    """명령 창의 틀: 제목, 아이콘, 상태줄."""

    def __init__(self, cmd: str, title: str, size="520x600"):
        app_id("BC_" + cmd)
        super().__init__()
        self.cmd = cmd
        # 버전은 BCHELP 창 제목에만 쓴다(명령 창마다 쓰지 않음)
        self.title("%s  %s - %s" % (cmd, title, VERSION) if cmd == "BCHELP" else "%s  %s" % (cmd, title))
        self.geometry(size)
        self.configure(bg=BG)
        styles(self)
        apply_icon(self)
        self._scroll_areas = []  # form_section 등이 만든 스크롤 영역 — 창이 화면보다 크면 이것만 줄인다
        self.after(120, self._fit_screen)
        self.var_status = tk.StringVar(value="")
        bar = tk.Frame(self, bg="#18191C")
        bar.pack(fill="x", side="bottom")
        tk.Label(bar, textvariable=self.var_status, bg="#18191C", fg=STATUS, font=FONT, anchor="w").pack(
            fill="x", padx=8, pady=4)
        self.attributes("-topmost", True)
        self.after(400, lambda: self.attributes("-topmost", False))

    def _fit_screen(self):
        """창이 작업 영역(작업표시줄 제외)을 벗어나지 않게 한다. 위치가 아래로 밀렸으면 올리고, 그래도 크면
        설정 칸 영역을 스크롤로 줄여 아래 버튼이 늘 보이게 한다."""
        try:
            import ctypes.wintypes as wt
            r = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
            top, bottom = r.top, r.bottom
        except Exception:  # noqa: BLE001
            top, bottom = 0, self.winfo_screenheight() - 48
        frame = 40  # 제목표시줄·테두리
        avail = bottom - top - frame
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        need = self.winfo_reqheight()
        if need > avail and self._scroll_areas:
            area = max(self._scroll_areas, key=lambda a: a.winfo_reqheight())
            area.shrink(need - avail)
        h = min(h, avail)
        y = self.winfo_rooty() - 31  # 제목표시줄 포함 창 위쪽
        if y + h + frame > bottom:
            y = max(top, bottom - h - frame)
        self.geometry("%dx%d+%d+%d" % (w, h, self.winfo_x(), max(top, y)))

    def scroll_area(self, parent):
        """설정 칸처럼 길어질 수 있는 영역. 평소에는 내용 높이 그대로, 창이 화면보다 크면 스크롤된다."""
        a = ScrollArea(parent)
        self._scroll_areas.append(a)
        return a

    def status(self, msg: str):
        self.var_status.set(msg)
        self.update_idletasks()

    def section(self, parent, text):
        hdr = tk.Frame(parent, bg=HEAD)
        hdr.pack(fill="x", pady=(8, 3))
        tk.Label(hdr, text="  " + text, bg=HEAD, fg=ACCENT, font=FONT_B, anchor="w").pack(fill="x", pady=3)

    def error(self, msg):
        logging.error(msg)
        messagebox.showerror(self.cmd, msg, parent=self)

    def in_cad(self, fn, *args, **kw):
        """CAD에서 사람이 고르게 할 때: 창을 내리고 AutoCAD를 앞으로, 끝나면 창을 다시 올린다.
        오류는 창에 보여 주고 None을 돌려준다."""
        from .acad import CadNotReady
        self.iconify()
        try:
            if getattr(self, "acad", None) is not None:
                self.acad.activate()
            return fn(*args, **kw)
        except CadNotReady as e:
            self.error(str(e))
        except Exception as e:  # noqa: BLE001 — 사람이 볼 창이므로 원문을 보인다
            logging.exception("CAD 작업 오류")
            self.error("%s: %s" % (type(e).__name__, e))
        finally:
            self.deiconify()
            self.lift()
        return None

    def form_section(self, parent, title, fields, values):
        self.section(parent, title)
        area = self.scroll_area(parent)
        area.pack(fill="x")
        f = FieldForm(area.inner, fields, values)
        f.pack(fill="x")
        return f


def _text_width(s: str) -> int:
    """드롭다운 폭(문자 수 단위) — 한글 등 넓은 글자는 2칸으로 센다."""
    return sum(2 if ord(ch) > 0x1100 else 1 for ch in str(s))


class ScrollArea(tk.Frame):
    """세로 스크롤 영역. inner에 내용을 넣는다. shrink(n)을 부르기 전에는 내용 높이 그대로 보인다."""

    def __init__(self, parent):
        super().__init__(parent, bg=PANEL)
        self.canvas = tk.Canvas(self, bg=PANEL, highlightthickness=0, bd=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=PANEL)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._fixed = None
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _on_inner(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self._fixed is None:
            self.canvas.configure(height=self.inner.winfo_reqheight())

    def _wheel(self, e):
        if self._fixed is not None:
            self.canvas.yview_scroll(int(-e.delta / 120), "units")

    def shrink(self, by: int):
        self._fixed = max(120, self.inner.winfo_reqheight() - by)
        self.canvas.configure(height=self._fixed)
        self.bar.pack(side="right", fill="y", before=self.canvas)


class FieldForm(tk.Frame):
    """registry 설정 항목으로 입력 폼을 만든다. values()로 형식에 맞춘 값을 돌려준다."""

    def __init__(self, parent, fields, values):
        super().__init__(parent, bg=PANEL)
        self.fields = fields
        self.vars = {}
        for r, (k, label, typ, d, choices) in enumerate(fields):
            v = values.get(k, d)
            if label.startswith("(사용 안 함)"):  # 호환용으로만 남긴 항목 — 값은 그대로 두고 화면에는 내지 않는다
                self.vars[k] = ({"bool": tk.BooleanVar}.get(typ, tk.StringVar)(value=bool(v) if typ == "bool" else str(v)),
                                typ, d)
                continue
            tk.Label(self, text=label, bg=PANEL, fg=FG, font=FONT, anchor="w", wraplength=260, justify="left").grid(
                row=r, column=0, sticky="w", padx=(8, 6), pady=2)
            if typ == "bool":
                var = tk.BooleanVar(value=bool(v))
                tk.Checkbutton(self, variable=var, bg=PANEL, activebackground=PANEL, selectcolor=ENTRY,
                               fg="#FFFFFF", activeforeground="#FFFFFF").grid(  # 체크 표시는 글자색으로 그려진다
                    row=r, column=1, sticky="w")
            elif typ == "choice":
                var = tk.StringVar(value=str(v))
                width = max(16, min(30, max(_text_width(c) for c in choices) + 2)) if choices else 16
                ttk.Combobox(self, textvariable=var, values=[str(c) for c in choices], state="readonly", width=width,
                             font=FONT).grid(row=r, column=1, sticky="w", pady=2)
            else:
                var = tk.StringVar(value=str(v))
                tk.Entry(self, textvariable=var, bg=ENTRY, fg="#FFFFFF", insertbackground="#FFFFFF", width=18,
                         font=FONT, relief="flat").grid(row=r, column=1, sticky="w", pady=2)
            self.vars[k] = (var, typ, d)
        self.columnconfigure(0, weight=1)

    def values(self) -> dict:
        out = {}
        for k, (var, typ, d) in self.vars.items():
            v = var.get()
            try:
                if typ == "bool":
                    out[k] = bool(v)
                elif typ == "int":
                    out[k] = int(float(v))
                elif typ == "real":
                    out[k] = float(v)
                elif typ == "choice":
                    out[k] = type(d)(v) if isinstance(d, (int, float)) and not isinstance(d, bool) else v
                else:
                    out[k] = v
            except ValueError:
                raise ValueError("'%s' 값이 숫자가 아닙니다: %s" % (k, v))
        return out


class SettingsWindow(BaseWindow):
    """LISP 명령의 설정(S) 창. 저장하면 같은 설정 파일을 LISP가 다음 실행 때 읽는다."""

    def __init__(self, cmd: str, info: dict, defaults: dict):
        super().__init__(cmd, info["title"] + " — 설정", size="560x%d" % min(860, 140 + 30 * len(info["fields"])))
        self.body = body = tk.Frame(self, bg=PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=8)
        tk.Label(body, text=info["desc"], bg=PANEL, fg=FG, font=FONT, wraplength=520, justify="left").pack(
            fill="x", padx=8, pady=(6, 2))
        area = self.scroll_area(body)
        area.pack(fill="both", expand=True, pady=4)
        self.form = FieldForm(area.inner, info["fields"], S.load(cmd, defaults))
        self.form.pack(fill="x")
        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=10, pady=(0, 6))
        tk.Button(btns, text="저장", width=10, command=self.save, bg="#3E5879", fg="#FFFFFF", relief="flat").pack(
            side="right", padx=4)
        tk.Button(btns, text="기본값", width=10, command=lambda: self.reset(info, defaults), bg="#383A3E",
                  fg="#FFFFFF", relief="flat").pack(side="right", padx=4)
        self.status("저장한 뒤 AutoCAD에서 %s를 다시 실행하세요." % cmd)

    def save(self):
        try:
            p = S.save(self.cmd, self.form.values())
        except ValueError as e:
            self.error(str(e))
            return
        self.status("저장했습니다: %s" % p)
        self.after(600, self.destroy)

    def reset(self, info, defaults):
        self.form.destroy()
        self.form = FieldForm(self.body, info["fields"], defaults)
        self.form.pack(fill="both", expand=True, pady=4)
