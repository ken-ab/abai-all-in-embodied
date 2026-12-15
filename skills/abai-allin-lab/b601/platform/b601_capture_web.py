"""Local collection web session. Camera warnings are informational only."""

from collections import deque
import secrets
import threading
import time

import cv2
import numpy as np

from b601_view_alignment import alignment, has_reference
import b601_camera_brightness as brightness

# Consecutive overhead checks (one every >= 0.35 s) before the page raises the alarm.
SHIFT_CHECKS = 4   # ~1.5 s: a camera that really moved stays moved
LOST_CHECKS = 9    # ~3 s: the arm can cover the logo for a moment
LIGHT_CHECKS = 9   # ~6 s at the page's 0.65 s poll: a hand or the arm over the table regions passes
from b601_view_feed import LiveFeed, ROLES, brightness_calibrating, tuning_requested
from b601_web_console import Console, extra_choices


def light_report(image, count):
    """Overhead picture brightness against camera-brightness.json. The overhead view is fixed, so it
    tells whether the light changed; the wrist view moves with the arm and is checked before each take."""
    if not brightness.has_targets():
        return {"valid": False}, 0
    if brightness_calibrating() or tuning_requested():
        return {"valid": False, "calibrating": True}, 0
    ratio = brightness.picture_ratio(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), "overhead")
    off = ratio - 1
    count = count + 1 if abs(off) > brightness.ALERT_OFF else 0
    word = "偏暗" if off < 0 else "偏亮"
    return {"valid": True, "ratio": round(ratio, 3), "off": round(off * 100),
            "warning": count >= LIGHT_CHECKS,
            "message": f"俯视画面比目标{word} {abs(off) * 100:.0f}%"}, count


class CaptureWeb:
    def __init__(self):
        self.feed=LiveFeed()
        self.console=Console()
        self.token=secrets.token_urlsafe(24)
        self.input_lock=threading.Lock()
        self.sent=deque(maxlen=128)
        self.drift_lock=threading.Lock()
        self.last_check=0.
        self.last_version=None
        self.shift_count=0
        self.lost_count=0
        self.light_count=0
        self.drift={"valid":False,"status":"unknown"}
        self.light={"valid":False}

    def status(self):
        self.feed.request()
        cameras={}
        for role in ROLES:
            frame=self.feed.frames.get(role)
            cameras[role]={"available":bool(frame),"source":("采集" if frame[2] else "预览") if frame else ""}
            if role=="overhead":
                with self.drift_lock:
                    now=time.monotonic()
                    if frame is None:
                        self.shift_count=self.lost_count=self.light_count=0
                        self.drift={"valid":False,"status":"unknown"}
                        self.light={"valid":False}
                    elif frame[0]!=self.last_version and now-self.last_check>=.35:
                        image=cv2.imdecode(np.frombuffer(frame[3],np.uint8),cv2.IMREAD_COLOR)
                        try:
                            self.light,self.light_count=light_report(image,self.light_count)
                        except (OSError,ValueError,KeyError) as error:
                            self.light,self.light_count={"valid":False,"message":str(error)},0
                        report=alignment(image)
                        self.shift_count=self.shift_count+1 if report["status"]=="shifted" else 0
                        self.lost_count=self.lost_count+1 if report["status"]=="lost" else 0
                        report["warning"]=self.shift_count>=SHIFT_CHECKS or self.lost_count>=LOST_CHECKS
                        self.last_version=frame[0]
                        self.last_check=now
                        self.drift=report
        try:
            terminal=self.console.state()
        except (ValueError,RuntimeError,OSError) as error:
            terminal={"mode":"waiting","lines":[str(error)],"keys":[],"token":""}
        return {"terminal":terminal,"cameras":cameras,"drift":self.drift,"light":self.light,"token":self.token,"hasReference":has_reference(),
                "cameraError":self.feed.error if not any(c["available"] for c in cameras.values()) else "",
                "extraPrograms":extra_choices()}

    def input(self,data):
        request_id=data.get("requestId","")
        if not isinstance(request_id,str) or not 8<=len(request_id)<=80:
            raise ValueError("无效的输入编号")
        with self.input_lock:
            if request_id not in self.sent:
                self.console.input(data.get("session",""),data.get("key",""))
                self.sent.append(request_id)

    def stream(self,handler,role):
        if role not in ROLES:
            raise FileNotFoundError(role)
        handler.send_response(200)
        handler.send_header("Cache-Control","no-store")
        handler.send_header("Content-Type","multipart/x-mixed-replace; boundary=frame")
        handler.end_headers()
        if handler.command=="HEAD":
            return
        handler.connection.settimeout(2)
        previous=0
        # The status poll expresses demand. An abandoned image request cannot hold the USB devices.
        while not self.feed.stop.is_set() and self.feed.wanted():
            frame=self.feed.frames.get(role)
            if frame and frame[0]!=previous:
                jpeg=frame[3]
                handler.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "+
                                    str(len(jpeg)).encode()+b"\r\n\r\n"+jpeg+b"\r\n")
                handler.wfile.flush()
                previous=frame[0]
            time.sleep(.06)
