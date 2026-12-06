"""Client for the task's policy server, i.e. your own inference service: one websocket, JPEG images,
optional RTC context, inference on one background thread so the 25 Hz loop never waits.
What a server has to do to be driven from here: docs/接入推理服务.md.

Wire format (OpenPI websocket protocol, msgpack + numpy):
    observation.images.overhead / .wrist : 224x224 RGB, resized with zero padding, sent as JPEG bytes
    observation.state                    : raw seven motor-side feedback values (float32), as recorded
    prompt                               : task text
    b601_image_transport = "jpeg-rgb-v1";  b601_rtc = {...} only for guided requests (b601_chunk_executor)
    image_prep                           : only for servers that announce it in their metadata (policies
                                           trained on cropped pictures). Then the pictures are prepared by the training's
                                           own code, which the task names in inference.image_prep (task.yaml), instead
                                           of being letterboxed whole, and every request repeats the value so the
                                           server can refuse a client without it.

The resize, msgpack-numpy and padding code is copied from openpi_client (Apache-2.0, OpenPI 215abfb) so the
recorder needs no OpenPI install.
"""

from concurrent.futures import ThreadPoolExecutor
import functools
import importlib.util
from io import BytesIO
import math
from time import perf_counter

import msgpack
import numpy as np
from PIL import Image

from b601_chunk_executor import RTC_KEY, RTC_PROTOCOL

CAMERAS = ("observation.images.overhead", "observation.images.wrist")
TRANSPORT_KEY = "b601_image_transport"
JPEG_RGB = "jpeg-rgb-v1"
IMAGE_PREP_KEY = "image_prep"
IMAGE_SIZE = 224


def _task_instruction():
    from b601_task import current_task
    return current_task().instruction


TASK = _task_instruction()   # the selected task's instruction (task.yaml), the same text as in its recordings


# ---------------------------------------------------------------- openpi_client.msgpack_numpy (verbatim logic)
def _pack_array(obj):
    if isinstance(obj, (np.ndarray, np.generic)) and obj.dtype.kind in ("V", "O", "c"):
        raise ValueError(f"Unsupported dtype: {obj.dtype}")
    if isinstance(obj, np.ndarray):
        return {b"__ndarray__": True, b"data": obj.tobytes(), b"dtype": obj.dtype.str, b"shape": obj.shape}
    if isinstance(obj, np.generic):
        return {b"__npgeneric__": True, b"data": obj.item(), b"dtype": obj.dtype.str}
    return obj


def _unpack_array(obj):
    if b"__ndarray__" in obj:
        return np.ndarray(buffer=obj[b"data"], dtype=np.dtype(obj[b"dtype"]), shape=obj[b"shape"])
    if b"__npgeneric__" in obj:
        return np.dtype(obj[b"dtype"]).type(obj[b"data"])
    return obj


packb = functools.partial(msgpack.packb, default=_pack_array)
unpackb = functools.partial(msgpack.unpackb, object_hook=_unpack_array)


# ---------------------------------------------------------------- openpi_client.image_tools.resize_with_pad
def resize_with_pad(image, height=IMAGE_SIZE, width=IMAGE_SIZE):
    if image.shape[:2] == (height, width):
        return image
    pil = Image.fromarray(image)
    cur_width, cur_height = pil.size
    ratio = max(cur_width / width, cur_height / height)
    resized = pil.resize((int(cur_width / ratio), int(cur_height / ratio)), resample=Image.BILINEAR)
    canvas = Image.new(resized.mode, (width, height), 0)
    canvas.paste(resized, (max(0, int((width - resized.size[0]) / 2)), max(0, int((height - resized.size[1]) / 2))))
    return np.asarray(canvas)


@functools.lru_cache(maxsize=None)
def image_functions(image_prep):
    """Camera key -> function(HWC RGB uint8) for a server's image_prep. None = the whole picture, letterboxed.
    Anything else comes from the task (inference.image_prep): a crop only fits one task and one camera position."""
    if image_prep is None:
        return {key: resize_with_pad for key in CAMERAS}
    from b601_task import current_rig, current_task
    file, patch_file = current_task().image_prep_files(image_prep)
    spec = importlib.util.spec_from_file_location("b601_task_image_prep", file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    patch = None if patch_file is None else np.asarray(Image.open(patch_file).convert("RGB"))
    functions = {CAMERAS[0]: functools.partial(module.prep_overhead, patch=patch), CAMERAS[1]: module.prep_wrist}
    # One blank picture of this PC's camera size: a wrong size or patch shows up here, not during a take.
    camera = current_rig().cameras.common
    for key, prepare in functions.items():
        out = prepare(np.zeros((camera.height, camera.width, 3), np.uint8))
        if out.shape != (IMAGE_SIZE, IMAGE_SIZE, 3) or out.dtype != np.uint8:
            raise RuntimeError(f"画面处理「{image_prep}」给出的 {key} 是 {out.dtype} {out.shape}，"
                               f"应为 uint8 {(IMAGE_SIZE, IMAGE_SIZE, 3)}：{file}")
    return functions


def prepare_observation(images, state, prompt=TASK, image_prep=None):
    """images: camera key -> HWC RGB uint8 (or float in [0, 1]); state: seven raw motor-side angles.
    image_prep: PolicyClient.image_prep, what the connected server was trained with."""
    result = {}
    prepare = image_functions(image_prep)
    for key in CAMERAS:
        image = np.asarray(images[key])
        if image.ndim == 3 and image.shape[0] == 3:
            image = np.moveaxis(image, 0, -1)
        if image.ndim != 3 or image.shape[-1] != 3:
            raise ValueError(f"Expected an RGB image: {key}")
        if np.issubdtype(image.dtype, np.floating):
            if not np.isfinite(image).all():
                raise ValueError(f"Non-finite RGB values: {key}")
            image = np.rint(np.clip(image, 0, 1) * 255).astype(np.uint8)   # rounded, not truncated
        if image.dtype != np.uint8:
            raise ValueError(f"Expected uint8 RGB: {key}")
        result[key] = np.ascontiguousarray(prepare[key](image))
    state = np.asarray(state, dtype=np.float32)
    if state.shape != (7,) or not np.isfinite(state).all():
        raise ValueError("Expected seven finite motor-side feedback values")
    result["observation.state"] = state
    result["prompt"] = prompt
    if image_prep is not None:
        result[IMAGE_PREP_KEY] = image_prep
    return result


def encode_jpeg(image):
    with BytesIO() as buffer:
        Image.fromarray(image).save(buffer, format="JPEG", quality=80, subsampling=2, optimize=True)
        return buffer.getvalue()


def build_request(prepared, rtc=None):
    request = dict(prepared)
    for key in CAMERAS:
        request[key] = encode_jpeg(prepared[key])
    request[TRANSPORT_KEY] = JPEG_RGB
    if rtc is not None:
        request[RTC_KEY] = rtc
    return request


class ProtocolError(RuntimeError):
    """The server answered, but its first message is not what docs/接入推理服务.md asks for."""


class PolicyClient:
    """One websocket connection. After a timeout, a transport error or a text (error) reply the connection is
    dropped, never reused. A reply that is malformed (shape, NaN, RTC echo) only fails that request."""

    def __init__(self, host="127.0.0.1", port=8766, timeout=5.0, open_timeout=None):
        """timeout: one reply. open_timeout: the connection and the server's first message (default: the same, at most
        10 s); the first connection of a session may take longer than a reconnect during a take."""
        import websockets.sync.client
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive")
        self.timeout = float(timeout)
        open_timeout = min(10.0, self.timeout) if open_timeout is None else float(open_timeout)
        self.ws = websockets.sync.client.connect(f"ws://{host}:{port}", compression=None, max_size=None,
                                                 proxy=None, open_timeout=open_timeout, close_timeout=5.0)
        try:
            self.metadata = unpackb(self.ws.recv(timeout=open_timeout))
        except Exception:
            self.close()
            raise
        self.horizon = int(self.metadata.get("action_horizon", 0))
        self.rtc_supported = self.metadata.get(RTC_KEY) == RTC_PROTOCOL
        if self.metadata.get(TRANSPORT_KEY) != JPEG_RGB:
            self.close()
            raise ProtocolError("没有 b601_image_transport = jpeg-rgb-v1，平台不知道它收不收 JPEG 画面")
        if self.horizon < 2:
            self.close()
            raise ProtocolError("没有 action_horizon（每次回多少步动作，至少 2）")
        self.image_prep = self.metadata.get(IMAGE_PREP_KEY)
        try:
            image_functions(self.image_prep)      # not configured or missing files: fail here, not while the arm moves
        except Exception:
            self.close()
            raise

    def infer(self, prepared, rtc=None):
        if self.ws is None:
            raise RuntimeError("Connection discarded after an error; reconnect and take a fresh observation")
        started = perf_counter()
        request = build_request(prepared, rtc)
        encoded = perf_counter()
        try:
            self.ws.send(packb(request))
            reply = self.ws.recv(timeout=self.timeout)
        except Exception:
            self.close()
            raise
        received = perf_counter()
        if isinstance(reply, str):
            self.close()
            raise RuntimeError("Inference server error: " + reply)
        reply = unpackb(reply)
        actions = np.asarray(reply["actions"], dtype=float)
        if actions.ndim != 2 or actions.shape[1] != 7 or not np.isfinite(actions).all():
            raise ValueError(f"Bad action chunk {actions.shape}")
        if rtc is not None:
            echo = reply.get(RTC_KEY) or {}
            if echo.get("request_id") != rtc["request_id"] or echo.get("observation_tick") != rtc["observation_tick"]:
                raise ValueError("RTC reply does not match the request")
        timing = {"jpeg_ms": (encoded - started) * 1000, "rpc_ms": (received - encoded) * 1000,
                  "jpeg_bytes": sum(len(request[k]) for k in CAMERAS), "server": reply.get("server_timing"),
                  "rtc": reply.get(RTC_KEY)}
        return actions, timing

    def close(self):
        ws, self.ws = getattr(self, "ws", None), None
        if ws is not None:
            ws.close()


class AsyncPolicy:
    """Runs PolicyClient.infer on one worker thread; the control loop polls the future each tick."""

    def __init__(self, client):
        self.client = client
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="b601-infer")

    def submit(self, images, state, rtc=None, prompt=TASK):
        # Copy on the control thread (cheap); resize + JPEG + RPC run on the worker.
        images = {key: np.array(images[key], copy=True) for key in CAMERAS}
        state = np.array(state, dtype=np.float32, copy=True)
        return self.pool.submit(self._run, images, state, rtc, prompt)

    def _run(self, images, state, rtc, prompt):
        started = perf_counter()
        prepared = prepare_observation(images, state, prompt, self.client.image_prep)
        prepare_ms = (perf_counter() - started) * 1000
        actions, timing = self.client.infer(prepared, rtc)
        return actions, {**timing, "prepare_ms": prepare_ms, "client_total_ms": (perf_counter() - started) * 1000}

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.client.close()
