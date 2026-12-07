"""蜗壳杀 v0.9 局域网服务器，Python 3.9+，仅用标准库。

沿用 ustc-sanguosha 的联机框架：按房间加锁、命令与机器人回合的事务回滚、
兜底 500 响应、按 IP 限制建房频率，并完整实现 112 张牌的 v0.9 规则。
"""

import argparse
import copy
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import mimetypes
from pathlib import Path
import re
import secrets
import socket
import threading
import time
import traceback
import unicodedata
from urllib.parse import urlsplit
import webbrowser

from game import GameError, Room, require
from rules import CATALOG, IDENTITIES, MAX_PLAYERS, MIN_PLAYERS, ROLES


STATIC = Path(__file__).with_name("static").resolve()
VERSION = "0.9.0"
PROTOCOL = 6
DEFAULT_PORT = 8000
PROTOCOL_HEADER = "X-Campus-Protocol"
MIME_OVERRIDES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2",
                  ".webp": "image/webp", ".svg": "image/svg+xml"}
ROOM_LIMIT = 80
ROOM_TTL = 30 * 60
CREATE_LIMIT = 20
CREATE_WINDOW = 60
CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_RE = re.compile(f"[{CODE_CHARS}]{{4}}")
LOCAL_SUBNETS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
SHARED_SUBNET = ipaddress.ip_network("100.64.0.0/10")
BENCHMARK = ipaddress.ip_network("198.18.0.0/15")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "font-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")


def clean_name(text, default, limit):
    require(isinstance(text, str), "名称格式不正确。")
    text = unicodedata.normalize("NFC", text.strip())
    require(len(text) <= limit and not any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in text),
            f"名称不能超过 {limit} 个字符，也不能含有控制符。")
    return text or default


def restore(room, snapshot):
    # Keep the same Room object: registry references and the per-room lock stay valid.
    room.__dict__.clear()
    room.__dict__.update(snapshot.__dict__)


def internal_error():
    return GameError("服务器处理该操作时出错，已回滚到操作前状态，请重试。", 500)


def due(room, now):
    # Same predicate as Room.tick: snapshotting an idle tick would waste ~1ms per room.
    if room.status != "playing" or room.paused:
        return False
    p = room.player(room.driver())
    return p is not None and (now >= room.deadline or (p.bot and now >= room.bot_at))


class RateLimiter:
    def __init__(self, limit, window, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.hits = {}
        self.lock = threading.Lock()

    def allow(self, key):
        now = self.clock()
        with self.lock:
            stamps = [t for t in self.hits.get(key, ()) if now - t < self.window]
            if len(stamps) >= self.limit:
                self.hits[key] = stamps
                return False
            self.hits[key] = stamps + [now]
            if len(self.hits) > 4096:
                self.hits = {k: v for k, v in self.hits.items() if now - v[-1] < self.window}
            return True


class Lobby:
    """self.lock guards only the registries; each room has its own lock in self.locks.

    Lock order is one-way: a room lock is never held while acquiring self.lock,
    and two room locks are never nested, so the three locks cannot deadlock.
    """

    def __init__(self, addresses=(), clock=time.monotonic):
        self.addresses = list(addresses)
        self.clock = clock
        self.rooms = {}
        self.locks = {}
        self.lock = threading.RLock()

    def registered(self, code, room):
        # Atomic dict read: detects a room reaped between lookup and locking.
        return self.rooms.get(code) is room

    def tick(self):
        with self.lock:
            entries = list(self.rooms.items())
        now = self.clock()
        doomed = []
        for code, room in entries:
            lock = self.locks.get(code)
            if lock is None:
                continue
            with lock:
                if not self.registered(code, room):
                    continue
                if not any(now - p.seen <= ROOM_TTL for p in room.humans()):
                    doomed.append((code, room))
                    continue
                if room.status == "waiting" and any(p.online(now) for p in room.humans()):
                    for p in room.humans():
                        if now - p.seen > 150:
                            room.leave(p, now)
                snapshot = copy.deepcopy(room) if due(room, now) else None
                try:
                    room.tick(now)
                except Exception:
                    # A bot fault must not freeze the room or kill the clock thread.
                    if snapshot is not None:
                        restore(room, snapshot)
                    traceback.print_exc()
        if doomed:
            with self.lock:
                for code, room in doomed:
                    if self.registered(code, room):
                        del self.rooms[code]
                        self.locks.pop(code, None)

    def listing(self):
        with self.lock:
            entries = list(self.rooms.items())
        now = self.clock()
        listed, online = [], 0
        for code, room in reversed(entries):
            lock = self.locks.get(code)
            if lock is None:
                continue
            with lock:
                if not self.registered(code, room):
                    continue
                if (not room.practice and room.status == "waiting" and room.host
                        and room.player(room.host).online(now)):
                    listed.append({"code": room.code, "name": room.name, "size": room.size,
                                   "count": len(room.players), "mode": room.mode,
                                   "host": room.player(room.host).name})
                online += sum(p.online(now) for p in room.humans())
        return {"rooms": listed, "online": online, "addresses": self.addresses,
                "protocol": PROTOCOL, "version": VERSION}

    def command(self, path, params):
        now = self.clock()
        if path == "create":
            with self.lock:
                practice = params.get("practice", False)
                size = params.get("size", 2)
                require(type(practice) is bool and type(size) is int and MIN_PLAYERS <= size <= MAX_PLAYERS,
                        "请选择 2 到 8 个席位。")
                mode = params.get("mode", "identity" if size >= 4 else "free")
                require(mode in ("free", "identity") and (mode != "identity" or size in IDENTITIES),
                        "身份局支持 4 到 8 人；人数不足时请选择自由对战。")
                require(len(self.rooms) < ROOM_LIMIT, "服务器房间数量已达上限。", 503)
                name = clean_name(params.get("name", ""), "科大同窗", 12)
                room_name = clean_name(params.get("title", ""), "蜗壳论剑", 24) if not practice else "人机练习"
                kick = params.get("kick", True)
                require(type(kick) is bool, "踢人权限设置不正确。")
                code = "".join(secrets.choice(CODE_CHARS) for _ in range(4))
                while code in self.rooms:
                    code = "".join(secrets.choice(CODE_CHARS) for _ in range(4))
                room = Room(code, room_name, size, practice, mode=mode, kick=kick and not practice)
                p = room.add(name, now)
                if practice:
                    for bot in ("陪练·青衫", "陪练·子衿", "陪练·松风", "陪练·星图", "陪练·澄水",
                                "陪练·遥山", "陪练·晚照")[:size - 1]:
                        room.add(bot if bot != p.name else bot + "（电脑）", now, bot=True)
                self.rooms[code] = room
                self.locks[code] = threading.RLock()
                return {"auth": {"code": code, "token": p.token}, "state": room.view(p, now)}

        code = params.get("code")
        require(isinstance(code, str) and CODE_RE.fullmatch(code) is not None, "请输入四位房间号。")
        with self.lock:
            room = self.rooms.get(code)
            lock = self.locks.get(code)
        require(room is not None and lock is not None, "找不到房间，请核对地址和房间号。", 404)
        dropped = False
        with lock:
            require(self.registered(code, room), "房间已回收，请重新创建。", 404)
            p = None
            if path != "join":
                token = params.get("token")
                p = next((q for q in room.humans() if isinstance(token, str) and token == q.token), None)
                if p is None and isinstance(token, str) and token in room.kicked:
                    raise GameError("你被房主请出了房间。", 403, code="kicked")
                require(p, "座位已失效，请重新加入房间。", 401)
            snapshot = copy.deepcopy(room) if path != "state" or due(room, now) else None
            try:
                if path == "join":
                    require(not room.practice, "人机练习房不能加入。", 409)
                    occupied = {q.name for q in room.players}
                    default_name = next((candidate for n in range(2, MAX_PLAYERS + 2)
                                         if (candidate := f"同窗 {n}") not in occupied), "新同窗")
                    name = clean_name(params.get("name", ""), default_name, 12)
                    p = room.add(name, now)
                    result = {"auth": {"code": code, "token": p.token}, "state": room.view(p, now)}
                else:
                    p.seen = now
                    room.tick(now)
                    if path == "hero":
                        room.choose_hero(p, params.get("hero"))
                    elif path == "assign":
                        room.assign(p, now)
                    elif path == "ready":
                        room.set_ready(p, params.get("ready"))
                    elif path == "addbot":
                        room.add_bot(p, now)
                    elif path == "removebot":
                        room.remove_bot(p, params.get("player"), now)
                    elif path == "kick":
                        room.kick(p, params.get("player"), now)
                    elif path == "start":
                        room.start(p, now)
                    elif path == "reset":
                        room.reset(p)
                    elif path == "act":
                        room.act(p, params, now)
                    elif path == "chat":
                        room.say(p, params.get("text"), now)
                    elif path == "pause":
                        room.pause(p, now)
                    elif path == "seat":
                        room.choose_seat(p, params.get("seat"))
                    elif path == "leave":
                        room.leave(p, now)
                        dropped = not room.humans()
                        result = {"left": True}
                    if path != "leave":
                        result = {"state": room.view(p, now)}
            except GameError:
                # A rejected command must leave no trace, including a half-finished bot tick.
                if snapshot is not None:
                    restore(room, snapshot)
                raise
            except Exception:
                if snapshot is not None:
                    restore(room, snapshot)
                traceback.print_exc()
                raise internal_error() from None
        if dropped:
            with self.lock:
                if self.registered(code, room):
                    del self.rooms[code]
                    self.locks.pop(code, None)
        return result


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, address, handler, static_dir=STATIC):
        # A running game continues to serve the bundle it started with, even
        # if someone extracts a newer release over the source directory.
        root = static_dir.resolve()
        self.assets = {}
        for file in root.rglob("*"):
            if not file.is_file() or not file.resolve().is_relative_to(root):
                continue
            key = file.relative_to(root).as_posix()
            mime = MIME_OVERRIDES.get(file.suffix, mimetypes.types_map.get(file.suffix, "application/octet-stream"))
            self.assets[key] = (file.read_bytes(), mime)
        self.creates = RateLimiter(CREATE_LIMIT, CREATE_WINDOW)
        super().__init__(address, handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    timeout = 6
    server_version = "Wokesha"
    sys_version = ""

    def log_message(self, format, *args):
        # Poll traffic is intentionally quiet; do not log private state or tokens.
        if not self.path.startswith("/api/") and self.path != "/health":
            super().log_message(format, *args)

    def reply(self, payload, status, mime, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def json_reply(self, result, status=200):
        self.reply(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                   status, "application/json; charset=utf-8")

    def fail_safely(self):
        # Last resort: always answer, never drop the connection without a status.
        traceback.print_exc()
        try:
            self.json_reply({"error": "服务器内部错误，请稍后重试。"}, 500)
        except Exception:
            pass

    def do_GET(self):
        try:
            target = urlsplit(self.path)
            path = target.path
            if path == "/health":
                self.json_reply({"ok": True, "protocol": PROTOCOL, "version": VERSION})
                return
            if path == "/api/lobby":
                self.json_reply(self.server.lobby.listing())
                return
            if path == "/api/catalog":
                self.json_reply({"protocol": PROTOCOL, "version": VERSION, "catalog": CATALOG,
                                 "seats": {"min": MIN_PLAYERS, "max": MAX_PLAYERS}, "roles": ROLES,
                                 "identities": IDENTITIES})
                return
            if path == "/catalog.json":
                self.json_reply(CATALOG)
                return
            relative = "index.html" if path == "/" else path.lstrip("/")
            asset = self.server.assets.get(relative)
            if asset is None:
                self.json_reply({"error": "找不到此页面。"}, 404)
                return
            payload, mime = asset
            cache = "public, max-age=3600" if relative.startswith("art/") and target.query == f"v={PROTOCOL}" else "no-cache"
            self.reply(payload, 200, mime, cache)
        except Exception:
            self.fail_safely()

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path
        actions = ("create", "join", "state", "hero", "assign", "ready", "start", "act", "reset", "leave", "addbot", "removebot", "kick", "chat", "pause", "seat")
        if path not in {f"/api/{a}" for a in actions}:
            self.json_reply({"error": "找不到此操作。"}, 404)
            return
        if self.headers.get(PROTOCOL_HEADER) != str(PROTOCOL):
            self.json_reply({"code": "version_mismatch", "protocol": PROTOCOL,
                             "error": "网页与服务器版本不一致。请刷新，或重新打开新版启动器给出的地址。"}, 409)
            return
        try:
            if path == "/api/create":
                ip = self.client_address[0]
                # Loopback is exempt so one-machine demos and tests are never throttled.
                if not ipaddress.ip_address(ip).is_loopback and not self.server.creates.allow(ip):
                    self.json_reply({"error": "创建房间过于频繁，请一分钟后重试。"}, 429)
                    return
            require(self.headers.get_content_type() == "application/json", "请使用网页游戏客户端。", 415)
            length = int(self.headers.get("Content-Length", "0"))
            require(1 <= length <= 8192, "请求大小不正确。", 413)
            params = json.loads(self.rfile.read(length).decode("utf-8"))
            require(isinstance(params, dict), "请求格式不正确。")
            # Reject explicit non-UTF-8 (e.g. escaped unpaired surrogates) anywhere in the request.
            json.dumps(params, ensure_ascii=False).encode("utf-8")
            self.json_reply(self.server.lobby.command(path.rsplit("/", 1)[-1], params))
        except GameError as e:
            self.json_reply({"error": str(e), **({"code": e.code} if e.code else {})}, e.status)
        except (ValueError, UnicodeError, TimeoutError, RecursionError):
            self.json_reply({"error": "请求内容无法读取。"}, 400)
        except Exception:
            self.fail_safely()


def lan_urls(host, port):
    if host.startswith("127."):
        return []
    addresses = []
    if host != "0.0.0.0":
        addresses.append(host)
    else:
        # Connecting a UDP socket chooses the interface without sending a packet.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.connect(("192.0.2.1", 9))
                addresses.append(sock.getsockname()[0])
            except OSError:
                pass
        try:
            addresses.extend(socket.gethostbyname_ex(socket.gethostname())[2])
        except OSError:
            pass
    unique = list(dict.fromkeys(ipaddress.IPv4Address(ip) for ip in addresses))
    # Prefer typical LAN addresses, then shared addressing used on some campus networks.
    unique.sort(key=lambda ip: 0 if any(ip in subnet for subnet in LOCAL_SUBNETS)
                else 1 if ip in SHARED_SUBNET else 2)
    return [f"http://{ip}:{port}" for ip in unique
            if not (ip.is_loopback or ip.is_unspecified or (host == "0.0.0.0" and ip in BENCHMARK))]


def open_server(host, port=None, allow_fallback=False, default_port=DEFAULT_PORT):
    def bind(candidate):
        # Some older Windows servers enabled SO_REUSEADDR on a wildcard
        # socket; a narrower bind can otherwise mask that existing listener.
        if candidate and (host == "0.0.0.0" or ipaddress.IPv4Address(host).is_loopback):
            local = "127.0.0.1" if host == "0.0.0.0" else host
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                if probe.connect_ex((local, candidate)) == 0:
                    raise OSError(errno.EADDRINUSE, f"{local}:{candidate} 已有服务在监听")
        return Server((host, candidate), Handler)

    requested = default_port if port is None else port
    try:
        return bind(requested), False
    except OSError:
        if not allow_fallback or port is not None:
            raise
        # Only the interactive launcher falls back. The printed and opened URL
        # always uses the actual port and never reuses the old game process.
        for alternate in (default_port + 1, 0):
            if alternate > 65535:
                continue
            try:
                return bind(alternate), True
            except OSError:
                if not alternate:
                    raise
        raise


def main():
    parser = argparse.ArgumentParser(description="蜗壳杀 · 科大风云 局域网服务器 v0.9")
    parser.add_argument("--host", type=ipaddress.IPv4Address, default=ipaddress.IPv4Address("0.0.0.0"), help="监听地址")
    parser.add_argument("--port", type=int, help="监听端口（默认 8000）")
    parser.add_argument("--open", action="store_true", help="启动时打开浏览器")
    args = parser.parse_args()
    host = str(args.host)
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("端口必须在 0 到 65535 之间。")
    try:
        server, switched = open_server(host, args.port, allow_fallback=args.open)
    except OSError as exc:
        port = args.port if args.port is not None else DEFAULT_PORT
        parser.exit(1, f"无法监听 {host}:{port}：{exc}\n若旧版仍在运行，请结束旧对局后关闭旧窗口，或指定 --port 8080。\n")
    with server:
        port = server.server_address[1]
        local = f"http://{('127.0.0.1' if host == '0.0.0.0' else host)}:{port}"
        addresses = lan_urls(host, port)
        server.lobby = Lobby(addresses)
        stop = threading.Event()

        def clock_loop():
            while not stop.wait(0.24):
                try:
                    server.lobby.tick()
                except Exception:
                    traceback.print_exc()

        threading.Thread(target=clock_loop, daemon=True).start()
        print(f"蜗壳杀 · 科大风云 v{VERSION}", flush=True)
        if switched:
            print(f"默认端口 {DEFAULT_PORT} 不可用。本次将打开新地址（端口 {port}），旧窗口不受影响。", flush=True)
        print(f"本机访问：{local}", flush=True)
        for addr in addresses:
            print(f"局域网访问：{addr}", flush=True)
        if not addresses and host == "0.0.0.0":
            print("没有自动找到局域网地址，请查看本机的 IPv4 地址。", flush=True)
        print("保持本窗口打开。按 Ctrl+C 停止服务器。", flush=True)
        if args.open:
            threading.Thread(target=webbrowser.open, args=(local,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    main()
