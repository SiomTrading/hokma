using System;
using System.IO;
using System.Security.Cryptography;
using NinjaTrader.NinjaScript.AddOns.HKHokma;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;
using Xunit;

namespace Hokma.Tests
{
    public class MachineIdTests
    {
        [Fact]
        public void MatchesThePythonVector()
        {
            HKJsonObject v = Vectors.All.GetObject("machine_id");
            Assert.Equal(v.GetString("expected"), HKMachineId.Compute(v.GetString("machine_guid"), v.GetString("sid")));
        }

        [Fact]
        public void IsLowerCaseHexOf64()
        {
            string id = HKMachineId.Compute("a", "b");
            Assert.Equal(64, id.Length);
            Assert.Equal(id.ToLowerInvariant(), id);
        }
    }

    public class VersionTests
    {
        [Fact]
        public void ComparesSemver()
        {
            Assert.Equal(0, HKAddonVersion.Compare("1.0.0", "1.0.0"));
            Assert.Equal(-1, HKAddonVersion.Compare("1.0.0", "1.0.1"));
            Assert.Equal(1, HKAddonVersion.Compare("1.10.0", "1.9.9"));
            Assert.Equal(-1, HKAddonVersion.Compare("1.9.9", "2.0.0"));
            Assert.Equal(-1, HKAddonVersion.Compare("junk", "1.0.0"));
        }

        [Fact]
        public void AllowedUnlessBelowMinimumOrBlocked()
        {
            Assert.True(HKAddonVersion.IsAllowed("1.0.0", "1.0.0", new string[0]));
            Assert.False(HKAddonVersion.IsAllowed("1.0.0", "2.0.0", new string[0]));
            Assert.False(HKAddonVersion.IsAllowed("1.0.0", "1.0.0", new[] { "1.0.0" }));
            Assert.True(HKAddonVersion.IsAllowed("1.0.1", "1.0.0", new[] { "1.0.0" }));
            Assert.Matches("^[0-9]+\\.[0-9]+\\.[0-9]+$", HKAddonVersion.Current);
        }
    }

    public class PassVerifierTests
    {
        private static HKPassResult Check(string token, string version = "1.0.0")
        {
            return HKPassVerifier.Verify(token, Vectors.Keys(), Vectors.MachineId, Vectors.NowMs, version);
        }

        [Fact]
        public void ValidActivationPasses()
        {
            HKPassResult r = Check(Vectors.Activation("valid"));
            Assert.True(r.Ok, r.Code);
            Assert.Equal("1234", r.Claims.Sub);
            Assert.Equal(Vectors.MachineId, r.Claims.Mid);
            Assert.Equal("k1", r.Claims.Kid);
            Assert.Equal("1.0.0", r.Claims.MinAddonVersion);
            Assert.Equal(7 * 24 * 3600, r.Claims.Exp - r.Claims.Iat);
        }

        [Theory]
        [InlineData("tampered_signature", "bad_signature")]
        [InlineData("signed_by_other_key", "bad_signature")]
        [InlineData("wrong_aud", "bad_aud")]
        [InlineData("wrong_iss", "bad_iss")]
        [InlineData("expired", "expired")]
        [InlineData("future_iat", "not_yet_valid")]
        [InlineData("wrong_mid", "wrong_machine")]
        [InlineData("wrong_ent", "wrong_entitlement")]
        [InlineData("unknown_kid", "bad_kid")]
        [InlineData("min_version_2", "version_outdated")]
        [InlineData("blocked_1_0_0", "version_outdated")]
        public void BadActivationsFailWithTheirCode(string name, string code)
        {
            HKPassResult r = Check(Vectors.Activation(name));
            Assert.False(r.Ok);
            Assert.Equal(code, r.Code);
        }

        [Fact]
        public void ABlockedVersionIsAllowedWhenItIsAnotherOne()
        {
            Assert.True(Check(Vectors.Activation("blocked_1_0_0"), "1.0.1").Ok);
            Assert.True(Check(Vectors.Activation("min_version_2"), "2.0.0").Ok);
        }

        [Theory]
        [InlineData("")]
        [InlineData("not-a-jwt")]
        [InlineData("a.b.c")]
        public void GarbageIsMalformed(string text)
        {
            HKPassResult r = Check(text);
            Assert.False(r.Ok);
            Assert.Equal("malformed", r.Code);
        }

        [Fact]
        public void ActivationForAnotherMachineFailsEvenWithValidSignature()
        {
            HKPassResult r = HKPassVerifier.Verify(Vectors.Activation("valid"), Vectors.Keys(), new string('a', 64), Vectors.NowMs, "1.0.0");
            Assert.False(r.Ok);
            Assert.Equal("wrong_machine", r.Code);
        }

        [Fact]
        public void ActivationAtItsExpirySecondIsExpired()
        {
            HKPassResult r = HKPassVerifier.Verify(Vectors.Activation("valid"), Vectors.Keys(), Vectors.MachineId, Vectors.ClaimsExp * 1000, "1.0.0");
            Assert.Equal("expired", r.Code);
        }

        [Fact]
        public void ActivationEndingWithTheMembershipExpiresThen()
        {
            long exp = Vectors.All.GetObject("activation").GetObject("claims").GetLong("iat").Value + 3600;
            Assert.True(HKPassVerifier.Verify(Vectors.Activation("ends_with_membership"), Vectors.Keys(), Vectors.MachineId, exp * 1000 - 1000, "1.0.0").Ok);
            Assert.Equal("expired", HKPassVerifier.Verify(Vectors.Activation("ends_with_membership"), Vectors.Keys(), Vectors.MachineId, exp * 1000, "1.0.0").Code);
        }

        [Fact]
        public void AnAlgOtherThanRs256IsMalformed()
        {
            string none = HKBase64Url.Encode(System.Text.Encoding.UTF8.GetBytes("{\"alg\":\"none\",\"kid\":\"k1\"}"));
            string[] parts = Vectors.Activation("valid").Split('.');
            Assert.Equal("malformed", Check(none + "." + parts[1] + "." + parts[2]).Code);
        }

        [Fact]
        public void PlaceholderKeyNeverVerifiesAnything()
        {
            System.Collections.Generic.Dictionary<string, System.Collections.Generic.KeyValuePair<string, string>> k =
                new System.Collections.Generic.Dictionary<string, System.Collections.Generic.KeyValuePair<string, string>>();
            k["k1"] = new System.Collections.Generic.KeyValuePair<string, string>(HKPortalKey.Placeholder, HKPortalKey.Placeholder);
            Assert.Equal("bad_kid", HKPassVerifier.Verify(Vectors.Activation("valid"), k, Vectors.MachineId, Vectors.NowMs, "1.0.0").Code);
        }
    }

    public class PairingTests
    {
        private static byte[] Pub(string key) { return Convert.FromBase64String(Vectors.Pairing.GetString(key)); }

        [Fact]
        public void SharedSecretMatchesThePythonVectorFromBothSides()
        {
            HKJsonObject p = Vectors.Pairing;
            using (System.Security.Cryptography.ECDiffieHellman addon = Vectors.EcKey(p.GetString("addon_private_d_hex"), p.GetString("addon_pub_b64")))
            using (System.Security.Cryptography.ECDiffieHellman hokma = Vectors.EcKey(p.GetString("hokma_private_d_hex"), p.GetString("hokma_pub_b64")))
            {
                Assert.Equal(p.GetString("shared_secret_sha256_hex"), HKSessionCrypto.ToHex(HKPairing.SharedSecret(addon, Pub("hokma_pub_b64"))));
                Assert.Equal(p.GetString("shared_secret_sha256_hex"), HKSessionCrypto.ToHex(HKPairing.SharedSecret(hokma, Pub("addon_pub_b64"))));
                Assert.Equal(p.GetString("addon_pub_b64"), Convert.ToBase64String(HKPairing.PublicPoint(addon)));
            }
        }

        [Fact]
        public void ConstantsMatchTheVector()
        {
            Assert.Equal(Vectors.Pairing.GetString("code_alphabet"), HKPairing.CodeAlphabet);
            Assert.Equal(Vectors.Pairing.GetLong("pbkdf2_iterations"), (long)HKPairing.PbkdfIterations);
            Assert.Equal(HKPairing.CodeLength, Vectors.Pairing.GetString("code").Length);
        }

        [Fact]
        public void CodeKeySecretConfirmationsKeysAndProofsMatchThePythonVector()
        {
            HKJsonObject p = Vectors.Pairing;
            byte[] s = Vectors.Hex(p.GetString("shared_secret_sha256_hex"));
            string nonceA = p.GetString("nonce_a");
            string nonceH = p.GetString("nonce_h");
            byte[] codeKey = HKPairing.CodeKey(p.GetString("code"), nonceA, Pub("addon_pub_b64"), Pub("hokma_pub_b64"));
            Assert.Equal(p.GetString("code_key_hex"), HKSessionCrypto.ToHex(codeKey));
            byte[] k = HKPairing.PairSecret(s, codeKey);
            Assert.Equal(p.GetString("pair_secret_k_hex"), HKSessionCrypto.ToHex(k));
            Assert.Equal(p.GetString("confirm_h"), HKPairing.ConfirmFromHokma(k, Pub("addon_pub_b64"), Pub("hokma_pub_b64"), nonceA));
            Assert.Equal(p.GetString("confirm_a"), HKPairing.ConfirmFromAddon(k, Pub("addon_pub_b64"), Pub("hokma_pub_b64"), nonceA));
            byte[] pairKey = HKPairing.PairKey(k, Vectors.MachineId, p.GetString("pair_id"));
            Assert.Equal(p.GetString("pair_key_hex"), HKSessionCrypto.ToHex(pairKey));
            Assert.Equal(p.GetString("proof_h"), HKPairing.ProofFromHokma(pairKey, Vectors.MachineId, nonceA, nonceH));
            Assert.Equal(p.GetString("proof_a"), HKPairing.ProofFromAddon(pairKey, Vectors.MachineId, nonceA, nonceH));
            Assert.Equal(p.GetString("session_key_hex"), HKSessionCrypto.ToHex(HKPairing.SessionKey(pairKey, nonceA, nonceH)));
        }

        [Fact]
        public void AWrongCodeGivesAnotherKeyAndAnotherConfirmation()
        {
            HKJsonObject p = Vectors.Pairing;
            byte[] s = Vectors.Hex(p.GetString("shared_secret_sha256_hex"));
            byte[] wrong = HKPairing.CodeKey("AAAAAAAA", p.GetString("nonce_a"), Pub("addon_pub_b64"), Pub("hokma_pub_b64"));
            Assert.NotEqual(p.GetString("code_key_hex"), HKSessionCrypto.ToHex(wrong));
            Assert.NotEqual(p.GetString("confirm_h"), HKPairing.ConfirmFromHokma(HKPairing.PairSecret(s, wrong), Pub("addon_pub_b64"), Pub("hokma_pub_b64"), p.GetString("nonce_a")));
        }

        [Theory]
        [InlineData("K7M2QX9R", "K7M2QX9R")]
        [InlineData("k7m2-qx9r", "K7M2QX9R")]
        [InlineData(" K7M2 QX9R ", "K7M2QX9R")]
        [InlineData("K7M2QX9", null)]
        [InlineData("K7M2QX9RR", null)]
        [InlineData("K7M2QX90", null)]
        [InlineData("K7M2QXIR", null)]
        [InlineData("", null)]
        [InlineData(null, null)]
        public void CodeInputIsNormalizedOrRefused(string typed, string expected)
        {
            Assert.Equal(expected, NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection.HKHokmaSession.NormalizeCode(typed));
        }

        [Fact]
        public void RejectsAPointThatIsNotUncompressedP256()
        {
            using (System.Security.Cryptography.ECDiffieHellman k = HKPairing.NewEphemeral())
            {
                Assert.Throws<ArgumentException>(delegate { HKPairing.SharedSecret(k, new byte[65]); });
                Assert.Throws<ArgumentException>(delegate { HKPairing.SharedSecret(k, new byte[10]); });
            }
        }

        [Fact]
        public void CSharpPairingRunWritesTheFileForPython()
        {
            using (System.Security.Cryptography.ECDiffieHellman addon = HKPairing.NewEphemeral())
            using (System.Security.Cryptography.ECDiffieHellman hokma = HKPairing.NewEphemeral())
            {
                byte[] pubA = HKPairing.PublicPoint(addon);
                byte[] pubH = HKPairing.PublicPoint(hokma);
                byte[] s = HKPairing.SharedSecret(addon, pubH);
                Assert.Equal(HKSessionCrypto.ToHex(s), HKSessionCrypto.ToHex(HKPairing.SharedSecret(hokma, pubA)));
                System.Text.StringBuilder codeBuilder = new System.Text.StringBuilder();
                byte[] random = HKSessionCrypto.RandomBytes(HKPairing.CodeLength);
                for (int i = 0; i < HKPairing.CodeLength; i++) codeBuilder.Append(HKPairing.CodeAlphabet[random[i] % HKPairing.CodeAlphabet.Length]);
                string code = codeBuilder.ToString();
                string nonceA = HKSessionCrypto.ToHex(HKSessionCrypto.RandomBytes(16));
                string nonceH = HKSessionCrypto.ToHex(HKSessionCrypto.RandomBytes(16));
                string pairId = Guid.NewGuid().ToString();
                string mid = Vectors.MachineId;
                byte[] codeKey = HKPairing.CodeKey(code, nonceA, pubA, pubH);
                byte[] k = HKPairing.PairSecret(s, codeKey);
                byte[] pairKey = HKPairing.PairKey(k, mid, pairId);
                HKJsonObject o = new HKJsonObject()
                    .Set("note", "TEST KEYS ONLY. Written by the C# tests: the Python suite recomputes every value from the two private scalars and the code.")
                    .Set("addon_private_d_hex", HKSessionCrypto.ToHex(addon.ExportParameters(true).D))
                    .Set("hokma_private_d_hex", HKSessionCrypto.ToHex(hokma.ExportParameters(true).D))
                    .Set("addon_pub_b64", Convert.ToBase64String(pubA))
                    .Set("hokma_pub_b64", Convert.ToBase64String(pubH))
                    .Set("mid", mid).Set("code", code).Set("nonce_a", nonceA).Set("nonce_h", nonceH).Set("pair_id", pairId)
                    .Set("shared_secret_sha256_hex", HKSessionCrypto.ToHex(s))
                    .Set("code_key_hex", HKSessionCrypto.ToHex(codeKey))
                    .Set("pair_secret_k_hex", HKSessionCrypto.ToHex(k))
                    .Set("addon_fingerprint", HKPairing.Fingerprint(pubA))
                    .Set("confirm_h", HKPairing.ConfirmFromHokma(k, pubA, pubH, nonceA))
                    .Set("confirm_a", HKPairing.ConfirmFromAddon(k, pubA, pubH, nonceA))
                    .Set("pair_key_hex", HKSessionCrypto.ToHex(pairKey))
                    .Set("proof_h", HKPairing.ProofFromHokma(pairKey, mid, nonceA, nonceH))
                    .Set("proof_a", HKPairing.ProofFromAddon(pairKey, mid, nonceA, nonceH))
                    .Set("session_key_hex", HKSessionCrypto.ToHex(HKPairing.SessionKey(pairKey, nonceA, nonceH)));
                File.WriteAllText(System.IO.Path.Combine(Vectors.Dir, "pairing_from_csharp.json"), HKJson.Serialize(o));
            }
        }
    }

    public class LocalStateTests
    {
        [Fact]
        public void StateSurvivesSaveAndLoadAndIsBoundToTheMachine()
        {
            HKMemorySecretStore mem = new HKMemorySecretStore();
            HKLocalStateStore a = new HKLocalStateStore(mem, "mid-a");
            HKLocalState s = a.Load();
            Assert.False(s.HasPair);
            s.PairId = "p1";
            s.PairKey = HKSessionCrypto.RandomBytes(32);
            s.Activation = "tok";
            s.BlockedReason = "revoked";
            a.Save(s);
            HKLocalState back = a.Load();
            Assert.True(back.HasPair);
            Assert.Equal("p1", back.PairId);
            Assert.Equal(HKSessionCrypto.ToHex(s.PairKey), HKSessionCrypto.ToHex(back.PairKey));
            Assert.Equal("tok", back.Activation);
            Assert.Equal("revoked", back.BlockedReason);
            Assert.False(new HKLocalStateStore(mem, "mid-b").Load().HasPair);
        }

        [Fact]
        public void BrokenBytesGiveAnEmptyState()
        {
            HKMemorySecretStore mem = new HKMemorySecretStore();
            mem.Save(new byte[] { 1, 2, 3 });
            Assert.False(new HKLocalStateStore(mem, "m").Load().HasPair);
        }

        [Fact]
        public void StoredBytesDoNotHoldThePairKeyInPlainHexOnlyThroughTheStore()
        {
            // The memory store is a test double; this documents what the store receives: JSON with the key as hex.
            HKMemorySecretStore mem = new HKMemorySecretStore();
            HKLocalStateStore st = new HKLocalStateStore(mem, "m");
            HKLocalState s = st.Load();
            s.PairId = "x";
            s.PairKey = new byte[32];
            st.Save(s);
            Assert.Contains("pair_key", System.Text.Encoding.UTF8.GetString(mem.Load()));
        }
    }

    public class EnvelopeTests
    {
        private static byte[] SampleKey() { return Vectors.Hex(Vectors.All.GetObject("envelope").GetString("session_key_hex")); }
        private static HKJsonObject SampleJson() { return Vectors.All.GetObject("envelope").GetObject("sample"); }

        [Fact]
        public void PythonMacVerifies()
        {
            HKJsonObject s = SampleJson();
            HKEnvelope e;
            Assert.True(HKEnvelope.TryParse(HKJson.Serialize(s), out e));
            Assert.True(e.VerifyMac(SampleKey()));
            Assert.Equal(s.GetString("mac"), HKEnvelope.ComputeMac(SampleKey(), e.T, e.Id, e.Seq, e.Ts, e.Body));
        }

        [Fact]
        public void EnvelopeKeyIsTheSessionKeyOfThePairingVector()
        {
            Assert.Equal(Vectors.Pairing.GetString("session_key_hex"), Vectors.All.GetObject("envelope").GetString("session_key_hex"));
        }

        [Fact]
        public void AlteredMacOrBodyFails()
        {
            HKEnvelope e;
            HKEnvelope.TryParse(HKJson.Serialize(SampleJson()), out e);
            e.Body = e.Body.Replace("Sim101", "Sim102");
            Assert.False(e.VerifyMac(SampleKey()));
            HKEnvelope.TryParse(HKJson.Serialize(SampleJson()), out e);
            e.Mac = (e.Mac[0] == '0' ? "1" : "0") + e.Mac.Substring(1);
            Assert.False(e.VerifyMac(SampleKey()));
        }

        [Fact]
        public void RoundTripKeepsTheBodyAsText()
        {
            HKEnvelope made = HKEnvelope.Create(SampleKey(), "ack", "id-1", 3, 1234, "{\"cmd_id\":\"c1\"}");
            HKEnvelope parsed;
            Assert.True(HKEnvelope.TryParse(made.ToJson(), out parsed));
            Assert.Equal("{\"cmd_id\":\"c1\"}", parsed.Body);
            Assert.True(parsed.VerifyMac(SampleKey()));
        }

        [Fact]
        public void PlainFramesAreNotEnvelopes()
        {
            string frame = HKEnvelope.PlainFrame("hello", new HKJsonObject().Set("proto", 2));
            HKEnvelope e;
            Assert.False(HKEnvelope.TryParse(frame, out e));
            string t;
            HKJsonObject body;
            Assert.True(HKEnvelope.TryParsePlain(frame, out t, out body));
            Assert.Equal("hello", t);
            Assert.Equal(2L, body.GetLong("proto"));
        }
    }

    public class ReplayGuardTests
    {
        private static byte[] Key() { return new byte[] { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32 }; }
        private const long Now = 1800000000000L;

        private static HKEnvelope Make(long seq, long ts) { return HKEnvelope.Create(Key(), "heartbeat", "id" + seq, seq, ts, "{}"); }

        [Fact]
        public void AcceptsGrowingSeqInsideTheWindow()
        {
            HKReplayGuard g = new HKReplayGuard(Key());
            Assert.Equal(HKGuardVerdict.Accepted, g.Check(Make(1, Now), Now));
            Assert.Equal(HKGuardVerdict.Accepted, g.Check(Make(2, Now - 29000), Now));
            Assert.Equal(HKGuardVerdict.Accepted, g.Check(Make(5, Now + 29000), Now));
        }

        [Fact]
        public void RejectsRepeatedSeq()
        {
            HKReplayGuard g = new HKReplayGuard(Key());
            g.Check(Make(4, Now), Now);
            Assert.Equal(HKGuardVerdict.ReplayedSeq, g.Check(Make(4, Now), Now));
            Assert.Equal(HKGuardVerdict.ReplayedSeq, g.Check(Make(3, Now), Now));
        }

        [Fact]
        public void RejectsA31SecondOldTimestamp()
        {
            HKReplayGuard g = new HKReplayGuard(Key());
            Assert.Equal(HKGuardVerdict.StaleTimestamp, g.Check(Make(1, Now - 31000), Now));
            Assert.Equal(HKGuardVerdict.StaleTimestamp, g.Check(Make(2, Now + 31000), Now));
        }

        [Fact]
        public void RejectsAlteredMac()
        {
            HKReplayGuard g = new HKReplayGuard(Key());
            HKEnvelope e = Make(1, Now);
            e.Mac = (e.Mac[0] == 'f' ? "e" : "f") + e.Mac.Substring(1);
            Assert.Equal(HKGuardVerdict.BadMac, g.Check(e, Now));
        }

        [Fact]
        public void ThreeInARowMustClose()
        {
            HKReplayGuard g = new HKReplayGuard(Key());
            g.Check(Make(1, Now), Now);
            g.Check(Make(1, Now), Now);
            g.Check(Make(1, Now), Now);
            Assert.False(g.MustClose);
            g.Check(Make(1, Now), Now);
            Assert.True(g.MustClose);
        }

        [Fact]
        public void AnAcceptedMessageResetsTheCount()
        {
            HKReplayGuard g = new HKReplayGuard(Key());
            g.Check(Make(1, Now), Now);
            g.Check(Make(1, Now), Now);
            g.Check(Make(1, Now), Now);
            Assert.Equal(HKGuardVerdict.Accepted, g.Check(Make(2, Now), Now));
            g.Check(Make(2, Now), Now);
            g.Check(Make(2, Now), Now);
            Assert.False(g.MustClose);
        }
    }
}
