"""Offline tests for the capture page's 「手机」 button (episode_viewer.PhoneAccess, b601_lan.py).

    python -X utf8 -m unittest test_b601_capture_page -v

No camera, no arm, no Wi-Fi: the "network address" is 127.0.0.2 (loopback), the firewall is only read.
"""

import os
from pathlib import Path

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)

import http.client
import json
import socket
import threading
import unittest
from unittest import mock

import cv2
import numpy as np

import b601_lan as lan
import episode_viewer as ev

PHONE_ADDRESS = "127.0.0.2"


class FakeCapture:
    token = "test"

    def status(self):
        return {"terminal": {"mode": "offline", "keys": [], "lines": [], "token": ""}, "cameras": {},
                "drift": {}, "light": {}, "token": self.token, "hasReference": False, "cameraError": ""}


def request(address, port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection(address, port, timeout=10)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    all_headers = {"Host": f"{address}:{port}", **(headers or {})}
    if data is not None:
        all_headers.setdefault("Content-Type", "application/json")
    connection.request(method, path, body=data, headers=all_headers)
    response = connection.getresponse()
    payload = response.read()
    connection.close()
    return response, payload


def decode_qr(png):
    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    return cv2.QRCodeDetector().detectAndDecode(image)[0]


class PhoneButton(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ev.ViewerServer(("127.0.0.1", 0), ev.ViewerHandler)
        cls.server.capture, cls.server.tuner = FakeCapture(), None
        cls.server.phone = ev.PhoneAccess(cls.server)
        cls.port = cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.patches = [mock.patch.object(lan, "lan_addresses", lambda: [PHONE_ADDRESS]),
                       mock.patch.object(lan, "ensure_firewall", lambda port: "")]   # never a Windows prompt here
        for patch in cls.patches:
            patch.start()

    @classmethod
    def tearDownClass(cls):
        for patch in cls.patches:
            patch.stop()
        cls.server.phone.close()
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, address, path, body, **extra):
        headers = {"Origin": f"http://{address}:{self.port}", "X-B601-Token": FakeCapture.token, **extra}
        return request(address, self.port, "POST", path, body, headers)

    def open_phone(self):
        response, body = self.post("127.0.0.1", "/api/phone", {})
        self.assertEqual(response.status, 200, body)
        return json.loads(body)["result"]

    def test_port_is_11024(self):
        self.assertEqual(int(ev.current_rig().web.port), 11024)

    def test_page_has_the_button(self):
        response, body = request("127.0.0.1", self.port, "GET", "/capture")
        html = body.decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertIn('id="phone"', html)
        self.assertIn('id="phoneDialog"', html)
        script = (ev.HERE / "capture-web.js").read_text(encoding="utf-8")
        self.assertIn("crypto.randomUUID?crypto.randomUUID():", script)   # http://<address> has no randomUUID
        self.assertNotIn("requestId:crypto.randomUUID()", script)

    def test_phone_gets_the_same_page(self):
        result = self.open_phone()
        self.assertEqual(result["urls"], [f"http://{PHONE_ADDRESS}:{self.port}/capture"])
        for path in ("/capture", "/", "/camera", "/capture-web.js", "/api/capture/status"):
            response, _ = request(PHONE_ADDRESS, self.port, "GET", path)
            self.assertEqual(response.status, 200, path)
        local, _ = request("127.0.0.1", self.port, "GET", "/capture")
        phone, _ = request(PHONE_ADDRESS, self.port, "GET", "/capture")
        self.assertEqual(local.status, phone.status)
        self.assertEqual(self.open_phone()["urls"], result["urls"])   # pressing again keeps the same listener

    def test_qr_code(self):
        """The picture is the QR code of the address the phone gets. Reading a code back is Lan.test_qr, with fixed
        addresses: OpenCV's reader misses a few valid codes in a hundred, and this server's port is a new one each run."""
        url = self.open_phone()["urls"][0]
        response, png = request("127.0.0.1", self.port, "GET", "/phone-qr.png")
        self.assertEqual((response.status, response.getheader("Content-Type")), (200, "image/png"))
        self.assertEqual(png, lan.qr_png(url))

    def test_phone_presses_keys_like_the_pc(self):
        self.open_phone()
        with mock.patch.object(FakeCapture, "input", create=True) as pressed:
            response, body = self.post(PHONE_ADDRESS, "/api/capture/input",
                                       {"key": "q", "session": "s", "requestId": "abcdef123456"})
        self.assertEqual(response.status, 200, body)
        pressed.assert_called_once()

    def test_refused(self):
        self.open_phone()
        # Another name for the PC (DNS rebinding) or the PC's name on the phone listener.
        response, _ = request(PHONE_ADDRESS, self.port, "GET", "/capture", headers={"Host": f"evil.example:{self.port}"})
        self.assertEqual(response.status, 403)
        response, _ = request(PHONE_ADDRESS, self.port, "GET", "/capture", headers={"Host": f"127.0.0.1:{self.port}"})
        self.assertEqual(response.status, 403)
        # A key without the page's token, or from another page's origin.
        response, _ = self.post(PHONE_ADDRESS, "/api/capture/input", {"key": "q"}, **{"X-B601-Token": "x"})
        self.assertEqual(response.status, 403)
        response, _ = self.post(PHONE_ADDRESS, "/api/capture/input", {"key": "q"}, Origin="http://evil.example")
        self.assertEqual(response.status, 403)
        # The phone cannot open further listeners.
        response, body = self.post(PHONE_ADDRESS, "/api/phone", {})
        self.assertEqual(response.status, 409)
        self.assertIn("电脑上", json.loads(body)["error"])

    def test_refusal_always_arrives(self):
        """The body is read before refusing; with it unread Windows reset about 4 % of these connections."""
        for _ in range(400):
            response, body = self.post("127.0.0.1", "/api/capture/input", {"key": "q"}, **{"X-B601-Token": "x"})
            self.assertEqual(response.status, 403)
            self.assertIn("error", json.loads(body))
        for size in (ev.MAX_BODY, ev.MAX_DRAIN - 100):      # too long for a button, with the page's token
            response, body = self.post("127.0.0.1", "/api/capture/input", {"key": "q" * size})
            self.assertEqual(response.status, 409)
            self.assertIn("JSON", json.loads(body)["error"])

    def test_half_sent_body_does_not_hold_the_server(self):
        with mock.patch.object(ev, "BODY_TIMEOUT_S", 0.3), \
                socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(f"POST /api/phone HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                         "Content-Type: application/json\r\nContent-Length: 50\r\n\r\n{".encode("ascii"))
            self.assertEqual(sock.recv(100), b"")           # the server gives up and closes

    def test_no_host_name_lookup(self):
        """HTTPServer.server_bind looks up the host name of the address: about 5 s per address on a home network."""
        with mock.patch("socket.getfqdn", side_effect=AssertionError("host name lookup")):
            server = ev.ViewerServer((PHONE_ADDRESS, 0), ev.ViewerHandler)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_port, server.server_address[1])
        self.assertEqual(server.hosts, {f"{PHONE_ADDRESS}:{server.server_port}"})


class Lan(unittest.TestCase):
    def test_addresses(self):
        for address in lan.lan_addresses():
            self.assertFalse(address.startswith(lan.UNREACHABLE), address)

    def test_qr(self):
        for url in ("http://192.0.2.23:11024/capture", "http://203.0.113.200:11024/capture"):   # 25 and 29 modules
            self.assertEqual(decode_qr(lan.qr_png(url)), url)

    def test_firewall_rule(self):
        script = lan.firewall_rule_script(11024)
        for part in ("-DisplayName 'B601 采集网页'", "-Direction Inbound", "-Protocol TCP", "-LocalPort 11024",
                     "-RemoteAddress LocalSubnet", "-Action Allow"):
            self.assertIn(part, script)

    @unittest.skipUnless(os.name == "nt", "Windows firewall")
    def test_firewall_read_only(self):
        ports = lan.firewall_ports()   # reads the rules; never adds one
        self.assertIsInstance(ports, set)
        self.assertNotIn("1", ports)


if __name__ == "__main__":
    unittest.main()
