"""Who is on the other end of the AddOn socket (SPEC-038, wire contract v2, amendment A5): before Hokma shows a pairing request it checks that the client of the
exact TCP connection is a NinjaTrader.exe process of the same Windows user. The TCP port number of the client is turned into the owner process with the Windows table of
TCP connections (`GetExtendedTcpTable`), and that process into its executable and its user. When anything cannot be worked out the answer is no.

The pure part (`owning_pid`, `is_ninjatrader`) is tested on any system; the part that reads Windows only runs on Windows."""
from __future__ import annotations

import logging
import ntpath
import socket
import struct
import sys
from collections.abc import Callable

log = logging.getLogger("hokma.nt8")

LOOPBACK = "127.0.0.1"
LOOPBACK_DWORD = struct.unpack("<I", socket.inet_aton(LOOPBACK))[0]
EXECUTABLE = "ninjatrader.exe"
_ROW = struct.Struct("<6I")          # MIB_TCPROW_OWNER_PID: state, local addr, local port, remote addr, remote port, owning pid


def owning_pid(table: bytes, client_port: int, server_port: int) -> int | None:
    """The pid that owns the CLIENT end of a loopback connection, from the bytes of a MIB_TCPTABLE_OWNER_PID (a count of rows, then the rows): the row whose
    local endpoint is 127.0.0.1:client_port and whose remote endpoint is 127.0.0.1:server_port. None when there is no such row, or more than one pid for it."""
    if len(table) < 4:
        return None
    (count,) = struct.unpack_from("<I", table, 0)
    found: set[int] = set()
    for index in range(min(count, (len(table) - 4) // _ROW.size)):
        _state, local_addr, local_port, remote_addr, remote_port, pid = _ROW.unpack_from(table, 4 + index * _ROW.size)
        if (local_addr == LOOPBACK_DWORD and remote_addr == LOOPBACK_DWORD and socket.ntohs(local_port & 0xFFFF) == client_port
                and socket.ntohs(remote_port & 0xFFFF) == server_port):
            found.add(pid)
    return found.pop() if len(found) == 1 else None


def is_ninjatrader(image_path: str) -> bool:
    """True for the executable of NinjaTrader 8, by its file name."""
    return ntpath.basename(image_path or "").lower() == EXECUTABLE


# ------------------------------------------------------------------------------------------------------------- Windows
# Every call below is declared with its argument and result types: without them ctypes passes a Python int as a 32 bit C int, and a handle or a pointer of a
# 64 bit Windows would be cut. Each function opens what it needs and closes it in a finally.

TOKEN_QUERY = 0x0008
TOKEN_USER = 1                                  # TOKEN_INFORMATION_CLASS: TokenUser
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000     # enough for the image name and the token of a process of the same user, even an elevated one
ERROR_INSUFFICIENT_BUFFER = 122
TCP_TABLE_OWNER_PID_ALL = 5
AF_INET = 2


class PeerError(OSError):
    """A step of the Windows check failed. `code` is one of the codes of REASONS; the text of the system error is never kept."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _kernel():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    return kernel


def _advapi():
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    return advapi


def _tcp_table() -> bytes:
    """The table of IPv4 TCP connections with the pid that owns each one (MIB_TCPTABLE_OWNER_PID, all states)."""
    import ctypes
    from ctypes import wintypes

    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    iphlpapi.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    for _attempt in range(5):                                           # the table can grow between the two calls
        buffer = ctypes.create_string_buffer(size.value) if size.value else None
        status = iphlpapi.GetExtendedTcpTable(buffer, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
        if status == 0 and buffer is not None:
            return bytes(buffer.raw[: size.value])
        if status != ERROR_INSUFFICIENT_BUFFER:                         # anything else is a real failure, not "ask again with the size it gave"
            break
    raise PeerError("table_unreadable")


def _open_process(kernel, pid: int):
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        raise PeerError("process_unreadable")                           # it ended, or it runs at a level Hokma cannot query (NinjaTrader as administrator?)
    return handle


def _image_path(pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel = _kernel()
    handle = _open_process(kernel, pid)
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            raise PeerError("process_unreadable")
        return buffer.value
    finally:
        kernel.CloseHandle(handle)


def sid_of_process_handle(kernel, handle) -> str:
    """The SID of the user of the process behind `handle` ("S-1-5-21-..."), from its token."""
    import ctypes
    from ctypes import wintypes

    advapi = _advapi()
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
        raise PeerError("process_unreadable")
    try:
        size = wintypes.DWORD(0)
        advapi.GetTokenInformation(token, TOKEN_USER, None, 0, ctypes.byref(size))              # ask for the size: it fails with ERROR_INSUFFICIENT_BUFFER, on purpose
        if size.value < ctypes.sizeof(ctypes.c_void_p):
            raise PeerError("process_unreadable")
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, TOKEN_USER, buffer, size, ctypes.byref(size)):
            raise PeerError("process_unreadable")
        sid_pointer = ctypes.c_void_p.from_buffer(buffer).value                                   # TOKEN_USER starts with the pointer to the SID, inside `buffer`
        if not sid_pointer:
            raise PeerError("process_unreadable")
        text = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
            raise PeerError("process_unreadable")
        try:
            return str(text.value)
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.CloseHandle(token)


def _process_sid(pid: int) -> str:
    kernel = _kernel()
    handle = _open_process(kernel, pid)
    try:
        return sid_of_process_handle(kernel, handle)
    finally:
        kernel.CloseHandle(handle)


def current_user_sid() -> str:
    """The SID of the user Hokma runs as (the pseudo handle of the current process needs no closing)."""
    kernel = _kernel()
    return sid_of_process_handle(kernel, kernel.GetCurrentProcess())


# ------------------------------------------------------------------------------------------------------------------- the answer

REASONS = {
    "ok": "The client is NinjaTrader of this Windows user.",
    "not_loopback": "The AddOn did not connect from this computer (127.0.0.1).",
    "not_windows": "Hokma checks the AddOn on Windows only: this system is not Windows.",
    "table_unreadable": "Hokma could not read the list of network connections of Windows.",
    "no_connection_row": "Hokma could not find the connection of the AddOn in the list of Windows (a firewall or a proxy in between?).",
    "process_unreadable": "Hokma could not look at the process of the AddOn (NinjaTrader as administrator while Hokma is not, or the other way round?).",
    "not_ninjatrader": "The program that connected is not NinjaTrader.exe.",
    "other_user": "NinjaTrader runs as another Windows user than Hokma.",
    "own_user_unreadable": "Hokma could not read its own Windows user.",
    "no_peer_address": "The connection has no address to check.",
    "check_failed": "The check of the AddOn failed unexpectedly (see the log of Hokma).",
    "refused": "The check of the AddOn refused it.",
}


def hint(code: str | None) -> str | None:
    """A short English sentence for a reason code of `check_client`; None for a code it does not know. It carries no name, path, pid or SID."""
    return REASONS.get(code) if code else None


def check_client(client_host: str, client_port: int, server_port: int,
                 *, table: Callable[[], bytes] | None = None, image: Callable[[int], str] | None = None, sid: Callable[[int], str] | None = None,
                 own_sid: Callable[[], str] | None = None) -> str:
    """`ok` only when the client of this loopback connection is a NinjaTrader.exe process of the same Windows user as Hokma; otherwise the code of the first
    thing that failed (a key of REASONS). What cannot be worked out is never `ok`. The readers are replaceable for the tests; by default they are the ones
    of Windows, and on any other system the answer is `not_windows`."""
    if client_host != LOOPBACK:
        return "not_loopback"
    if (table is None or image is None or sid is None or own_sid is None) and sys.platform != "win32":
        return "not_windows"
    try:
        pid = owning_pid((table or _tcp_table)(), client_port, server_port)
        if pid is None:
            return "no_connection_row"
        path = (image or _image_path)(pid)
        if not is_ninjatrader(path):
            return "not_ninjatrader"
        try:
            ours = (own_sid or current_user_sid)()
        except (OSError, ImportError, ValueError):
            return "own_user_unreadable"
        return "ok" if (sid or _process_sid)(pid) == ours else "other_user"
    except PeerError as error:
        log.info("the client of the AddOn socket could not be identified: %s", error.code)
        return error.code
    except (OSError, ImportError, ValueError):
        log.info("the client of the AddOn socket could not be identified")
        return "process_unreadable"


def verify_client(client_host: str, client_port: int, server_port: int, **readers: Callable) -> bool:
    """True only when `check_client` says ok."""
    return check_client(client_host, client_port, server_port, **readers) == "ok"
