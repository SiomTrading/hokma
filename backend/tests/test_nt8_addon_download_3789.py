"""The AddOn download of the NinjaTrader card (tarea 3789, Hokma 1.8.20): the zip goes to Downloads, Newtonsoft.Json.dll to Documents when it is missing."""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hokma.broker import nt8_addon_file, nt8_api
from hokma.rpc.ws import SESSION_TOKEN

AUTH = {"X-Hokma-Token": SESSION_TOKEN}


@pytest.fixture
def folders(tmp_path):
    asset = tmp_path / "pack" / "Hokma-NT8-AddOn.zip"
    asset.parent.mkdir()
    asset.write_bytes(b"PK-the-addon")
    source = tmp_path / "ProgramFiles" / "NinjaTrader 8" / "bin" / "Newtonsoft.Json.dll"
    return {"asset": asset, "downloads": tmp_path / "Downloads", "documents": tmp_path / "Documents", "source": source, "tmp": tmp_path}


def _dll(documents: Path) -> Path:
    return documents / "NinjaTrader 8" / "bin" / "Custom" / "Newtonsoft.Json.dll"


def _run(folders, documents="default"):
    return nt8_addon_file.download(
        asset=folders["asset"], downloads=folders["downloads"],
        documents=folders["documents"] if documents == "default" else documents, sources=[folders["source"]],
    )


def test_the_zip_is_copied_to_downloads_and_the_answer_has_the_path(folders, monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "win32")
    done = _run(folders)
    target = folders["downloads"] / "Hokma-NT8-AddOn.zip"
    assert done["path"] == str(target)
    assert target.read_bytes() == b"PK-the-addon"
    assert list(folders["downloads"].glob("*.part")) == []


def test_it_overwrites_an_older_copy(folders, monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "win32")
    folders["downloads"].mkdir()
    (folders["downloads"] / "Hokma-NT8-AddOn.zip").write_bytes(b"old")
    _run(folders)
    assert (folders["downloads"] / "Hokma-NT8-AddOn.zip").read_bytes() == b"PK-the-addon"


def test_newtonsoft_missing_is_copied_from_the_ninjatrader_install(folders, monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "win32")
    folders["source"].parent.mkdir(parents=True)
    folders["source"].write_bytes(b"MZ-newtonsoft")
    done = _run(folders)
    assert done["newtonsoft"] == {"status": "copied", "path": str(_dll(folders["documents"]))}
    assert _dll(folders["documents"]).read_bytes() == b"MZ-newtonsoft"


def test_newtonsoft_already_there_is_left_alone(folders, monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "win32")
    _dll(folders["documents"]).parent.mkdir(parents=True)
    _dll(folders["documents"]).write_bytes(b"theirs")
    folders["source"].parent.mkdir(parents=True)
    folders["source"].write_bytes(b"MZ-newtonsoft")
    done = _run(folders)
    assert done["newtonsoft"]["status"] == "ok"
    assert _dll(folders["documents"]).read_bytes() == b"theirs"


def test_newtonsoft_missing_and_no_source_says_so_with_the_target_and_the_zip_is_still_saved(folders, monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "win32")
    done = _run(folders)
    assert done["newtonsoft"] == {"status": "source_missing", "path": str(_dll(folders["documents"]))}
    assert (folders["downloads"] / "Hokma-NT8-AddOn.zip").is_file()
    assert not _dll(folders["documents"]).exists()


def test_not_windows_copies_the_zip_and_touches_nothing_else(folders, monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "linux")
    folders["source"].parent.mkdir(parents=True)
    folders["source"].write_bytes(b"MZ")
    done = _run(folders, documents=None)
    assert done["newtonsoft"] == {"status": "not_needed", "path": None}
    assert not folders["documents"].exists()
    assert (folders["downloads"] / "Hokma-NT8-AddOn.zip").is_file()


def test_known_folder_is_none_outside_windows(monkeypatch):
    monkeypatch.setattr(nt8_addon_file.sys, "platform", "linux")
    assert nt8_addon_file.known_folder(nt8_addon_file.FOLDERID_DOCUMENTS) is None


def test_the_zip_travels_in_the_package_and_is_the_exported_one():
    assert nt8_addon_file.ASSET.is_file()
    import hashlib
    assert hashlib.sha256(nt8_addon_file.ASSET.read_bytes()).hexdigest() == "14382ef940022af8a92db8932ef3187b6b5357d3a2b4470816b2ebdb1d87b0a2"


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(nt8_api.router)
    return TestClient(app)


def test_the_route_needs_the_session_token(client):
    assert client.post("/api/nt8/addon/download").status_code == 401


def test_the_route_answers_the_path_and_the_state_of_newtonsoft(client, monkeypatch):
    monkeypatch.setattr(nt8_addon_file, "download", lambda: {"path": "C:\\Users\\a\\Downloads\\Hokma-NT8-AddOn.zip", "newtonsoft": {"status": "copied", "path": "x"}})
    answer = client.post("/api/nt8/addon/download", headers=AUTH)
    assert answer.status_code == 200
    assert answer.json()["path"].endswith("Hokma-NT8-AddOn.zip")
    assert answer.json()["newtonsoft"]["status"] == "copied"


def test_the_route_says_when_the_zip_is_not_in_the_package(client, monkeypatch):
    def boom():
        raise FileNotFoundError("x")
    monkeypatch.setattr(nt8_addon_file, "download", boom)
    answer = client.post("/api/nt8/addon/download", headers=AUTH)
    assert answer.status_code == 404 and answer.json()["detail"]["code"] == "addon_missing"


def test_the_route_says_when_downloads_cannot_be_written(client, monkeypatch):
    def boom():
        raise PermissionError("x")
    monkeypatch.setattr(nt8_addon_file, "download", boom)
    answer = client.post("/api/nt8/addon/download", headers=AUTH)
    assert answer.status_code == 500 and answer.json()["detail"]["code"] == "addon_not_saved"
