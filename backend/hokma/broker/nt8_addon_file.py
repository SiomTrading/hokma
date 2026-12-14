"""The AddOn of NinjaTrader 8 that Hokma hands to the student (tarea 3789, Hokma 1.8.20).

The compiled AddOn (Hokma-NT8-AddOn.zip, exported from NinjaTrader) travels inside the package. "Download AddOn" copies it to the Downloads folder
of the user and, on Windows, makes sure the AddOn finds Newtonsoft.Json.dll in Documents\\NinjaTrader 8\\bin\\Custom (the AddOn lists it as an additional
reference: without it the import fails). The folders are the real ones of the user (Known Folders): OneDrive can move Documents and Downloads.
Nothing here raises on a machine that is not Windows: the zip is copied and the dependency is simply not needed.
"""
from __future__ import annotations

import ctypes
import logging
import os
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger("hokma.nt8")

ZIP_NAME = "Hokma-NT8-AddOn.zip"
ASSET = Path(__file__).resolve().parent / "assets" / ZIP_NAME
DLL_NAME = "Newtonsoft.Json.dll"

# Known Folder ids (KNOWNFOLDERID): Documents and Downloads.
FOLDERID_DOCUMENTS = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"
FOLDERID_DOWNLOADS = "{374DE290-123F-4565-9164-39C4925E467B}"


def known_folder(folder_id: str) -> Path | None:
    """The real folder of the user from Windows (SHGetKnownFolderPath), or None when this is not Windows or it cannot be read."""
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        guid = GUID()
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
        if ole32.CLSIDFromString(ctypes.c_wchar_p(folder_id), ctypes.byref(guid)) != 0:
            return None
        pointer = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(pointer)) != 0 or not pointer.value:
            return None
        path = Path(pointer.value)
        ole32.CoTaskMemFree(pointer)
        return path
    except Exception:  # noqa: BLE001
        log.info("nt8 addon: the known folder could not be read")
        return None


def downloads_folder() -> Path:
    return known_folder(FOLDERID_DOWNLOADS) or (Path.home() / "Downloads")


def documents_folder() -> Path | None:
    return known_folder(FOLDERID_DOCUMENTS)


def ninjatrader_install_dlls() -> list[Path]:
    """Where NinjaTrader 8 keeps its own Newtonsoft.Json.dll (the 64 bit install first)."""
    roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), "C:\\Program Files", "C:\\Program Files (x86)"]
    seen: list[Path] = []
    for root in roots:
        if root:
            candidate = Path(root) / "NinjaTrader 8" / "bin" / DLL_NAME
            if candidate not in seen:
                seen.append(candidate)
    return seen


def _copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + "." + uuid.uuid4().hex[:8] + ".part")
    try:
        shutil.copyfile(source, part)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def ensure_newtonsoft(documents: Path | None, sources: list[Path]) -> dict[str, Any]:
    """Newtonsoft.Json.dll in Documents\\NinjaTrader 8\\bin\\Custom. status: ok (already there), copied, source_missing (manual step), not_needed (not Windows), failed."""
    if sys.platform != "win32" and documents is None:
        return {"status": "not_needed", "path": None}
    if documents is None:
        return {"status": "failed", "path": None}
    target = documents / "NinjaTrader 8" / "bin" / "Custom" / DLL_NAME
    if target.is_file():
        return {"status": "ok", "path": str(target)}
    source = next((item for item in sources if item.is_file()), None)
    if source is None:
        return {"status": "source_missing", "path": str(target)}
    try:
        _copy_atomic(source, target)
    except OSError as error:
        log.info("nt8 addon: Newtonsoft.Json.dll was not copied (%s)", type(error).__name__)
        return {"status": "failed", "path": str(target)}
    return {"status": "copied", "path": str(target)}


def download(asset: Path | None = None, downloads: Path | None = None, documents: Path | None = None, sources: list[Path] | None = None) -> dict[str, Any]:
    """Copy the AddOn zip to Downloads and prepare Newtonsoft.Json.dll. Raises FileNotFoundError when the zip is not in this package and OSError when it cannot be written."""
    asset = asset or ASSET
    if not asset.is_file():
        raise FileNotFoundError(str(asset))
    target = (downloads or downloads_folder()) / ZIP_NAME
    _copy_atomic(asset, target)
    newtonsoft = ensure_newtonsoft(documents if documents is not None else documents_folder(), sources if sources is not None else ninjatrader_install_dlls())
    return {"path": str(target), "newtonsoft": newtonsoft}
