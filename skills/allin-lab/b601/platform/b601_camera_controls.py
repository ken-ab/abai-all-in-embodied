"""UVC camera controls through DirectShow (IAMVideoProcAmp / IAMCameraControl), with ctypes only.

OpenCV can set these properties but cannot report their range, step, default or auto support.
This module reads all of that from the driver, so the tuning page and the recorder use the
same names, units and auto/manual flags. Values are the driver's own units: exposure is log2
seconds (-6 = 1/64 s), white_balance is kelvin, the rest are vendor steps.
"""

import ctypes as ct
from ctypes import wintypes as w
import threading
import time

ole32 = ct.OleDLL("ole32")
ole32.CoTaskMemFree.restype = None
ole32.CoTaskMemFree.argtypes = [ct.c_void_p]


class GUID(ct.Structure):
    _fields_ = [("Data1", ct.c_ulong), ("Data2", ct.c_ushort), ("Data3", ct.c_ushort), ("Data4", ct.c_ubyte * 8)]


def _guid(text):
    value = GUID()
    ole32.CLSIDFromString(ct.c_wchar_p(text), ct.byref(value))
    return value


CLSID_SystemDeviceEnum = _guid("{62BE5D10-60EB-11d0-BD3B-00A0C911CE86}")
IID_ICreateDevEnum = _guid("{29840822-5B84-11D0-BD3B-00A0C911CE86}")
CLSID_VideoInputDeviceCategory = _guid("{860BB310-5D01-11d0-BD3B-00A0C911CE86}")
IID_IBaseFilter = _guid("{56a86895-0ad4-11ce-b03a-0020af0bA770}")
IID_IAMVideoProcAmp = _guid("{C6E13360-30AC-11d0-A18C-00A0C9118956}")
IID_IAMCameraControl = _guid("{C6E13370-30AC-11d0-A18C-00A0C9118956}")
FLAG_AUTO, FLAG_MANUAL = 1, 2
RPC_E_CHANGED_MODE = -2147417850

# key: (interface, property id, Chinese label). Order is the page order.
CONTROLS = {
    "zoom": ("camera", 3, "变焦"),
    "pan": ("camera", 0, "水平平移"),
    "tilt": ("camera", 1, "垂直平移"),
    "roll": ("camera", 2, "旋转"),
    "focus": ("camera", 6, "对焦"),
    "exposure": ("camera", 4, "曝光"),
    "iris": ("camera", 5, "光圈"),
    "gain": ("proc", 9, "增益"),
    "brightness": ("proc", 0, "亮度"),
    "contrast": ("proc", 1, "对比度"),
    "gamma": ("proc", 5, "伽马"),
    "white_balance": ("proc", 7, "白平衡"),
    "saturation": ("proc", 3, "饱和度"),
    "hue": ("proc", 2, "色调"),
    "sharpness": ("proc", 4, "锐度"),
    "backlight": ("proc", 8, "背光补偿"),
    "power_line": ("proc", 13, "防闪烁"),
}


def com_init():
    try:
        ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; S_FALSE when already initialised.
    except OSError as exc:
        if exc.winerror != RPC_E_CHANGED_MODE:
            raise


def _call(obj, index, argtypes, *args):
    vtable = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
    return ct.WINFUNCTYPE(ct.HRESULT, ct.c_void_p, *argtypes)(vtable[index])(obj, *args)


def _release(obj):
    if obj:
        vtable = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
        ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(vtable[2])(obj)


def _instance_key(device_id):
    """USB\\VID_xxxx&PID_xxxx&MI_00\\<instance> -> the lower-case fragment found in a DirectShow moniker name."""
    return device_id.replace("\\", "#").casefold()


def _monikers():
    """Yield (display name, IMoniker) for every video input device; the caller releases kept monikers."""
    com_init()
    dev_enum, enum = ct.c_void_p(), ct.c_void_p()
    ole32.CoCreateInstance(ct.byref(CLSID_SystemDeviceEnum), None, 1, ct.byref(IID_ICreateDevEnum), ct.byref(dev_enum))
    try:
        _call(dev_enum, 3, [ct.POINTER(GUID), ct.POINTER(ct.c_void_p), w.DWORD],
              ct.byref(CLSID_VideoInputDeviceCategory), ct.byref(enum), 0)
        if not enum:
            return
        while True:
            moniker, fetched = ct.c_void_p(), w.ULONG()
            if _call(enum, 3, [w.ULONG, ct.POINTER(ct.c_void_p), ct.POINTER(w.ULONG)],
                     1, ct.byref(moniker), ct.byref(fetched)) != 0 or not fetched.value:
                return
            ctx, name = ct.c_void_p(), ct.c_void_p()
            ole32.CreateBindCtx(0, ct.byref(ctx))
            try:
                _call(moniker, 20, [ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_void_p)], ctx, None, ct.byref(name))
                display = ct.wstring_at(name)
                ole32.CoTaskMemFree(name)
            finally:
                _release(ctx)
            yield display, moniker
    finally:
        _release(enum)
        _release(dev_enum)


class CameraControls:
    """Property access for one camera, found by its USB instance ID. Use from one thread at a time."""

    def __init__(self, device_id):
        key = _instance_key(device_id)
        self.device_id = device_id
        self.filter = self.proc = self.camera = None
        for display, moniker in _monikers():
            try:
                if key in display.casefold() and self.filter is None:
                    ctx, filt = ct.c_void_p(), ct.c_void_p()
                    ole32.CreateBindCtx(0, ct.byref(ctx))
                    try:
                        _call(moniker, 8, [ct.c_void_p, ct.c_void_p, ct.POINTER(GUID), ct.POINTER(ct.c_void_p)],
                              ctx, None, ct.byref(IID_IBaseFilter), ct.byref(filt))
                    finally:
                        _release(ctx)
                    self.filter = filt
            finally:
                _release(moniker)
        if self.filter is None:
            raise RuntimeError(f"没有找到相机 {device_id}")
        self.proc = self._query(IID_IAMVideoProcAmp)
        self.camera = self._query(IID_IAMCameraControl)
        self.lock = threading.Lock()

    def _query(self, iid):
        out = ct.c_void_p()
        try:
            _call(self.filter, 0, [ct.POINTER(GUID), ct.POINTER(ct.c_void_p)], ct.byref(iid), ct.byref(out))
        except OSError:
            return None
        return out

    def _iface(self, key):
        kind, prop, _ = CONTROLS[key]
        return (self.proc if kind == "proc" else self.camera), prop

    def describe(self, key):
        """Range and current state of one control, or None when the driver does not offer it."""
        iface, prop = self._iface(key)
        if iface is None:
            return None
        low, high, step, default, caps = (ct.c_long() for _ in range(5))
        value, flags = ct.c_long(), ct.c_long()
        with self.lock:
            try:
                _call(iface, 3, [ct.c_long] + [ct.POINTER(ct.c_long)] * 5, prop,
                      ct.byref(low), ct.byref(high), ct.byref(step), ct.byref(default), ct.byref(caps))
                _call(iface, 5, [ct.c_long, ct.POINTER(ct.c_long), ct.POINTER(ct.c_long)],
                      prop, ct.byref(value), ct.byref(flags))
            except OSError:
                return None
        return {
            "key": key, "label": CONTROLS[key][2], "min": low.value, "max": high.value,
            "step": max(1, step.value), "default": default.value, "value": value.value,
            "auto": bool(flags.value & FLAG_AUTO), "can_auto": bool(caps.value & FLAG_AUTO),
            "can_manual": bool(caps.value & FLAG_MANUAL) or not caps.value,
        }

    def describe_all(self):
        return [info for key in CONTROLS if (info := self.describe(key)) is not None]

    def set(self, key, value=None, *, auto=False):
        """Set a manual value, or switch to automatic (keeping the current value)."""
        iface, prop = self._iface(key)
        if iface is None:
            raise RuntimeError(f"相机不支持 {key}")
        with self.lock:
            current, flags = ct.c_long(), ct.c_long()
            _call(iface, 5, [ct.c_long, ct.POINTER(ct.c_long), ct.POINTER(ct.c_long)],
                  prop, ct.byref(current), ct.byref(flags))
            target = int(round(current.value if value is None else value))
            _call(iface, 4, [ct.c_long, ct.c_long, ct.c_long], prop, target, FLAG_AUTO if auto else FLAG_MANUAL)
            if not auto and flags.value & FLAG_AUTO:
                # Measured on the UGREEN cameras: right after leaving auto the read-back shows the new
                # value but the camera keeps its own (focus stays where autofocus left it). Set it again.
                time.sleep(0.3)
                _call(iface, 4, [ct.c_long, ct.c_long, ct.c_long], prop, target, FLAG_MANUAL)

    def close(self):
        for name in ("camera", "proc", "filter"):
            _release(getattr(self, name))
            setattr(self, name, None)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def apply_controls(controls_obj, wanted):
    """Apply {key: number | "auto"} in page order (auto off before the value), return the read-back."""
    for key in CONTROLS:
        if key in wanted:
            target = wanted[key]
            if isinstance(target, str) and target.strip().lower() == "auto":
                controls_obj.set(key, auto=True)
            else:
                controls_obj.set(key, float(target))
    return {key: controls_obj.describe(key) for key in CONTROLS if key in wanted}
