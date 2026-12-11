"""IB Gateway on this computer: find it, download and start its installer, open it and say in which state it is.

Hokma never types the password or the second factor of IBKR: the owner does it in the window of IB Gateway. Nothing here goes through a
shell (every process is started from a list of arguments) and nothing here prints or logs a path, an account or a user.

States of `status` (the Gateway side only; the session reports its own state through `SourceStatus`):
  not_installed   no IB Gateway found in the usual folders and nothing listens on the ports
  closed          installed, not running
  api_off         the process runs but the API port for the chosen mode is closed (the API is off or still starting)
  read_only       the port answers but IBKR refused an order because the API is read only (see PROTOCOL.md: code unverified)
  wrong_mode      the OTHER mode's port answers (Gateway signed in to paper while Hokma is on live, or the reverse)
  wrong_account   the port answers but Gateway is signed in to another account than the saved one
  ready           the port answers, nothing is wrong

The default folders and the silent installer mode are unverified (PROTOCOL.md section 7): the installer window is opened and the owner follows it.
Everything that touches the machine can be replaced (`Runner`, the downloader, the port probe, the folders) so a test never starts a program.
"""
import logging
import os
import platform
import re
import json
import socket
import stat
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from hokma.broker.ibkr.session import LOOPBACK, WRONG_ACCOUNT
from hokma.core import tls
from hokma.core.proc import spawn_kwargs
from hokma.core.config import hokma_data_dir
from hokma.market.providers import get_catalog

log = logging.getLogger("hokma.broker.ibkr.gateway")

KIND = "ibkr"
STATES = ("not_installed", "closed", "api_off", "read_only", "wrong_mode", "wrong_account", "ready")
INSTALL_STATES = ("idle", "downloading", "opened", "failed")
DOWNLOAD_HOST = "download2.interactivebrokers.com"
MAX_INSTALLER_BYTES = 800 * 1024 * 1024
MIN_INSTALLER_BYTES = 1024
CHUNK = 1024 * 1024
MAX_REDIRECTS = 5
PUBLISHER = "Interactive Brokers"
VERIFY_SECONDS = 20
INSTALLER, PROGRAM = "installer", "program"

NOT_INSTALLED_CODE = "connections.ibkr_not_installed"
DOWNLOAD_FAILED_CODE = "connections.ibkr_download_failed"
OPEN_FAILED_CODE = "connections.ibkr_open_failed"


class GatewayError(Exception):
    """`code` is a `connections.*` catalog code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------------------------------------------------ the machine


def system_key(system: str | None = None, machine: str | None = None) -> str | None:
    """The key of `gateway.download` in providers.json for this computer, or None for a system IBKR has no installer for."""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    if system.startswith("win"):
        return "windows"
    if system == "linux":
        return "linux"
    if system == "darwin":
        return "macos_arm" if machine in ("arm64", "aarch64") else "macos_intel"
    return None


class Runner:
    """Starts and looks for programs. Always a list of arguments, never a shell."""

    def __init__(self) -> None:
        self._children: list[subprocess.Popen] = []

    def spawn(self, args: list[str]) -> None:
        """Start a program and let it live on its own (its window is the owner's, not Hokma's)."""
        child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,   # noqa: S603
                                 shell=False, close_fds=True, **spawn_kwargs(detached=True))
        self._children = [c for c in self._children if c.poll() is None] + [child]

    def running(self) -> bool:
        """True when a program of IB Gateway is running now: one this Runner started, or one the system lists (unverified process names)."""
        if any(c.poll() is None for c in self._children):
            return True
        if os.name == "nt":
            args = ["tasklist", "/FI", "IMAGENAME eq ibgateway.exe", "/NH"]
        else:
            args = ["pgrep", "-f", "-i", "ibgateway|ib gateway"]
        try:
            done = subprocess.run(args, capture_output=True, text=True, timeout=3, shell=False,   # noqa: S603
                                  **spawn_kwargs())
        except (OSError, subprocess.SubprocessError):
            return False
        return "ibgateway" in done.stdout.lower() if os.name == "nt" else done.returncode == 0


def port_open(port: int, timeout: float = 0.4) -> bool:
    """True when something listens on this port on this computer."""
    try:
        with socket.create_connection((LOOPBACK, port), timeout=timeout):
            return True
    except OSError:
        return False


def _allowed(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == DOWNLOAD_HOST


def _opener():
    """An opener on Hokma's certificate rules that never follows a redirect by itself: each hop is checked in `download`."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    return tls.opener(_NoRedirect())


def download(url: str, destination: Path) -> None:
    """The installer from the address fixed in providers.json, on Hokma's own certificate rules (`hokma.core.tls`). Every address on the way
    (the first and each redirect) must be https on the host of Interactive Brokers, or nothing is written. Written to a temporary name and
    renamed when whole. Raises OSError when it cannot be had."""
    import urllib.error
    import urllib.request

    if not _allowed(url):
        raise OSError("address not allowed")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(destination.name + ".part")
    opener = _opener()
    total = 0
    try:
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            request = urllib.request.Request(current, headers={"User-Agent": "Hokma"})
            try:
                response = opener.open(request, timeout=30)
            except urllib.error.HTTPError as error:
                location = error.headers.get("Location") if error.code in (301, 302, 303, 307, 308) and error.headers else None
                if not location:
                    raise
                current = urljoin(current, location)
                if not _allowed(current):
                    raise OSError("address not allowed") from None
                continue
            break
        else:
            raise OSError("too many redirects")
        with response, open(temp, "wb") as out:
            while True:
                block = response.read(CHUNK)
                if not block:
                    break
                total += len(block)
                if total > MAX_INSTALLER_BYTES:
                    raise OSError("installer too large")
                out.write(block)
        os.replace(temp, destination)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def parse_dn(text: str) -> dict[str, str]:
    """A distinguished name as `key=value, key=value` (values may be in double quotes and hold commas) into a dict of lower case keys.
    A key that appears twice makes the name ambiguous: the result is empty."""
    fields: dict[str, str] = {}
    for part in re.findall(r'\s*([A-Za-z][A-Za-z0-9.]*)=("(?:[^"]|"")*"|[^,]*)\s*(?:,|$)', text.strip()):
        key, value = part[0].lower(), part[1]
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = value[1:-1].replace('""', '"')
        if key in fields:
            return {}
        fields[key] = value.strip()
    return fields


def plain_path(path: Path) -> bool:
    """No part of the path is a link (symbolic link or junction): each part is looked at without following it, and the path must equal its own
    resolution. A planted link cannot send the check to one file and the start to another."""
    try:
        absolute = Path(os.path.abspath(path))
        node = absolute
        while True:
            if stat.S_ISLNK(node.lstat().st_mode) or getattr(node.lstat(), "st_reparse_tag", 0):
                return False
            if node.parent == node:
                break
            node = node.parent
        return os.path.normcase(os.path.realpath(absolute)) == os.path.normcase(str(absolute))
    except OSError:
        return False


def _windows_signature(path: Path, signers: dict) -> bool:
    """Authenticode valid and the signer exactly the certificate subject IBKR uses (names, country, registration number) from an issuer of DigiCert.
    Only the lines STATUS=, SUBJECT= and ISSUER= of the answer are read, each as a whole name."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:HOKMA_VERIFY; "
              "if ($s.SignerCertificate) { 'STATUS=' + $s.Status; 'SUBJECT=' + $s.SignerCertificate.Subject; 'ISSUER=' + $s.SignerCertificate.Issuer }")
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,   # noqa: S603
                          timeout=VERIFY_SECONDS, shell=False, env={**os.environ, "HOKMA_VERIFY": str(path)}, **spawn_kwargs())
    if done.returncode != 0 or not signers:
        return False
    lines = {}
    for line in done.stdout.splitlines():
        key, _, value = line.partition("=")
        if key in ("STATUS", "SUBJECT", "ISSUER"):
            if key in lines:
                return False
            lines[key] = value.strip()
    if lines.get("STATUS") != "Valid":
        return False
    subject, issuer = parse_dn(lines.get("SUBJECT", "")), parse_dn(lines.get("ISSUER", ""))
    return bool(subject) and bool(issuer) and subject.get("cn") == signers.get("cn") and subject.get("o") == signers.get("o") \
        and subject.get("c") == signers.get("c") and (subject.get("serialnumber") or subject.get("oid.2.5.4.5")) == signers.get("serial") \
        and issuer.get("o") == signers.get("issuer_o")


def _macos_signature(path: Path, kind: str, signers: dict) -> bool:
    """codesign verifies the signature strictly, the Gatekeeper accepts the installer, the signature is not ad hoc and the Team ID is exactly the one
    fixed for Interactive Brokers. Only the lines `TeamIdentifier=` and `Signature=` of codesign are read. Without a fixed Team ID nothing passes."""
    team = signers.get("team_id") if signers else None
    if not team:
        return False
    run = lambda args: subprocess.run(args, capture_output=True, text=True, timeout=VERIFY_SECONDS, shell=False, **spawn_kwargs())   # noqa: E731, S603
    if run(["codesign", "--verify", "--strict", "--deep", str(path)]).returncode != 0:
        return False
    if kind == INSTALLER and run(["spctl", "-a", "-t", "install", str(path)]).returncode != 0:
        return False
    detail = run(["codesign", "-dv", "--verbose=2", str(path)])
    if detail.returncode != 0:
        return False
    teams = re.findall(r"^TeamIdentifier=(\S+)$", detail.stderr + detail.stdout, re.M)
    marks = re.findall(r"^Signature=(\S+)$", detail.stderr + detail.stdout, re.M)
    return teams == [team] and "adhoc" not in marks


def verify_publisher(path: Path, kind: str, key: str | None = None, signers: dict | None = None) -> bool:
    """True only when `path` is a plain path (no links) signed by Interactive Brokers: Windows Authenticode with the exact signer of providers.json
    (`gateway.signers.windows`); macOS codesign with the exact Team ID (`gateway.signers.macos.team_id`, unverified until confirmed with the real
    installer: while it is empty nothing passes on macOS). Linux has no signature to check: the program is accepted when it and every folder above it up
    to the home folder belong to this user or root and none can be changed by group or others. The Linux installer (a .sh) has no signature and IBKR
    publishes no hash: it relies on its pinned https host alone (PROTOCOL.md)."""
    key = key or system_key()
    try:
        if not plain_path(path):
            return False
        if key == "windows":
            return _windows_signature(path, (signers or {}).get("windows", {}))
        if key in ("macos_arm", "macos_intel"):
            return _macos_signature(path, kind, (signers or {}).get("macos", {}))
        if key == "linux":
            return True if kind == INSTALLER else _only_ours(path)
    except (OSError, subprocess.SubprocessError):
        return False
    return False


def _only_ours(path: Path) -> bool:
    """POSIX: the file and every folder above it up to the home folder belong to this user (or root) and are not writable by group or others. Each part
    is looked at with lstat and without resolving: a link anywhere refuses (the caller already refused links), and the file is opened with O_NOFOLLOW
    and measured through its descriptor."""
    me = os.getuid() if hasattr(os, "getuid") else None
    home = Path(os.path.abspath(Path.home()))
    node = Path(os.path.abspath(path))
    fd = os.open(node, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
        return False
    while True:
        info = node.lstat() if node != Path(os.path.abspath(path)) else info
        if stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022 or (me is not None and info.st_uid not in (me, 0)):
            return False
        if node == home or node.parent == node:
            return True
        node = node.parent


def default_patterns(system: str | None = None, home: Path | None = None, env: dict | None = None) -> list[tuple[Path, str]]:
    """`(folder, glob)` pairs where IB Gateway is usually installed (unverified: PROTOCOL.md section 7)."""
    key = system_key(system)
    home = home or Path.home()
    env = os.environ if env is None else env
    if key == "windows":
        drive = Path((env.get("SystemDrive") or "C:") + "\\")
        return [(drive / "Jts" / "ibgateway", "*/ibgateway.exe"), (home / "Jts" / "ibgateway", "*/ibgateway.exe"),
                (Path(env.get("ProgramFiles") or "C:\\Program Files"), "IB Gateway*/ibgateway.exe")]
    if key == "linux":
        return [(home / "Jts" / "ibgateway", "*/ibgateway")]
    if key in ("macos_arm", "macos_intel"):
        return [(Path("/Applications"), "IB Gateway */IB Gateway *.app"), (home / "Applications", "IB Gateway */IB Gateway *.app")]
    return []


def _version_key(path: Path) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", str(path)))


SAVED_PATH = "installed-program.json"


# ------------------------------------------------------------------------------------------------------------ the object


class Gateway:
    def __init__(self, *, system: str | None = None, machine: str | None = None, home: Path | None = None, env: dict | None = None,
                 patterns: list[tuple[Path, str]] | None = None, runner: Runner | None = None,
                 downloader: Callable[[str, Path], None] | None = None,
                 verifier: Callable[[Path, str], bool] | None = None, probe: Callable[[int], bool] | None = None,
                 ports: dict[str, int] | None = None, urls: dict[str, str] | None = None, directory: Path | None = None) -> None:
        spec = get_catalog().get(KIND)
        self._key = system_key(system, machine)
        self._patterns = patterns if patterns is not None else default_patterns(system, home, env)
        self.runner = runner or Runner()
        signers = dict(spec.gateway.get("signers", {})) if spec is not None else {}
        self._download = downloader or download
        self._verify = verifier or (lambda path, kind: verify_publisher(path, kind, self._key, signers))
        self._trusted: tuple | None = None     # (path, mtime_ns, size, device, inode) of the program that passed the check
        self._probe = probe or port_open
        self._ports = dict(ports if ports is not None else (spec.ports if spec is not None else {"paper": 4002, "live": 4001}))
        self._urls = dict(urls if urls is not None else ((spec.gateway or {}).get("download", {}) if spec is not None else {}))
        self._directory = directory
        self._lock = threading.Lock()
        self._install_state = "idle"
        self._install_code: str | None = None
        self._thread: threading.Thread | None = None
        self.read_only = False
        self._unwatch: list[Callable[[], None]] = []

    # ---- where it is

    def _saved_file(self) -> Path:
        return self._folder() / SAVED_PATH

    def _load_saved(self) -> Path | None:
        try:
            return Path(json.loads(self._saved_file().read_text(encoding="utf-8"))["program"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save(self, program: Path) -> None:
        try:
            self._saved_file().parent.mkdir(parents=True, exist_ok=True)
            self._saved_file().write_text(json.dumps({"program": str(program)}), encoding="utf-8")
        except OSError:
            pass

    def _checked(self, program: Path, fresh: bool) -> bool:
        """The program exists and is signed by Interactive Brokers (or, on Linux, is not writable by others). The answer is remembered for as long as
        the file does not change, unless `fresh`: the program about to be started is always checked again."""
        try:
            info = program.stat()
        except OSError:
            return False
        stamp = (str(program), info.st_mtime_ns, info.st_size, info.st_dev, info.st_ino)
        if not fresh and self._trusted == stamp:
            return True
        if not self._verify(program, PROGRAM):
            self._trusted = None
            return False
        self._trusted = stamp
        return True

    def _same_file(self, program: Path) -> bool:
        """Right before the start: the path is still a plain path and is still the very file (device, inode, size, time) that passed the check."""
        try:
            info = program.lstat()
        except OSError:
            return False
        stamp = (str(program), info.st_mtime_ns, info.st_size, info.st_dev, info.st_ino)
        return stat.S_ISLNK(info.st_mode) is False and plain_path(program) and self._trusted == stamp

    def find_installed(self, fresh: bool = False) -> Path | None:
        """The IB Gateway program, or None. The program the installer left (saved the first time it passed the check) is the only one used; when
        none is saved the usual folders are searched, newest first, and the first one that passes the check is saved. A program that fails the
        check (a folder anyone can write to may hold a planted file) is never returned. The answer never leaves the connector (not logged, not sent)."""
        saved = self._load_saved()
        if saved is not None and self._checked(saved, fresh):
            return saved
        found: list[Path] = []
        for folder, pattern in self._patterns:
            try:
                found += [p for p in folder.glob(pattern) if p.exists()]
            except OSError:
                continue
        for candidate in sorted(found, key=_version_key, reverse=True):
            if self._checked(candidate, fresh):
                self._save(candidate)
                return candidate
        return None

    def port(self, mode: str) -> int:
        return self._ports[mode]

    # ---- install

    def download_url(self) -> str | None:
        return self._urls.get(self._key) if self._key else None

    @property
    def install_state(self) -> str:
        return self._install_state

    @property
    def install_code(self) -> str | None:
        """The `connections.*` code of the last failed install, or None."""
        return self._install_code

    def _folder(self) -> Path:
        return self._directory or hokma_data_dir() / "downloads" / "ibgateway"

    def install(self) -> str:
        """Blocking. Download the official installer and open its window. Returns `opened`; raises `GatewayError`."""
        url = self.download_url()
        if url is None:
            self._finish("failed", DOWNLOAD_FAILED_CODE)
            raise GatewayError(DOWNLOAD_FAILED_CODE)
        target = self._folder() / (urlsplit(url).path.rsplit("/", 1)[-1] or "ibgateway-installer")
        try:
            self._download(url, target)
            size = target.stat().st_size
            if not MIN_INSTALLER_BYTES <= size <= MAX_INSTALLER_BYTES:
                raise OSError("installer size")
            if not self._verify(target, INSTALLER):
                try:
                    target.unlink()
                except OSError:
                    pass
                raise OSError("installer publisher")
        except (OSError, ValueError) as error:
            log.warning("ibkr gateway installer was not downloaded: %s", type(error).__name__)
            self._finish("failed", DOWNLOAD_FAILED_CODE)
            raise GatewayError(DOWNLOAD_FAILED_CODE) from None
        try:
            self.runner.spawn(self._installer_args(target))
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("ibkr gateway installer did not open: %s", type(error).__name__)
            self._finish("failed", OPEN_FAILED_CODE)
            raise GatewayError(OPEN_FAILED_CODE) from None
        self._finish("opened", None)
        log.info("ibkr gateway installer opened")
        return "opened"

    def _installer_args(self, target: Path) -> list[str]:
        if self._key == "windows":
            return [str(target)]
        if self._key == "linux":
            target.chmod(0o755)
            return [str(target)]
        return ["open", str(target)]

    def _finish(self, state: str, code: str | None) -> None:
        with self._lock:
            self._install_state, self._install_code = state, code

    def start_install(self) -> str:
        """Start the download on a thread of its own and return at once (an installer is large). Asking again while it downloads changes nothing."""
        with self._lock:
            if self._install_state == "downloading":
                return "downloading"
            self._install_state, self._install_code = "downloading", None
            self._thread = threading.Thread(target=self._worker, name="ibkr-gateway-install", daemon=True)
            self._thread.start()
        return "downloading"

    def _worker(self) -> None:
        try:
            self.install()
        except GatewayError:
            pass                                               # install() already left the state and the code
        except Exception as error:                             # noqa: BLE001  (never a text of the system in the state)
            log.warning("ibkr gateway installer crashed: %s", type(error).__name__)
            self._finish("failed", DOWNLOAD_FAILED_CODE)

    def wait_install(self, timeout: float = 10.0) -> str:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return self._install_state

    # ---- open

    def open(self) -> str:
        """Start IB Gateway (its own window asks for the password and the phone approval). Returns `opened` or `running`."""
        found = self.find_installed(fresh=True)
        if found is None:
            raise GatewayError(NOT_INSTALLED_CODE)
        if self.runner.running():
            return "running"
        if not self._same_file(found):
            raise GatewayError(NOT_INSTALLED_CODE)
        args = ["open", "-a", str(found)] if self._key in ("macos_arm", "macos_intel") else [str(found)]
        try:
            self.runner.spawn(args)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("ibkr gateway did not open: %s", type(error).__name__)
            raise GatewayError(OPEN_FAILED_CODE) from None
        log.info("ibkr gateway opened")
        return "opened"

    # ---- state

    def watch(self, session) -> None:
        """Follow a session: an order refused because the API is read only marks the Gateway `read_only` until the connection changes."""
        self.unwatch()

        def issue(item) -> None:
            if getattr(item, "kind", "") == "read_only":
                self.read_only = True

        def status(item) -> None:
            if getattr(item, "state", "") != "live":
                self.read_only = False

        self._unwatch = [session.add_issue_listener(issue), session.add_status_listener(status)]

    def unwatch(self) -> None:
        for remove in self._unwatch:
            remove()
        self._unwatch = []

    def status(self, mode: str, session=None) -> str:
        """Blocking (it opens a socket to the two ports and may list processes): call it from a thread."""
        other = "live" if mode == "paper" else "paper"
        if self._probe(self.port(mode)):
            code = session.status.code if session is not None else ""
            if code == WRONG_ACCOUNT:
                return "wrong_account"
            return "read_only" if self.read_only else "ready"
        if self._probe(self.port(other)):
            return "wrong_mode"
        if self.runner.running():
            return "api_off"
        return "closed" if self.find_installed() is not None else "not_installed"


_lock = threading.Lock()
_gateway: Gateway | None = None


def get_gateway() -> Gateway:
    global _gateway
    with _lock:
        if _gateway is None:
            _gateway = Gateway()
        return _gateway


def set_gateway(gateway: Gateway | None) -> None:
    """Tests only: swap the one gateway object."""
    global _gateway
    with _lock:
        _gateway = gateway
