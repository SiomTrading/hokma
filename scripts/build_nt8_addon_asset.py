"""Builds the NinjaTrader 8 AddOn zip and copies it to the place Hokma serves it from:

    python scripts/build_nt8_addon_asset.py --portal-public-pem portal-public.pem --release

Runs `nt8-addon/build_zip.py` and copies the result to `backend/hokma/broker/nt8_assets/Hokma-NT8-AddOn.zip`.
The zip embeds the public key of the portal (it checks the activations the portal signs), so it is built at
publish time with the production key and is NOT committed (see backend/hokma/broker/nt8_assets/README.md).

    --portal-public-pem FILE   PEM with the portal key (public or private: only the public half is read)
    --release                  fail unless the key is a real one (passes --require-key to the builder)
    --out FILE                 where to write the zip (default: the asset path above)

Without `--release` and without a key the zip carries the placeholder key: good to import in NinjaTrader and look at,
useless for activations. Exit code 1 with one line when the builder is missing, fails or does not produce a valid zip.
"""
import argparse
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "nt8-addon" / "build_zip.py"
ASSET = ROOT / "backend" / "hokma" / "broker" / "nt8_assets" / "Hokma-NT8-AddOn.zip"


def build(portal_public_pem: Path | None = None, release: bool = False, asset: Path = ASSET, builder: Path = BUILDER) -> Path:
    if not builder.is_file():
        raise SystemExit(f"build_nt8_addon_asset: {builder} does not exist")
    if release and portal_public_pem is None:
        raise SystemExit("build_nt8_addon_asset: a release build needs --portal-public-pem")
    if portal_public_pem is not None and not portal_public_pem.is_file():
        raise SystemExit(f"build_nt8_addon_asset: the key file {portal_public_pem} does not exist")
    with tempfile.TemporaryDirectory() as folder:
        produced = Path(folder) / asset.name
        command = [sys.executable, str(builder), "--out", str(produced)]
        if portal_public_pem is not None:
            command += ["--portal-public-pem", str(portal_public_pem)]
        if release:
            command.append("--require-key")
        run = subprocess.run(command, capture_output=True, text=True, check=False)
        if run.returncode != 0:
            raise SystemExit(f"build_nt8_addon_asset: the builder failed ({run.returncode}): {run.stderr.strip()[-400:]}")
        if not produced.is_file() or not zipfile.is_zipfile(produced):
            raise SystemExit(f"build_nt8_addon_asset: the builder did not produce a zip at {produced}")
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(produced.read_bytes())
    return asset


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the Hokma AddOn zip that Hokma serves")
    parser.add_argument("--portal-public-pem", type=Path)
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--out", type=Path, default=ASSET)
    args = parser.parse_args(argv)
    print(build(args.portal_public_pem, args.release, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
