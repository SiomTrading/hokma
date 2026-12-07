import importlib.util
import os
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location("build_zip", os.path.join(HERE, "..", "build_zip.py"))
build_zip = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_zip)


class BuildZipTest(unittest.TestCase):
    def build(self, *extra):
        out = os.path.join(tempfile.mkdtemp(), "x.zip")
        code = build_zip.main(["--out", out] + list(extra))
        return code, out

    def test_zip_has_the_layout_and_all_sources(self):
        code, out = self.build()
        self.assertEqual(code, 0)
        names = zipfile.ZipFile(out).namelist()
        self.assertIn("Info.xml", names)
        for part in ("HKHokmaAddOn.cs", "HKUI/HKHokmaWindow.cs", "HKSecurity/HKMachineId.cs", "HKSecurity/HKPassVerifier.cs", "HKSecurity/HKSessionCrypto.cs",
                     "HKSecurity/HKReplayGuard.cs", "HKTransport/HKHokmaSocket.cs", "HKTransport/HKEnvelope.cs", "HKModel/HKJson.cs", "HKModel/HKMessages.cs",
                     "HKBroker/HKAccountFeed.cs", "HKBroker/HKOrderRouter.cs", "HKMarket/HKQuoteFeed.cs", "HKConnection/HKSession.cs", "HKSecurity/HKPortalKey.cs"):
            self.assertIn("bin/Custom/AddOns/HKHokma/" + part, names)
        self.assertFalse([n for n in names if not (n == "Info.xml" or n.startswith("bin/Custom/AddOns/HKHokma/"))])

    def test_require_key_fails_while_placeholder(self):
        code, _ = self.build("--require-key")
        self.assertEqual(code, 2)

    def test_portal_key_is_written_inside_the_zip_only(self):
        before = open(os.path.join(HERE, "..", "HKHokma", "HKSecurity", "HKPortalKey.cs"), encoding="utf-8").read()
        code, out = self.build("--portal-n", "A" * 342, "--portal-e", "AQAB", "--kid", "k9", "--require-key")
        self.assertEqual(code, 0)
        text = zipfile.ZipFile(out).read("bin/Custom/AddOns/HKHokma/HKSecurity/HKPortalKey.cs").decode()
        self.assertIn('HOKMA_PORTAL_KID = "k9"', text)
        self.assertIn('"AQAB"', text)
        after = open(os.path.join(HERE, "..", "HKHokma", "HKSecurity", "HKPortalKey.cs"), encoding="utf-8").read()
        self.assertEqual(before, after)

    def test_sources_are_ascii_and_have_no_long_dash(self):
        for rel, full in build_zip.collect_sources():
            text = open(full, encoding="utf-8").read()
            self.assertTrue(all(ord(c) < 128 for c in text), rel)


if __name__ == "__main__":
    unittest.main()
