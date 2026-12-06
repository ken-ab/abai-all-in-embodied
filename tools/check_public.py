#!/usr/bin/env python3
"""公开之前扫一个目录，找不该公开的内容。只用标准库，只读，不联网。

    python tools/check_public.py <目录>
    python tools/check_public.py <目录> --denylist <目录外的词表.txt>

会找这些样式：
  IP 地址、SSH 命令和端口、服务器地址、邮箱、手机号、token 和密码、含用户名的本机路径、私有链接、硬件标识
脚本认不出人名、学校、私有仓库名。把这些词写进自己的词表，每行一个，用 --denylist 读入。
词表里全是敏感词，要放在准备公开的目录外面，不要提交。

输出是「文件:行  类别  遮住的值」。值最多露出前两个字符；命中词表时只说是词表第几行。

退出码：0 没有命中，1 有命中，2 用法不对或目录打不开。
没有命中不等于可以公开：图片、视频、压缩包和 git 历史都没扫，还要人工看一遍。
"""

import argparse
import ipaddress
import os
import re
import sys
from collections import Counter, namedtuple
from pathlib import Path

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache"}
IMAGE_SUFFIXES = {"png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "bmp"}
PLACEHOLDER_NAMES = {
    "public", "default", "shared", "runner", "runneradmin", "ubuntu", "user", "username", "name", "you", "yourname",
    "your-name", "your_name", "xxx", "用户名", "你的用户名", "你的名字",
}
PLACEHOLDER_HOSTS = {"host", "hostname", "server", "your-server", "your_server", "remote", "localhost", "127.0.0.1"}
DOC_NETWORKS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "127.0.0.0/8", "192.0.2.0/24", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "255.255.255.0/24")]

Hit = namedtuple("Hit", "category start end value")
Rule = namedtuple("Rule", "category pattern check")


# ---------------------------------------------------------------- 逐条规则的补充判断，返回 False 表示不算命中

def is_placeholder(value):
    """占位符、环境变量引用、空值。"""
    v = value.strip().strip("\"'`").lower()
    if not v or v in {"none", "null", "true", "false", "todo", "changeme", "..."}:
        return True
    if set(v) <= set("*x.-_"):
        return True
    return v.startswith(("<", "$", "%", "{", "your", "你的", "os.", "env.", "example", "placeholder", "占位"))


def check_ipv4(match):
    before = match.string[max(0, match.start() - 2):match.start()]
    if before.endswith(("v", "V")) or before in {"==", ">=", "<=", "~=", "!="}:
        return False    # 版本号
    try:
        address = ipaddress.ip_address(match.group(0))
    except ValueError:
        return False
    return not any(address in network for network in DOC_NETWORKS)


def check_ipv6(match):
    text = match.group(0)
    if len([group for group in text.split(":") if group]) < 4:
        return False
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return not (address.is_loopback or address.is_unspecified or text.lower().startswith("2001:db8"))


def check_ssh_target(match):
    user, host = match.group("user").lower(), match.group("host").lower().rstrip(".")
    if "<" in match.group(0):
        return False
    if user == "git" and host in {"github.com", "gitlab.com", "gitee.com", "bitbucket.org"}:
        return False
    return host not in PLACEHOLDER_HOSTS and not host.endswith((".example", "example.com", "example.org", "example.net"))


def check_ssh_port(match):
    return match.group("port") != "22"


def check_forward(match):
    return "<" not in match.group(0)


def check_value(match):
    return not is_placeholder(match.group("value"))


def check_ssh_setting(match):
    value = match.group("value")
    if value.startswith(("~", "_")):
        return False    # 路径、代码里的变量，不是主机名
    return value not in {"22", "0"} and value.lower() not in PLACEHOLDER_HOSTS and not is_placeholder(value)


def check_server(match):
    host = match.group("value").lower().rstrip(".")
    if host in PLACEHOLDER_HOSTS or host.endswith((".example", "example.com", "example.org", "example.net")):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host
    return not any(address in network for network in DOC_NETWORKS if network.version == address.version)


def check_email(match):
    local, domain = match.group("local").lower(), match.group("domain").lower()
    if local in {"noreply", "no-reply", "git"}:
        return False
    if domain.rsplit(".", 1)[-1] in IMAGE_SUFFIXES:     # icon@2x.png
        return False
    return not (domain in {"example.com", "example.org", "example.net"} or domain.endswith((".example", ".invalid", ".test")))


def check_usb(match):
    return not match.group(0).upper().startswith("VID_0000")


def check_secret(match):
    value = match.group("value")
    if is_placeholder(value) or match.string[match.end():match.end() + 1] == "(":
        return False
    quoted = match.group("quote")
    mixed = re.search(r"[0-9]", value) and re.search(r"[A-Za-z]", value)
    return bool(quoted) or bool(mixed)


def check_user_path(match):
    name = match.group("name").strip().lower()
    return name not in PLACEHOLDER_NAMES and not is_placeholder(name)


# ---------------------------------------------------------------- 规则表

def rule(category, pattern, check=None, flags=0):
    # re.ASCII：中文紧挨着英文时也能认出单词边界，例如「用ssh连」「电话」后面直接跟号码。
    return Rule(category, re.compile(pattern, re.ASCII | flags), check)


LEFT, RIGHT = r"(?<![0-9A-Za-z_])", r"(?![0-9A-Za-z_])"
IC = re.IGNORECASE

RULES = [
    # 先放具体的，后放宽泛的：同一段文字只报第一个认出来的类别。
    rule("token 或密码（私钥）", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    rule("token 或密码（GitHub）", LEFT + r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    rule("token 或密码（Hugging Face）", LEFT + r"hf_[A-Za-z0-9]{20,}"),
    rule("token 或密码（API 密钥）", LEFT + r"(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|xox[baprs]-[0-9A-Za-z-]{10,})"),
    rule("token 或密码（JWT）", LEFT + r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),
    rule("私有链接（带签名的下载地址）", r"https?://[^\s\"'<>)]*[?&](?:X-Amz-Signature|Signature|sig|token|access_token|AccessKeyId)=[^\s\"'<>)&]{6,}", flags=IC),
    rule("私有链接（飞书 / Lark）", r"https?://[^\s/\"'<>]*\.(?:feishu\.cn|larksuite\.com|larkoffice\.com)/[^\s\"'<>)]+", flags=IC),
    rule("私有链接（和 AI 的对话）", r"(?:https?://(?:chatgpt\.com|chat\.openai\.com)/(?:share|c|g)/[^\s\"'<>)]+|https?://claude\.ai/(?:chat|share|artifact|project|code/artifact)/[^\s\"'<>)]+|codex:/{2}[^\s\"'<>)]+)", flags=IC),
    rule("私有链接（在线文档或网盘）", r"https?://(?:docs\.google\.com/(?:document|spreadsheets|presentation|forms)/d|drive\.google\.com|docs\.qq\.com|(?:www\.)?kdocs\.cn/l|pan\.baidu\.com/s|(?:www\.)?yuque\.com|(?:www\.)?notion\.so|[^\s/\"'<>]*\.notion\.site|[^\s/\"'<>]*\.sharepoint\.com|1drv\.ms)/[^\s\"'<>)]+", flags=IC),
    rule("私有链接（群邀请）", r"https?://(?:weixin\.qq\.com/g|qm\.qq\.com|discord\.gg|t\.me/\+)/?[^\s\"'<>)]+", flags=IC),
    rule("私有链接（内网域名）", r"https?://[A-Za-z0-9.-]+\.(?:local|lan|internal|intranet|corp)(?::\d+)?(?:/[^\s\"'<>)]*)?", flags=IC),
    rule("SSH 命令", LEFT + r"(?:ssh|scp|sftp|rsync|autossh|mosh|ssh-copy-id)" + RIGHT
         + r"[^\n]{0,200}?(?P<user>[A-Za-z0-9_][\w.-]*)@(?P<host>[A-Za-z0-9][\w.-]*)", check_ssh_target),
    rule("SSH 端口", LEFT + r"(?:ssh|scp|sftp|autossh)" + RIGHT + r"[^\n]{0,200}?\s-[pP]\s*(?P<port>\d{2,5})" + RIGHT, check_ssh_port),
    rule("SSH 端口转发", LEFT + r"(?:ssh|autossh)" + RIGHT + r"[^\n]{0,200}?\s-[LRD]\s*\d[\w.:]*[^\n]{0,80}", check_forward),
    rule("SSH 配置", r"^\s*(?:HostName|Port|IdentityFile)\s+(?P<value>\S+)\s*$", check_ssh_setting),
    rule("SSH 配置", r"(?:ssh[_-]?(?:host|user|port|alias)|remote[_-]?host|server[_-]?(?:host|ip|addr|address))[\"']?\s*(?:[:=]|-eq|-ne|-like)\s*[\"']?(?P<value>[^\s\"',)}]+)", check_ssh_setting, IC),
    rule("SSH 配置", r"-ssh(?:host|port)\s+[\"']?(?P<value>(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}|\d{4,5})" + RIGHT, check_ssh_setting, IC),
    # 配置文件里嵌套的 "host": "..."，最容易跟着项目一起提交。
    rule("服务器地址", LEFT + r"host(?:name)?[\"']?\s*[:=]\s*[\"'](?P<value>(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})[\"']", check_server, IC),
    rule("服务器地址", r"Connection (?:to|closed by|reset by|refused by)\s+(?P<value>(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})", check_server, IC),
    rule("服务器地址", r"(?:https?|wss?|tcp)://(?P<value>[A-Za-z0-9][A-Za-z0-9.-]*):(?!(?:80|443)(?!\d))\d{2,5}", check_server, IC),
    rule("邮箱", r"(?<![A-Za-z0-9._%+-])(?P<local>[A-Za-z0-9._%+-]+)@(?P<domain>(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})" + RIGHT, check_email),
    rule("含用户名的本机路径", r"[A-Za-z]:[\\/]+Users[\\/]+(?P<name>[^\\/\s\"'<>|*?:%$]+)", check_user_path, IC),
    rule("含用户名的本机路径", r"(?<![A-Za-z0-9])/(?:Users|home)/(?P<name>[^\\/\s\"'<>|*?:%$]+)(?=/)", check_user_path),
    rule("手机号", r"(?<![0-9A-Za-z_.])(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}" + RIGHT),
    rule("硬件标识（USB 实例）", r"VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}[^\s\"'\\]*\\+[^\s\"'`，。；）)]+", check_usb),
    rule("硬件标识（MAC 地址）", r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])"),
    rule("IP 地址", r"(?<![0-9A-Za-z_.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Za-z_]|\.\d)", check_ipv4),
    rule("IP 地址", r"(?<![0-9A-Za-z_:.])(?:[0-9A-Fa-f]{0,4}:){3,7}[0-9A-Fa-f]{0,4}(?![0-9A-Za-z_:.])", check_ipv6),
    rule("token 或密码（赋值）", LEFT + r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)[\"']?\s*[:=]\s*(?P<quote>[\"']?)(?P<value>[A-Za-z0-9_\-/.+=!@#$%^&*]{8,})", check_secret, IC),
    rule("token 或密码（赋值）", r"(?:密码|口令|密钥|令牌)\s*(?:是|为)?\s*[:：=]\s*(?P<quote>[\"'`]?)(?P<value>[A-Za-z0-9_\-/.+=!@#$%^&*]{6,})", check_secret),
]


# ---------------------------------------------------------------- 扫描

def scan_text(text, words=()):
    """一行文字里的全部命中。words 是 [(词表行号, 小写的词)]。"""
    hits = []

    def add(category, start, end, value):
        if not any(start < hit.end and hit.start < end for hit in hits):
            hits.append(Hit(category, start, end, value))

    for category, pattern, check in RULES:
        for match in pattern.finditer(text):
            if check is None or check(match):
                add(category, match.start(), match.end(), match.group(0).strip())
    lowered = text.lower()
    for number, word in words:
        at = lowered.find(word)
        while at >= 0:
            # 词表的命中单独记，和别的类别重叠也要报；不保留原文。
            hits.append(Hit(f"自定义词表第 {number} 行", at, at + len(word), None))
            at = lowered.find(word, at + len(word))
    return sorted(hits, key=lambda hit: (hit.start, hit.category))


def mask(value):
    """最多露出前两个字符。"""
    if value is None:
        return "（不显示）"
    return f"{value[:2]}***（共 {len(value)} 个字符）"


def mask_path(path, hits):
    """文件名本身带敏感内容时，把那一段盖住再打印。"""
    for hit in sorted(hits, key=lambda hit: hit.start, reverse=True):
        path = path[:hit.start] + "***" + path[hit.end:]
    return path


def read_text(path):
    """返回文字；二进制文件返回 None。"""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data[:8192]:
        return None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def load_words(path):
    words = []
    for number, line in enumerate(read_text(path).split("\n"), 1):
        word = line.strip()
        if word and not word.startswith("#"):
            words.append((number, word.lower()))
    return words


def scan_tree(root, words=(), max_bytes=5_000_000, exclude=()):
    """返回 (命中, 没扫的文件, 跳过的目录, 扫过的文件数)。命中是 (显示用路径, 行号, Hit)，行号 0 表示文件名。"""
    found, unread, skipped, count = [], [], [], 0
    exclude = {Path(item).resolve() for item in exclude}
    for folder, dirs, files in os.walk(root):
        for name in sorted(set(dirs) & SKIP_DIRS):
            skipped.append((Path(folder) / name).relative_to(root).as_posix())
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            path = Path(folder) / name
            if path.resolve() in exclude:
                continue
            relative = path.relative_to(root).as_posix()
            name_hits = scan_text(relative, words)
            shown = mask_path(relative, name_hits)
            found += [(shown, 0, hit) for hit in name_hits]
            try:
                if path.is_symlink():
                    unread.append((shown, "符号链接"))
                    continue
                if path.stat().st_size > max_bytes:
                    unread.append((shown, "太大"))
                    continue
                text = read_text(path)
            except OSError:
                unread.append((shown, "打不开"))
                continue
            if text is None:
                unread.append((shown, "二进制"))
                continue
            count += 1
            for number, line in enumerate(text.split("\n"), 1):
                found += [(shown, number, hit) for hit in scan_text(line, words)]
    return found, unread, skipped, count


# ---------------------------------------------------------------- 命令行

def build_parser():
    parser = argparse.ArgumentParser(
        prog="check_public.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False)
    parser.add_argument("目录", help="准备公开的目录")
    parser.add_argument("--denylist", metavar="文件", help="自己的词表，每行一个词；# 开头的行不算")
    parser.add_argument("--max-mb", type=float, default=5.0, metavar="N", help="超过这个大小的文件不扫，只列出来（默认 5）")
    parser.add_argument("-h", "--help", action="help", help="显示这段说明")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    root = Path(getattr(args, "目录"))
    if not root.is_dir():
        print(f"找不到目录：{root}", file=sys.stderr)
        return 2
    root = root.resolve()

    words, exclude, denylist_inside = [], [], False
    if args.denylist:
        denylist = Path(args.denylist)
        if not denylist.is_file():
            print(f"找不到词表：{denylist}", file=sys.stderr)
            return 2
        words, exclude = load_words(denylist), [denylist]
        denylist_inside = root in denylist.resolve().parents

    found, unread, skipped, count = scan_tree(root, words, int(args.max_mb * 1_000_000), exclude)
    for shown, number, hit in found:
        where = f"{shown}:{number}" if number else f"{shown}:文件名"
        print(f"{where}  {hit.category}  {mask(hit.value)}")
    if found:
        print()
    print(f"扫了 {count} 个文本文件，词表 {len(words)} 个词，命中 {len(found)} 处。")
    for category, total in Counter(hit.category for _, _, hit in found).most_common():
        print(f"  {category}：{total}")
    if denylist_inside:
        print("词表放在准备公开的目录里面了，会跟着一起公开。请先挪到外面。")
    if skipped:
        print(f"没进这些目录：{'、'.join(skipped)}")
    if unread:
        print(f"下面 {len(unread)} 个文件没扫内容，要人工看：")
        for shown, reason in unread:
            print(f"  {shown}（{reason}）")
    print("这个脚本不看 git 历史，也认不出人名、学校和私有仓库名（写进词表才认得）。命中为 0 也要人工再看一遍。")
    return 1 if found or denylist_inside else 0


if __name__ == "__main__":
    raise SystemExit(main())
