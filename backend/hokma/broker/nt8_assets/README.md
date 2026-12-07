# AddOn package served by Hokma

`Hokma-NT8-AddOn.zip` is served by `GET /api/nt8/addon.zip` (the "Descargar AddOn Hokma" button). It is **not committed**:
the zip embeds the public key of the portal, and the release must carry the production one.

Publishing (`scripts/publish_release.py`) builds it and adds it to the release package. Procedure:

1. Get the PUBLIC key of the portal (the pair of `HOKMA_PASS_PRIVATE_KEY`) as a PEM file. A private-key PEM also works: only
   the public half is read and written.
2. From a clean clone of `main`, with `dashboard/dist` rebuilt (`cd dashboard && npm run build`) and committed:

       python scripts/publish_release.py --portal-public-pem /path/to/portal-public.pem [--notes-file notes.md]

   (or set `HOKMA_PORTAL_PUBLIC_PEM`). A real run without the key fails; `--dry-run` without it builds with the
   placeholder key and says so.
3. By hand, for a test build on this machine:

       python scripts/build_nt8_addon_asset.py --portal-public-pem /path/to/portal-public.pem --release

   `--release` makes the builder fail if the key is still the placeholder. Without a key the zip carries the placeholder
   (it imports in NinjaTrader but never accepts an activation).

Never commit the zip or a key. The kid of the key (default `k1`) is changed with `nt8-addon/build_zip.py --kid` when the
portal rotates it.
