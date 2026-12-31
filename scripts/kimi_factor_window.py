"""本机密钥输入窗口。只有显式确认才发送一批固定的研究提案。"""
import ctypes
import json
import queue
import re
import sys
import threading
import time
import tkinter as tk
import webbrowser
import winreg
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(PROJECT))
    from scripts import kimi_factor_proposal as api
else:
    from . import kimi_factor_proposal as api


def dark_mode():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def amount(record):
    return (f"输入 {record['prompt_tokens']}，输出 {record['completion_tokens']} 个词元。\n"
            f"估算 {record['cost_units']/10_000_000:.5f} 元，以平台账单为准。")


def state():
    if (api.pro_dir() / "result.json").exists():
        return "已收到 13 条提案", amount(api.cached(True)), False
    report = api.pro_dir() / "outcome.json"
    if report.exists():
        record = json.loads(report.read_text("utf8"))
        title = {"length":"输出用完，提案不完整", "usage":"平台未返回完整用量", "format":"提案格式未通过检查",
                 "network":"未收到完整回执", "write":"本地结果未写入"}.get(record.get("status"), "请核对上一次请求")
        return title, amount(record) if "cost_units" in record else "请核对平台账单。不会自动重发。", False
    if not api.valid_date():
        return "当前型号已过复核期", "没有自动改用其他模型。", False
    if not api.can_submit():
        return "已有请求记录", "可能仍在生成。请稍后重新打开，不会重复发送。", False
    if (api.ROOT / "reserved.json").exists():
        return "本次使用 K3.1 Pro", "旧型号已预留 0.10 元，实际扣费待核对。", True
    return "仅申请一次", "提案会先在本地回测，不会触发交易。", True


class Window:
    def __init__(self, root, dark):
        self.root = root
        self.events = queue.SimpleQueue()
        self.busy = False
        self.done = False
        self.stage = ""
        style = (PROJECT / "DESIGN.md").read_text("utf8").split("---",2)[1]
        palette = dict(re.findall(r'(?m)^  ([\w-]+): "(#[\dA-Fa-f]{6})"',style))
        sizes = dict(re.findall(r"(?m)^  (\w+):\s*(?:fontFamily:[^\n]+\n    fontSize: )?(\d+)px",style))
        ratio = max(1,root.winfo_fpixels("1i")/96)
        def px(n):
            return round(ratio*n)
        def dim(name):
            return px(int(sizes[name]))
        def color(name):
            return palette.get(name+"-dark",palette[name]) if dark else palette[name]
        self.color = color
        bg = color("dialog")
        group,section,gap,inset = (dim(n) for n in ("group","section","gap","inset"))
        def font(name, bold=False):
            return ("MiSans", -dim(name), "bold" if bold else "normal")
        root.title("PrismQuant  ·  Kimi 研究助手")
        root.configure(bg=bg)
        root.resizable(False,False)
        body = tk.Frame(root, bg=bg)
        body.pack(fill="both", padx=group,pady=group)
        width = px(390) - 2*group
        def text(parent, message, size="body", ink="text", bold=False, **kwargs):
            return tk.Label(parent, text=message, fg=color(ink), bg=parent["bg"], font=font(size,bold),
                            anchor="w", justify="left", bd=0,padx=0,pady=0,wraplength=width, **kwargs)
        text(body,"Kimi K3.1 Pro   /   中国区","body","accent",True).pack(anchor="w")
        text(body,"生成 13 条选股提案","title","text",True).pack(anchor="w",pady=(gap,gap))
        text(body,"只发送通用选股规则，不发送行情、持仓或代码。","body","secondary").pack(anchor="w")
        self.section = section
        self.box = tk.Frame(body,bg=bg)
        self.box.pack(fill="x",pady=(group,section))
        head = tk.Frame(self.box,bg=bg)
        head.pack(fill="x")
        text(head,"新密钥","label","text",True).pack(side="left")
        link = tk.Button(head, text="到官网换新密钥 ↗", command=lambda:webbrowser.open("https://platform.kimi.com/console/projects/api-keys"),
                         font=font("body"),fg=color("accent"),activeforeground=color("accent"),bg=bg,activebackground=bg,
                         cursor="hand2",relief="flat",bd=0,padx=0,pady=0,highlightthickness=0)
        link.pack(side="right")
        border = tk.Frame(self.box, bg=color("subtle"),height=px(40),highlightthickness=dim("fine"),highlightbackground=color("muted"))
        border.pack(fill="x",pady=gap)
        border.pack_propagate(False)
        self.entry = tk.Entry(border,show="●", font=font("label"),exportselection=False,fg=color("text"),
                              insertbackground=color("text"),bg=color("subtle"),relief="flat",bd=0,highlightthickness=0)
        self.entry.pack(fill="both",expand=True,padx=inset)
        self.entry.bind("<KeyRelease>", self.edited)
        self.entry.bind("<<Paste>>", lambda _: root.after_idle(self.edited))
        self.entry.bind("<FocusIn>",lambda _:border.configure(highlightbackground=color("accent")))
        self.entry.bind("<FocusOut>",lambda _:border.configure(highlightbackground=color("muted")))
        for event in ("<<Cut>>","<<Copy>>"):
            self.entry.bind(event,lambda _: "break")
        text(self.box,"请粘贴新密钥。输入会隐藏，只在本次使用。","caption","muted").pack(anchor="w")
        status = tk.Frame(body,bg=color("subtle"))
        status.pack(fill="x",pady=(0,section))
        self.headline=text(status,"","label","text",True)
        self.headline.pack(anchor="w",padx=inset,pady=(inset,dim("unit")))
        self.note=text(status,"","caption","secondary")
        self.note.configure(wraplength=width-2*inset)
        self.note.pack(anchor="w",padx=inset,pady=(0,inset))
        footer = tk.Frame(body,bg=bg,width=width,height=px(48))
        footer.pack(fill="x")
        footer.pack_propagate(False)
        self.button = tk.Button(footer,bg=color("primary"),fg=palette["on-primary"],font=font("label",True),
                                activeforeground=palette["on-primary"],activebackground=color("primary"),relief="flat",
                                cursor="hand2",borderwidth=0,disabledforeground=color("secondary"),highlightthickness=0,command=self.submit)
        self.button.pack(fill="both",expand=True)
        self.notice=text(body,"失败不会自动重发，成功后只读本地结果。","caption","muted")
        self.notice.pack(pady=(gap,0))
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.bind("<Escape>",self.close)
        root.bind("<Return>",self.enter)
        self.refresh()
        root.update_idletasks()
        x=max(0,(root.winfo_screenwidth()-root.winfo_reqwidth())//2)
        y=max(0,(root.winfo_screenheight()-root.winfo_reqheight())//2)
        root.geometry(f"+{x}+{y}")
        if not self.done:
            self.entry.focus_set()

    def edited(self, *_):
        if not self.busy and not self.done and self.entry.index("end") and self.headline.cget("fg")==self.color("loss"):
            self.show("可以提交", "点击下方按钮后才会向官方接口申请。")

    def close(self, *_):
        if not self.busy:
            self.root.destroy()

    def enter(self, _):
        if self.root.focus_get() is self.button:
            self.submit()
        elif not self.busy:
            self.button.focus_set()
        return "break"

    def show(self, title, detail, ink="text"):
        self.headline.configure(text=title,fg=self.color(ink))
        self.note.configure(text=detail)

    def refresh(self, err=None):
        self.busy=False
        try:
            title,detail,ready=state()
        except Exception:
            title,detail,ready="记录无法核实","保留原始记录，不再申请。",False
        self.done=not ready
        if self.done:
            self.box.pack_forget()
            self.headline.master.pack_configure(pady=(self.section,self.section))
            self.notice.configure(text="本次结果只留在本机，不会启动交易。")
        self.show(err or title, detail, "loss" if err else ("gain" if title=="已收到 13 条提案" else "text"))
        self.button.configure(state="normal",bg=self.color("primary"),text="关闭" if self.done else "确认申请一次   ·   预留 0.50 元")

    def submit(self):
        if self.busy:
            return
        if self.done:
            self.close()
            return
        secret=self.entry.get().strip()
        self.entry.delete(0,tk.END)
        if not secret:
            self.show("请先粘贴新的密钥","请先在官网撤销已公开的旧密钥。","loss")
            self.entry.focus_set()
            return
        self.busy=True
        self.entry.configure(state="disabled",disabledbackground=self.color("subtle"))
        self.started=time.monotonic()
        self.stage="正在检查"
        self.button.configure(state="disabled",bg=self.color("elevated"),text="处理中，请勿重复提交")
        threading.Thread(target=self.run,args=(secret,),daemon=True).start()
        self.poll()

    def run(self,secret):
        try:
            api.manual(secret,lambda msg:self.events.put(("stage",msg)))
            self.events.put(("done",None))
        except api.Stop as exc:
            self.events.put(("done",str(exc)))
        except Exception:
            self.events.put(("done","本次操作未完成，请核对结果。"))

    def poll(self):
        while not self.events.empty():
            kind,message=self.events.get()
            if kind=="done":
                self.entry.configure(state="normal")
                self.refresh(message)
                if not self.done:
                    self.entry.focus_set()
                return
            self.stage=message
        self.show(self.stage, f"已等待 {int(time.monotonic()-self.started)} 秒。完成后会自动显示结果。","accent")
        self.root.after(160,self.poll)


def start():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    for face in ("Regular","Semibold"):
        path=PROJECT/"desktop-win"/"PrismQuantDesktop"/"Assets"/"Fonts"/f"MiSans-{face}.ttf"
        ctypes.windll.gdi32.AddFontResourceExW(str(path),16,0)
    root=tk.Tk()
    root.withdraw()
    icon=PROJECT/"desktop-win"/"PrismQuantDesktop"/"Assets"/"app.ico"
    if icon.is_file():
        root.iconbitmap(str(icon))
    Window(root,dark_mode())
    root.deiconify()
    root.mainloop()


if __name__=="__main__":
    start()
