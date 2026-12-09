"""A small WebSocket server side for the NinjaTrader 8 port (SPEC-041): the HTTP upgrade by hand and the frames of RFC 6455, over asyncio streams.

Why by hand: Hokma has to refuse a connection BEFORE reading a byte (an IP that is not allowed, an IP that is blocked), to answer 404 for any path that is not
the AddOn path, to refuse anything that carries an Origin header (a web page, never the AddOn) and to cap the size of a message until the token is proved. A library
reads the request before the application can say no. Only what the AddOn socket needs is here: text messages, ping, close, a size limit and no extensions.

Ws.recv and Ws.send raise WsClosed when the connection is over (with the close code and word of the other end when it said them)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import struct
from dataclasses import dataclass

PATH = "/api/nt8/ws"
ACCEPT_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HEAD = 8192
PRE_AUTH_BYTES = 4096                  # the largest message before the token is proved: a hello and an auth are tiny
MAX_BYTES = 1024 * 1024
CRLF = "\r\n"


class WsClosed(Exception):
    """The connection ended. code and reason are what the other end sent in its close frame, or 1006 and "" when it just went away."""

    def __init__(self, code: int = 1006, reason: str = "") -> None:
        super().__init__(f"closed {code}")
        self.code, self.reason = code, reason


@dataclass
class Request:
    method: str
    path: str
    headers: dict[str, str]


async def read_head(reader: asyncio.StreamReader, timeout: float) -> bytes | None:
    """The request head up to the blank line, or None when it is too long, too slow or the peer left."""
    try:
        data = await asyncio.wait_for(reader.readuntil((CRLF * 2).encode("ascii")), timeout)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError):
        return None
    return data if len(data) <= MAX_HEAD else None


def parse_request(head: bytes) -> Request | None:
    try:
        lines = head.decode("latin-1").split(CRLF)
        method, target, version = lines[0].split(" ")
    except ValueError:
        return None
    if not version.startswith("HTTP/1."):
        return None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
    return Request(method, target.split("?", 1)[0], headers)


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + ACCEPT_GUID).encode("ascii")).digest()).decode("ascii")


async def _answer(writer: asyncio.StreamWriter, status: str) -> None:
    try:
        writer.write(f"HTTP/1.1 {status}{CRLF}Content-Length: 0{CRLF}Connection: close{CRLF}{CRLF}".encode("ascii"))
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    try:
        writer.close()
    except (ConnectionError, OSError):
        pass


async def upgrade(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float) -> "Ws | None":
    """Answer the HTTP request: 101 and a Ws for GET on the AddOn path with a WebSocket upgrade; 404 for any other path; 403 for a request with an Origin
    (a web page); 400 for the rest. None when the connection was answered and closed."""
    head = await read_head(reader, timeout)
    request = parse_request(head) if head else None
    if request is None:
        await _answer(writer, "400 Bad Request")
        return None
    if request.path != PATH:
        await _answer(writer, "404 Not Found")
        return None
    if "origin" in request.headers:
        await _answer(writer, "403 Forbidden")
        return None
    h = request.headers
    if (request.method != "GET" or not h.get("sec-websocket-key") or h.get("sec-websocket-version") != "13" or "websocket" not in h.get("upgrade", "").lower()
            or "upgrade" not in h.get("connection", "").lower()):
        await _answer(writer, "400 Bad Request")
        return None
    writer.write((f"HTTP/1.1 101 Switching Protocols{CRLF}Upgrade: websocket{CRLF}Connection: Upgrade{CRLF}Sec-WebSocket-Accept: "
                  + accept_key(h["sec-websocket-key"]) + CRLF + CRLF).encode("ascii"))
    await writer.drain()
    return Ws(reader, writer)


class Ws:
    """One upgraded connection. Messages are text. The size limit starts small and the caller raises it once the client proved the token."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer
        self.max_bytes = PRE_AUTH_BYTES
        self._closed = False
        self._write_lock = asyncio.Lock()

    @property
    def closed(self) -> bool:
        return self._closed

    async def _read(self, count: int) -> bytes:
        try:
            return await self._reader.readexactly(count)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            self._closed = True
            raise WsClosed() from None

    async def recv(self) -> str:
        """The next text message. Pings are answered; a close frame ends it with WsClosed(code, reason)."""
        message = b""
        started = False
        is_text = True
        while True:
            head = await self._read(2)
            fin, opcode = bool(head[0] & 0x80), head[0] & 0x0F
            if head[0] & 0x70 or not head[1] & 0x80:                       # reserved bits, or a client frame that is not masked
                await self.close(1002, "protocol_error")
                raise WsClosed(1002, "protocol_error")
            length = head[1] & 0x7F
            if length == 126:
                (length,) = struct.unpack(">H", await self._read(2))
            elif length == 127:
                (length,) = struct.unpack(">Q", await self._read(8))
            if opcode >= 8 and (not fin or length > 125):
                await self.close(1002, "protocol_error")
                raise WsClosed(1002, "protocol_error")
            if length > self.max_bytes or len(message) + length > self.max_bytes:
                await self.close(1009, "message_too_large")
                raise WsClosed(1009, "message_too_large")
            mask = await self._read(4)
            payload = bytearray(await self._read(length)) if length else bytearray()
            for i in range(length):
                payload[i] ^= mask[i & 3]
            if opcode == 8:
                code = struct.unpack(">H", bytes(payload[:2]))[0] if len(payload) >= 2 else 1005
                await self.close(code if code != 1005 else 1000, "")
                raise WsClosed(code, bytes(payload[2:]).decode("utf-8", "replace"))
            if opcode == 9:
                await self._frame(0xA, bytes(payload))
                continue
            if opcode == 0xA:
                continue
            if opcode in (1, 2):
                if started:
                    await self.close(1002, "protocol_error")
                    raise WsClosed(1002, "protocol_error")
                started = True
                is_text = opcode == 1
            elif opcode != 0 or not started:
                await self.close(1002, "protocol_error")
                raise WsClosed(1002, "protocol_error")
            message += bytes(payload)
            if fin:
                if not is_text:
                    message, started = b"", False
                    continue
                try:
                    return message.decode("utf-8")
                except UnicodeDecodeError:
                    await self.close(1007, "bad_text")
                    raise WsClosed(1007, "bad_text") from None

    async def _frame(self, opcode: int, payload: bytes) -> None:
        if len(payload) < 126:
            head = bytes([0x80 | opcode, len(payload)])
        elif len(payload) <= 0xFFFF:
            head = bytes([0x80 | opcode, 126]) + struct.pack(">H", len(payload))
        else:
            head = bytes([0x80 | opcode, 127]) + struct.pack(">Q", len(payload))
        try:
            async with self._write_lock:
                self._writer.write(head + payload)
                await self._writer.drain()
        except (ConnectionError, OSError):
            self._closed = True
            raise WsClosed() from None

    async def send(self, text: str) -> None:
        if self._closed:
            raise WsClosed()
        await self._frame(1, text.encode("utf-8"))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Send the close frame (code and a short word) and shut the socket. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        try:
            payload = struct.pack(">H", code) + reason.encode("utf-8")[:123]
            async with self._write_lock:
                self._writer.write(bytes([0x88, len(payload)]) + payload)
                await self._writer.drain()
        except (ConnectionError, OSError):
            pass
        try:
            self._writer.close()
        except (ConnectionError, OSError):
            pass
