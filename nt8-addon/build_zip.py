#!/usr/bin/env python3
r"""Builds the importable NinjaTrader 8 zip of the Hokma AddOn (sources). Standard library only.

    python build_zip.py                                   -> dist/Hokma-NT8-AddOn.zip
    python build_zip.py --portal-public-pem portal.pem    -> also writes the portal key into HKSecurity/HKPortalKey.cs (inside the zip only)
    python build_zip.py --portal-n N --portal-e E [--kid k1]

The key may be the PUBLIC key (PEM, SPKI or PKCS#1) or the private key (PEM, PKCS#8 or PKCS#1): only the public half
(modulus and exponent) is read and written; the private part is never copied anywhere.

Layout of the zip (an ASSUMPTION about the NinjaTrader 8 source import, see EXPORT-ADR054.md and GUIA-IMPORTAR.md):
    Info.xml
    bin/Custom/AddOns/HKHokma/**.cs
Extracting it over Documents\NinjaTrader 8 gives the same result as the import.

Exit code 0 on success; 2 when --require-key is given and the portal key is still the placeholder.
"""
import argparse
import base64
import hashlib
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "HKHokma")
ZIP_ROOT = "bin/Custom/AddOns/HKHokma"
FIXED_DATE = (2026, 1, 1, 0, 0, 0)
PLACEHOLDER_PREFIX = "REPLACE_"

INFO_XML = """<?xml version="1.0" encoding="utf-8"?>
<NinjaTrader>
  <Export>
    <Name>Hokma</Name>
    <Version>{version}</Version>
    <Description>Hokma AddOn for NinjaTrader 8</Description>
  </Export>
</NinjaTrader>
"""


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def der_read(buf, pos):
    """Returns (tag, content_start, content_end) of the DER element at pos."""
    tag = buf[pos]
    length = buf[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(buf[pos:pos + count], "big")
        pos += count
    return tag, pos, pos + length


def der_children(buf, start, end):
    pos = start
    while pos < end:
        tag, cs, ce = der_read(buf, pos)
        yield tag, cs, ce
        pos = ce


def rsa_public_numbers(pem_text):
    """(n, e) from a PEM holding an RSA public key or an RSA private key."""
    lines = [l.strip() for l in pem_text.strip().splitlines() if l.strip() and not l.startswith("-----")]
    der = base64.b64decode("".join(lines))
    tag, cs, ce = der_read(der, 0)
    if tag != 0x30:
        raise ValueError("not a DER sequence")
    kids = list(der_children(der, cs, ce))
    ints = lambda items, buf=None: [int.from_bytes((buf or der)[s:e], "big") for t, s, e in items if t == 0x02]
    # PKCS#1 RSAPublicKey: SEQUENCE { n, e }
    if len(kids) == 2 and all(t == 0x02 for t, _, _ in kids):
        n, e = ints(kids)
        return n, e
    # PKCS#1 RSAPrivateKey: SEQUENCE { 0, n, e, d, ... }
    if kids and kids[0][0] == 0x02 and len(kids) >= 9 and all(t == 0x02 for t, _, _ in kids):
        values = ints(kids)
        return values[1], values[2]
    # SPKI: SEQUENCE { SEQUENCE { oid, null }, BIT STRING { RSAPublicKey } }
    if len(kids) == 2 and kids[0][0] == 0x30 and kids[1][0] == 0x03:
        _, bs, be = kids[1]
        inner = der[bs + 1:be]
        t2, c2, e2 = der_read(inner, 0)
        n, e = ints(list(der_children(inner, c2, e2)), inner)
        return n, e
    # PKCS#8: SEQUENCE { INTEGER 0, SEQUENCE { oid, null }, OCTET STRING { RSAPrivateKey } }
    if len(kids) >= 3 and kids[0][0] == 0x02 and kids[1][0] == 0x30 and kids[2][0] == 0x04:
        _, os_, oe = kids[2]
        inner = der[os_:oe]
        t2, c2, e2 = der_read(inner, 0)
        values = ints(list(der_children(inner, c2, e2)), inner)
        return values[1], values[2]
    raise ValueError("unsupported key format")


def int_to_b64url(value):
    return b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def read_version():
    text = open(os.path.join(SRC, "HKVersion.cs"), encoding="utf-8").read()
    m = re.search(r'Current\s*=\s*"(\d+\.\d+\.\d+)"', text)
    if not m:
        raise SystemExit("cannot read the version from HKHokma/HKVersion.cs")
    return m.group(1)


def patch_portal_key(text, kid, n, e):
    def sub(name, value, source):
        pattern = r'(public const string %s\s*=\s*)"[^"]*"' % name
        new, count = re.subn(pattern, lambda m: m.group(1) + '"' + value + '"', source)
        if count != 1:
            raise SystemExit("HKPortalKey.cs: constant %s not found exactly once" % name)
        return new

    text = sub("HOKMA_PORTAL_KID", kid, text)
    text = sub("HOKMA_PORTAL_PUBLIC_N", n, text)
    text = sub("HOKMA_PORTAL_PUBLIC_E", e, text)
    return text


def key_is_placeholder(portal_key_text):
    values = re.findall(r'public const string HOKMA_PORTAL_PUBLIC_[NE]\s*=\s*"([^"]*)"', portal_key_text)
    return len(values) != 2 or any((not v) or v.startswith(PLACEHOLDER_PREFIX) for v in values)


def collect_sources():
    files = []
    for root, _dirs, names in os.walk(SRC):
        for name in names:
            if name.endswith(".cs"):
                full = os.path.join(root, name)
                files.append((os.path.relpath(full, SRC).replace(os.sep, "/"), full))
    files.sort()
    return files


def check_text(rel, text):
    for i, ch in enumerate(text):
        if ord(ch) > 127:
            line = text.count("\n", 0, i) + 1
            raise SystemExit("%s line %d: non-ASCII character U+%04X (sources must be ASCII, use \\u escapes)" % (rel, line, ord(ch)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(HERE, "dist", "Hokma-NT8-AddOn.zip"))
    ap.add_argument("--portal-public-pem", help="PEM file with the portal RSA key (public or private)")
    ap.add_argument("--portal-n", help="modulus, base64url")
    ap.add_argument("--portal-e", help="exponent, base64url")
    ap.add_argument("--kid", default=None, help="key id (default: the one in HKPortalKey.cs)")
    ap.add_argument("--require-key", action="store_true", help="fail if the portal key is still the placeholder")
    args = ap.parse_args(argv)

    n = e = None
    if args.portal_public_pem:
        with open(args.portal_public_pem, encoding="ascii") as fh:
            nn, ee = rsa_public_numbers(fh.read())
        if nn.bit_length() < 2040:
            raise SystemExit("the portal key must be RSA-2048 or larger")
        n, e = int_to_b64url(nn), int_to_b64url(ee)
    elif args.portal_n or args.portal_e:
        if not (args.portal_n and args.portal_e):
            raise SystemExit("give both --portal-n and --portal-e")
        n, e = args.portal_n, args.portal_e

    version = read_version()
    entries = []
    placeholder = True
    for rel, full in collect_sources():
        with open(full, "r", encoding="utf-8", newline="") as fh:
            text = fh.read()
        check_text(rel, text)
        if rel == "HKSecurity/HKPortalKey.cs":
            if n is not None:
                kid = args.kid or re.search(r'HOKMA_PORTAL_KID\s*=\s*"([^"]*)"', text).group(1)
                text = patch_portal_key(text, kid, n, e)
            placeholder = key_is_placeholder(text)
        entries.append((ZIP_ROOT + "/" + rel, text.encode("ascii")))
    entries.append(("Info.xml", INFO_XML.format(version=version).encode("ascii")))
    entries.sort(key=lambda item: item[0])

    if placeholder:
        sys.stderr.write("WARNING: the portal key in HKSecurity/HKPortalKey.cs is still the placeholder. "
                         "The AddOn will show 'Hokma sin configurar'. Use --portal-public-pem.\n")
        if args.require_key:
            return 2

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    tmp = args.out + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            info = zipfile.ZipInfo(name, FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    os.replace(tmp, args.out)
    digest = hashlib.sha256(open(args.out, "rb").read()).hexdigest()
    print("%s  files=%d  version=%s  portal_key=%s  sha256=%s" % (args.out, len(entries), version, "placeholder" if placeholder else "set", digest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
