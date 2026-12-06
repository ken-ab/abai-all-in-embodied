"""Opening the capture page to a phone on the same network: this PC's addresses, a QR code, the firewall rule.

Used by episode_viewer.py when the 现场采集 page's 「手机」 button is pressed (PhoneAccess there). No code to
type: the phone gets exactly the PC's page.
"""
import base64
import os
import socket
import subprocess

FIREWALL_RULE = "B601 采集网页"
# Not reachable from a phone: loopback, link-local, and 198.18.0.0/15 (RFC 2544 benchmarking range, which some
# software uses for a virtual network adapter).
UNREACHABLE = ("127.", "169.254.", "198.18.", "198.19.", "0.")


def default_route_address():
    """The address this PC uses to reach the network (no packet is sent: a UDP socket only picks a route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))   # TEST-NET-1: never routed to anyone
            return sock.getsockname()[0]
    except OSError:
        return None


def lan_addresses():
    """Addresses a phone on the same network might use, the default-route one first."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    usable = sorted(a for a in found if not a.startswith(UNREACHABLE))
    primary = default_route_address()
    if primary and not primary.startswith(UNREACHABLE):
        usable = [primary] + [a for a in usable if a != primary]
    return usable


def qr_png(text, scale=10):
    """PNG of a QR code for `text` (OpenCV's encoder, already installed with the cameras); None without it.
    The encoder's picture has a white edge of 2 modules; 2 more make the 4 a reader expects."""
    try:
        import cv2
        matrix = cv2.QRCodeEncoder.create().encode(text)
        image = cv2.resize(matrix, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        image = cv2.copyMakeBorder(image, *(2 * scale,) * 4, cv2.BORDER_CONSTANT, value=255)
        ok, png = cv2.imencode(".png", image)
    except Exception:   # no cv2, one without QRCodeEncoder, or text too long for a QR code
        return None
    return png.tobytes() if ok else None


# ---- Windows firewall: one inbound rule for the page's port, local subnet only -------------------------------

def _powershell(script, timeout=60):
    """Run a PowerShell script (passed encoded, so quotes and Chinese survive); its output, or None on failure."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                capture_output=True, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.decode("ascii", "replace") if result.returncode == 0 else None


def firewall_ports(rule=FIREWALL_RULE):
    """Ports the enabled inbound allow rules named `rule` open (by name: about 2 s; a port search takes ~30 s)."""
    out = _powershell(
        f"$r = Get-NetFirewallRule -DisplayName '{rule}' -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' }; "
        # exit 0: with no such rule the failed lookup would otherwise make the exit code 1 ("could not read").
        "if ($r) { ($r | Get-NetFirewallPortFilter).LocalPort -join ',' }; exit 0")
    return None if out is None else {part.strip() for part in out.split(",") if part.strip()}


def firewall_rule_script(port, rule=FIREWALL_RULE):
    return (f"New-NetFirewallRule -DisplayName '{rule}' -Direction Inbound -Protocol TCP "
            f"-LocalPort {int(port)} -RemoteAddress LocalSubnet -Action Allow | Out-Null")


def open_firewall(port):
    """Add the rule as administrator: Windows shows its "allow this app to make changes" prompt once."""
    inner = base64.b64encode(firewall_rule_script(port).encode("utf-16-le")).decode("ascii")
    _powershell("try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
                f"-ArgumentList '-NoProfile','-EncodedCommand','{inner}' -ErrorAction Stop }} catch {{ }}",
                timeout=600)
    return str(port) in (firewall_ports() or ())


def ensure_firewall(port):
    """Let phones on the local network reach `port`; asks Windows only when the rule is missing.
    Returns a sentence for the page (empty when nothing had to be done)."""
    if os.name != "nt":
        return ""
    ports = firewall_ports()
    if ports is None:
        return "没能查看 Windows 防火墙；手机打不开的话，看 docs/手机页.md 的「手机打不开时」。"
    if str(port) in ports:
        return ""
    if open_firewall(port):
        return "已放行 Windows 防火墙（只放行同一网络里的设备），以后不用再点。"
    return "Windows 防火墙没有放行（确认框点了「否」？），手机可能打不开。再点一次「手机」会再问。"
