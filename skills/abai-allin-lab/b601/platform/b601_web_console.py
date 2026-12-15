"""Mirror the actual Windows collector console, including existing desktop sessions."""

import ctypes as ct
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import psutil


from b601_task import ConfigError, current_rig, current_task

HERE = Path(__file__).resolve().parent
TASK = current_task()
EXTRA_LAUNCHER = "extra-program.cmd"
LINE_KEYS = {"0","1","x","enter"}
HOT_KEYS = {"h","q","esc","enter","space"}
COLLECTOR_KEYS = {"a"}  # b601_teach only: A closes the jaws (offered by COLLECTOR_MARKERS below)
# Demonstration recorders started from the 现场采集 page (one console each).
COLLECTORS = {"teach": "b601_teach.py", "follow": "rebot_follow.py", "rollout": "b601_rollout.py"}
# Started through their .cmd launchers, which keep the window (and its last output) open after exit.
LAUNCHERS = {"teach": "teach.cmd", "follow": "rebot-follow.cmd",
             "rollout": "rollout.cmd", "rollout-dry": "rollout-dry.cmd"}
COLLECTOR_SCRIPTS = {str((HERE / script).resolve()).casefold(): program for program, script in COLLECTORS.items()}


def extra_programs(rig):
    """The rig's extra_programs as {choice: (name, script, label, args)}. A choice is named after what it runs,
    so a selection the browser remembers never lands on another option after the rig file is edited."""
    choices = {}
    for entry in rig.extra_programs():
        if entry["name"] in COLLECTORS or entry["name"] in LAUNCHERS:
            raise ConfigError(f"{rig.file} 的 extra_programs「{entry['name']}」和平台自己的程序重名，换个名字。")
        for label, args in entry["options"]:
            run = json.dumps([entry["name"], str(entry["script"]), label, args], ensure_ascii=False)
            choices["extra-" + hashlib.sha256(run.encode()).hexdigest()[:12]] = (entry["name"], entry["script"], label, args)
    return choices


# This PC's own programs (rig extra_programs): offered in the same drop-down and mirrored like the recorders.
EXTRA = extra_programs(current_rig())
COLLECTOR_SCRIPTS.update({str(script).casefold(): name for name, script, _, _ in EXTRA.values()})


def extra_choices():
    """For the page's drop-down: [{value, group, label}]."""
    return [{"value": value, "group": name, "label": label} for value, (name, _, label, _) in EXTRA.items()]
# Last marker on screen -> state and the keys that state reads. "prompt" states read a line (input()),
# the others read single keys (msvcrt) while the arm is powered.
COLLECTOR_MARKERS = (
    ("直接回车使用标准描述", "prompt", {"enter", "q"}),
    ("输入 Q 后回车结束", "prompt", {"enter", "q"}),
    ("拖动模式：", "episode", {"q", "esc", "space", "a"}),
    ("正在采集。", "episode", {"q", "esc"}),
    ("保持上力回起始位", "returning", {"esc"}),
    ("正在回起始位", "returning", {"esc"}),
    # rebot_follow.hold_until_user: the arm stays powered where it stopped; Enter retries the return, Esc releases
    ("回位暂停：", "episode", {"enter", "esc"}),
    ("正在校准相机亮度", "busy", set()),
    # b601_rollout.py (model inference with hand-guided takeover; jaws: space opens, A closes)
    ("正在向推理服务请求第一段动作", "busy", set()),
    ("推理中：", "episode", {"q", "esc", "h"}),
    ("人工接管中：", "episode", {"q", "esc", "h", "space", "a"}),
    ("交回模型：", "episode", {"q", "esc", "h"}),
    # the overhead camera stopped during inference: the arm holds still, powered, until a person decides
    ("俯视相机没有画面：", "episode", {"q", "esc", "h"}),
    ("俯视相机有画面了：", "episode", {"q", "esc", "h", "enter"}),
    ("本条结果：", "prompt", {"1", "0", "x"}),
    ("采集已退出", "ended", set()),
    ("Press any key to close", "ended", set()),
)


def collector():
    """The newest running demonstration recorder: (pid, program, token) or None."""
    found = []
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() != "python.exe":
            continue
        try:
            script = next((s for s in p.cmdline()[1:] if s.lower().endswith(".py")), "")
            program = COLLECTOR_SCRIPTS.get(os.path.normcase(script).casefold())
            if program:
                found.append((p, program))
        except (OSError, psutil.Error):
            continue
    parents = set()
    for p, _ in found:
        try:
            parents.add(p.ppid())
        except psutil.Error:
            pass
    # The venv launcher and the interpreter it starts share argv and console; prefer the interpreter.
    real = [(p, m) for p, m in found if p.pid not in parents] or found
    if not real:
        return None
    p, program = max(real, key=lambda v: v[0].create_time())
    return p.pid, program, f"{p.pid}-{int(p.create_time() * 1000)}"


def collector_state(program, rows):
    text = "".join(rows)  # console rows wrap long lines; joining restores the markers
    best = ("waiting", "", set(), -1)
    for marker, state, keys in COLLECTOR_MARKERS:
        at = text.rfind(marker)
        if at > best[3]:
            if state == "episode" and program == "follow":   # the leader arm holds the jaws
                keys = keys - {"space", "a"}
            best = (state, text[at:at + 80], keys, at)
    return best[:3]


class Coord(ct.Structure):
    _fields_ = [("X",ct.c_short),("Y",ct.c_short)]


class Rect(ct.Structure):
    _fields_ = [(key,ct.c_short) for key in ("left","top","right","bottom")]


class BufferInfo(ct.Structure):
    _fields_ = [("size",Coord),("cursor",Coord),("attr",w.WORD),("window",Rect),("maximum",Coord)]


class KeyEvent(ct.Structure):
    _fields_ = [("down",w.BOOL),("repeat",w.WORD),("vk",w.WORD),("scan",w.WORD),
                ("char",w.WCHAR),("control",w.DWORD)]


class InputRecord(ct.Structure):
    _fields_ = [("type",w.WORD),("key",KeyEvent)]


def native(pid, key=None, line=False, validate=None):
    # Called only in a disposable process so attaching never changes the viewer's console.
    k=ct.WinDLL("kernel32",use_last_error=True)
    k.FreeConsole()
    if not k.AttachConsole(pid):
        raise OSError("采集终端已退出或不能读取")
    k.SetConsoleCtrlHandler(None, True)
    k.CreateFileW.restype=w.HANDLE
    k.CreateFileW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]
    def handle(name, access):
        h=k.CreateFileW(name,access,3,None,3,0,None)
        if h==ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        return w.HANDLE(h)
    output=handle("CONOUT$",0x80000000)
    try:
        info=BufferInfo()
        if not k.GetConsoleScreenBufferInfo(output,ct.byref(info)):
            raise ct.WinError(ct.get_last_error())
        rows=[]
        for y in range(max(0,info.cursor.Y-115),info.cursor.Y+1):
            buf=ct.create_unicode_buffer(info.size.X+1)
            n=w.DWORD()
            if not k.ReadConsoleOutputCharacterW(output,buf,info.size.X,Coord(0,y),ct.byref(n)):
                raise ct.WinError(ct.get_last_error())
            rows.append(buf.value.rstrip())
    finally:
        k.CloseHandle(output)
    if key is not None:
        validate(rows)
        map_virtual_key=ct.WinDLL("user32",use_last_error=True).MapVirtualKeyW
        data={"enter":"\r","esc":"\x1b","space":" "}.get(key,key)
        if line and key!="enter":
            data+="\r"
        records=[]
        for char in data:
            vk=ord(char.upper())
            for down in (True,False):
                records.append(InputRecord(1,KeyEvent(down,1,vk,map_virtual_key(vk,0),char,0)))
        block=(InputRecord*len(records))(*records)
        written=w.DWORD()
        inp=handle("CONIN$",0xC0000000)
        try:
            if not k.WriteConsoleInputW(inp,block,len(block),ct.byref(written)) or written.value!=len(block):
                raise OSError("终端未接收全部按键")
        finally:
            k.CloseHandle(inp)
    return rows


def description(actor, rows):
    _,mode,token=actor
    state,prompt_text,keys=collector_state(mode,rows)
    token+="-"+hashlib.sha256(prompt_text.encode()).hexdigest()[:12]
    return {"mode":state,"program":mode,"token":token,"prompt":prompt_text,"keys":sorted(keys),"lines":rows}


def helper(operation,token=None,key=None):
    if operation=="startup":
        # Only the server's own launcher process is passed here: starting up, or ended and still open.
        rows=native(int(token))
        ended=any("Press any key to close" in row for row in rows)
        return {"mode":"ended" if ended else "starting","token":"launch","keys":["enter"] if ended else [],
                "lines":rows}
    if operation=="close":
        # The launcher's window waits for a key after the recorder exited.
        native(int(token),"enter",False,lambda rows:None)
        return {"mode":"offline","token":"","keys":[],"lines":[]}
    actor=collector()
    if actor is None:
        if operation=="input":
            raise ValueError("采集终端已结束")
        return {"mode":"offline","token":"","keys":[],"lines":[]}
    def validate(rows):
        state=description(actor,rows)
        if collector()!=actor or token!=state["token"] or key not in state["keys"]:
            raise ValueError("终端提示已改变，请看当前提示再输入")
    line=False
    if operation=="input":
        # A prompt reads a whole line (q needs Enter); during a take keys are read one by one.
        line=description(actor,native(actor[0]))["mode"]=="prompt"
    rows=native(actor[0],key if operation=="input" else None,line,validate)
    return description(actor,rows)


class Console:
    def __init__(self):
        self.lock=threading.Lock()
        self.last_check=0.
        self.cached=None
        self.launch=None

    def _call(self,op,*args):
        result=subprocess.run([sys.executable,"-X","utf8","-B",__file__,op,*args],
                              capture_output=True,timeout=5,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError("读取采集终端失败")
        state=json.loads(result.stdout.decode("utf-8"))
        if "error" in state:
            raise ValueError(state["error"])
        self.last_check=time.monotonic()
        self.cached=state
        return state

    def state(self):
        with self.lock:
            if self.cached is None or time.monotonic()-self.last_check>.55:
                state=self._call("read")
                if state["mode"]=="offline" and self.launch is not None and self.launch.poll() is None:
                    return self._call("startup",str(self.launch.pid))
                return state
            return self.cached

    def input(self,token,key):
        if key not in LINE_KEYS|HOT_KEYS|COLLECTOR_KEYS:
            raise ValueError("此按键不属于采集程序")
        with self.lock:
            if token=="launch":
                if key!="enter" or self.launch is None or self.launch.poll() is not None:
                    raise ValueError("终端提示已改变，请看当前提示再输入")
                return self._call("close",str(self.launch.pid))
            return self._call("input",token,key)

    def start(self, program="teach"):
        with self.lock:
            if (self._call("read")["mode"]!="offline"
                    or self.launch is not None and self.launch.poll() is None):
                return
            if program not in LAUNCHERS and program not in EXTRA:
                raise ValueError("没有这个采集程序")
            env=dict(os.environ,PYTHONUTF8="1")
            env.setdefault("B601_LEADER_PORT",current_rig().leader_port())  # rig leader.port
            env.setdefault("B601_TASK",TASK.name)  # the recorder works on the same task as this page
            # The recorder winds itself down safely once this page's program is gone (b601_parent_watch.py).
            env["B601_WEB_PARENT"]=f"{os.getpid()}:{int(psutil.Process().create_time()*1000)}"
            launcher,cwd=HERE/LAUNCHERS.get(program,EXTRA_LAUNCHER),HERE
            if program in EXTRA:
                name,script,label,args=EXTRA[program]
                if not script.is_file():
                    raise ValueError(f"找不到「{name}」的程序 {script}：改本机配置 {current_rig().file} 的 extra_programs，"
                                     "再重开网页服务。")
                env.update(B601_PLATFORM=str(HERE),B601_EXTRA_SCRIPT=str(script),B601_EXTRA_ARGS=" ".join(args))
                cwd=script.parent   # as when its own launcher is double-clicked
            # Own console window: the recorder reads keys from it, and this page mirrors it.
            self.launch=subprocess.Popen(["cmd.exe","/c",str(launcher)],
                cwd=cwd,env=env,creationflags=subprocess.CREATE_NEW_CONSOLE)


if __name__=="__main__":
    try:
        result=helper(*sys.argv[1:])
    except Exception as error:
        result={"error":str(error)}
    sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode("utf-8"))
