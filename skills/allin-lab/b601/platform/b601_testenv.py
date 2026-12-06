"""Test environment. Every test file imports this first: the sample rig, task and calibration in testdata/ and a
stand-in PCANBasic.dll, so the tests read nothing of this PC (rig/local.yaml, LeRobot's calibration, the PEAK driver)."""

import atexit
import ctypes
import os
from pathlib import Path
import shutil
import tempfile

TESTDATA = Path(__file__).resolve().parent / "testdata"
RUNTIME = Path(tempfile.mkdtemp(prefix="b601-test-runtime-"))
atexit.register(shutil.rmtree, RUNTIME, ignore_errors=True)
PCAN_DLL = RUNTIME / "pcan/x64/PCANBasic.dll"
PCAN_DLL.parent.mkdir(parents=True)
PCAN_DLL.write_bytes(b"stand-in")

os.environ["B601_RIG"] = str(TESTDATA / "rig.yaml")
os.environ["B601_TASK"] = str(TESTDATA / "crop-task")      # has a start pose, which the stand-in arm needs
os.environ["B601_RUNTIME"] = str(RUNTIME)
os.environ["HF_LEROBOT_CALIBRATION"] = str(TESTDATA / "calibration")

if os.name == "nt":
    RealWinDLL = ctypes.WinDLL

    class WinDLL(RealWinDLL):
        """Loads kernel32 where the platform asks for the stand-in driver."""

        def __init__(self, name, *args, **kwargs):
            super().__init__("kernel32" if name == str(PCAN_DLL) else name, *args, **kwargs)

    ctypes.WinDLL = WinDLL
