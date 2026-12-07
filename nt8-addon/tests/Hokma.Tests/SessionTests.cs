using System;
using System.Collections.Generic;
using System.IO;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;
using Xunit;

namespace Hokma.Tests
{
    public class SessionTests
    {
        private sealed class Rig
        {
            public FakeClock Clock = new FakeClock(Vectors.NowMs);
            public FakeHost Host = new FakeHost();
            public FakeExecutor Exec = new FakeExecutor();
            public HKMemorySecretStore Secret = new HKMemorySecretStore();
            public FakeHokma Hokma;
            public HKHokmaSession Session;
            public HKSessionOptions Options;
            private int delivered;

            public Rig(bool paired = true, string activation = null, Action<HKSessionOptions> tweak = null, string version = "1.0.0")
            {
                if (paired)
                {
                    HKLocalState s = new HKLocalState { MachineId = Vectors.MachineId, PairId = Vectors.Pairing.GetString("pair_id"), PairKey = Vectors.Hex(Vectors.Pairing.GetString("pair_key_hex")), Activation = activation };
                    new HKLocalStateStore(Secret, Vectors.MachineId).Save(s);
                }
                Options = new HKSessionOptions
                {
                    MachineId = Vectors.MachineId,
                    PortalKeys = Vectors.Keys(),
                    AddonVersion = version,
                    SecretStore = Secret,
                    NonceFactory = delegate { return Vectors.Pairing.GetString("nonce_a"); },
                    EphemeralKeyFactory = delegate { return Vectors.EcKey(Vectors.Pairing.GetString("addon_private_d_hex"), Vectors.Pairing.GetString("addon_pub_b64")); }
                };
                if (tweak != null) tweak(Options);
                Hokma = new FakeHokma(Clock, Vectors.Hex(Vectors.Pairing.GetString("pair_key_hex")));
                Session = new HKHokmaSession(Host, Exec, Clock, Options);
            }

            /// <summary>Hands the AddOn's new output to the fake Hokma and feeds its answers back.</summary>
            public void Pump()
            {
                while (delivered < Host.Sent.Count)
                {
                    string answer = Hokma.Process(Host.Sent[delivered++]);
                    if (answer != null) Session.OnMessage(answer);
                }
            }

            public void Connect()
            {
                Session.OnConnected();
                Pump();
            }

            /// <summary>Hokma's owner confirmed the fingerprint: Hokma sends its offer.</summary>
            public void Offer()
            {
                Session.OnMessage(Vectors.OfferFrame());
                Pump();
            }

            public void Deliver(string type, HKJsonObject body)
            {
                Session.OnMessage(Hokma.Sign(type, body));
                Pump();
            }

            public void Expire(long exp)
            {
                Clock.NowMs = exp * 1000 + 1000;
                Session.Tick();
                Pump();
            }
        }

        private static HKJsonObject PlaceBody(string cmd)
        {
            return new HKJsonObject().Set("cmd_id", cmd).Set("account", "Sim101").Set("instrument", "ES 03-27").Set("side", "buy")
                .Set("type", "market").Set("qty", 1).Set("tif", "day").Set("client_tag", "t");
        }

        private static HKJsonObject Body(HKEnvelope e) { return HKJson.ParseObject(e.Body); }

        private static string Valid { get { return Vectors.Activation("valid"); } }

        // ---------------------------------------------------------------- handshake

        [Fact]
        public void PairedHandshakeMatchesTheVectorAndReachesLicensed()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            Assert.Equal(new List<string> { "hello", "auth_ok" }, r.Hokma.PlainReceived);
            Assert.Equal(Vectors.Pairing.GetString("proof_a"), r.Hokma.AuthOkProof);
            Assert.Equal("licensed", r.Hokma.AuthOkLicense);
            Assert.Equal(Vectors.Pairing.GetString("session_key_hex"), HKSessionCrypto.ToHex(r.Hokma.SessionKey));
            Assert.Equal(1, r.Exec.Snapshots);
            Assert.Empty(r.Host.ClosedReasons);
        }

        [Fact]
        public void PairedHelloCarriesProtoVersionMidNonceAndPairId()
        {
            Rig r = new Rig(true, Valid);
            r.Session.OnConnected();
            string t;
            HKJsonObject b;
            Assert.True(HKEnvelope.TryParsePlain(r.Host.Sent[0], out t, out b));
            Assert.Equal("hello", t);
            Assert.Equal(2L, b.GetLong("proto"));
            Assert.Equal("1.0.0", b.GetString("addon_version"));
            Assert.Equal(Vectors.MachineId, b.GetString("mid"));
            Assert.Equal(Vectors.Pairing.GetString("nonce_a"), b.GetString("nonce"));
            Assert.Equal(true, b.GetBool("paired"));
            Assert.Equal(Vectors.Pairing.GetString("pair_id"), b.GetString("pair_id"));
            Assert.False(b.Has("pub"));
            Assert.Equal(HKSessionState.Handshaking, r.Session.State);
        }

        [Fact]
        public void WrongProofSendsAuthFailBadProofAndCloses()
        {
            Rig r = new Rig(true, Valid);
            r.Hokma.CorruptProof = true;
            r.Session.OnConnected();
            r.Pump();
            string t;
            HKJsonObject b;
            Assert.True(HKEnvelope.TryParsePlain(r.Host.Sent[r.Host.Sent.Count - 1], out t, out b));
            Assert.Equal("auth_fail", t);
            Assert.Equal("bad_proof", b.GetString("code"));
            Assert.Single(r.Host.ClosedReasons);
            Assert.Equal(HKSessionState.Disconnected, r.Session.State);
            Assert.DoesNotContain("auth_ok", r.Hokma.PlainReceived);
        }

        [Fact]
        public void NothingGoesOutBeforeReady()
        {
            Rig r = new Rig(true, Valid);
            Assert.False(r.Session.Push("quote", new HKJsonObject()));
            r.Session.OnConnected();
            Assert.False(r.Session.Push("accounts", "[]"));
        }

        // ---------------------------------------------------------------- pairing (A5: Hokma shows the code, the AddOn proves first)

        private static string Code { get { return Vectors.Pairing.GetString("code"); } }

        private static List<string> PlainTypes(FakeHost host)
        {
            List<string> types = new List<string>();
            foreach (string text in host.Sent)
            {
                string t;
                HKJsonObject b;
                if (HKEnvelope.TryParsePlain(text, out t, out b)) types.Add(t);
            }
            return types;
        }

        private static HKJsonObject LastPlain(FakeHost host, string type)
        {
            for (int i = host.Sent.Count - 1; i >= 0; i--)
            {
                string t;
                HKJsonObject b;
                if (HKEnvelope.TryParsePlain(host.Sent[i], out t, out b) && t == type) return b;
            }
            return null;
        }

        /// <summary>An unpaired AddOn whose Hokma knows the vector code and whose owner already confirmed the fingerprint.</summary>
        private static Rig OfferedRig(Action<HKSessionOptions> tweak = null)
        {
            Rig r = new Rig(false, null, tweak);
            r.Hokma.PairingCode = Code;
            r.Connect();
            r.Offer();
            return r;
        }

        /// <summary>Second, third... connection of the same unpaired AddOn: new hello, new offer.</summary>
        private static void Reconnect(Rig r)
        {
            r.Session.OnClosed();
            r.Connect();
            r.Offer();
        }

        private static int FailOneAttempt(Rig r, string code)
        {
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(code));
            r.Pump();
            return r.Session.GetPairingInfo().LockSeconds;
        }

        [Fact]
        public void UnpairedAddOnSaysHelloWithAFreshPublicPointAndItsFingerprint()
        {
            Rig r = new Rig(false);
            Assert.Equal(HKSessionState.Unpaired, r.Session.State);
            r.Session.OnConnected();
            Assert.Single(r.Host.Sent);
            string t;
            HKJsonObject b;
            Assert.True(HKEnvelope.TryParsePlain(r.Host.Sent[0], out t, out b));
            Assert.Equal("hello", t);
            Assert.Equal(false, b.GetBool("paired"));
            Assert.Equal(Vectors.Pairing.GetString("addon_pub_b64"), b.GetString("pub"));
            Assert.Equal(2L, b.GetLong("proto"));
            Assert.Equal(NinjaTrader.NinjaScript.AddOns.HKHokma.HKAddonVersion.Current, b.GetString("addon_version"));
            Assert.Equal(HKSessionState.Unpaired, r.Session.State);
            HKPairingInfo info = r.Session.GetPairingInfo();
            Assert.True(info.Needed);
            Assert.True(info.Connected);
            Assert.Equal(Vectors.Pairing.GetString("addon_fingerprint"), info.Fingerprint);
            Assert.False(info.OfferReceived);
            Assert.False(info.WaitingForHokma);
        }

        [Fact]
        public void FingerprintIsTheFirst12HexOfSha256OfThePublicPointInThreeGroups()
        {
            Assert.Equal(Vectors.Pairing.GetString("addon_fingerprint"), HKPairing.Fingerprint(Convert.FromBase64String(Vectors.Pairing.GetString("addon_pub_b64"))));
            Assert.Matches("^[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$", Vectors.Pairing.GetString("addon_fingerprint"));
        }

        [Fact]
        public void UnpairedAddOnIgnoresEverythingButOfferBusyAndAnswersToItsOwnProof()
        {
            Rig r = new Rig(false);
            r.Session.OnConnected();
            int sent = r.Host.Sent.Count;
            r.Session.OnMessage(HKEnvelope.PlainFrame("auth", new HKJsonObject().Set("nonce", "x").Set("proof", "y")));
            r.Session.OnMessage(HKEnvelope.PlainFrame("place", PlaceBody("x")));
            r.Session.OnMessage("{\"t\":\"place\",\"id\":\"1\",\"seq\":1,\"ts\":1,\"body\":\"{}\",\"mac\":\"00\"}");
            // a pair_ok or pair_fail nobody asked for (no code was sent) gets no answer and pairs nothing
            r.Session.OnMessage(HKEnvelope.PlainFrame("pair_ok", new HKJsonObject().Set("pair_id", "p").Set("confirm", new string('a', 64))));
            r.Session.OnMessage(HKEnvelope.PlainFrame("pair_fail", new HKJsonObject().Set("code", "bad_code")));
            r.Session.OnMessage(HKEnvelope.PlainFrame("pair_request", new HKJsonObject().Set("pub", Vectors.Pairing.GetString("hokma_pub_b64")).Set("confirm", Vectors.Pairing.GetString("confirm_h"))));
            Assert.Equal(sent, r.Host.Sent.Count);
            Assert.Empty(r.Exec.Calls);
            Assert.False(r.Session.Push("accounts", "[]"));
            Assert.False(r.Session.Paired);
            Assert.Equal(0, r.Session.GetPairingInfo().LockSeconds);
            Assert.False(r.Session.GetPairingInfo().OfferReceived);
        }

        [Fact]
        public void TheCodeBoxOnlyWorksAfterHokmasOffer()
        {
            Rig r = new Rig(false);
            Assert.Equal(HKPairAttempt.NotConnected, r.Session.Pair(Code));
            r.Connect();
            Assert.Equal(HKPairAttempt.WaitingForOffer, r.Session.Pair(Code));
            Assert.Equal(new List<string> { "hello" }, PlainTypes(r.Host));
            r.Offer();
            Assert.True(r.Session.GetPairingInfo().OfferReceived);
            Assert.Equal(HKPairAttempt.BadFormat, r.Session.Pair("123456"));
            Assert.Equal(HKPairAttempt.BadFormat, r.Session.Pair("K7M2QX9"));
            Assert.Equal(HKPairAttempt.BadFormat, r.Session.Pair("K7M2QX90"));
            Assert.Equal(new List<string> { "hello" }, PlainTypes(r.Host));
        }

        [Fact]
        public void AnOfferThatIsNotAPointOrComesTwiceIsIgnored()
        {
            Rig r = new Rig(false);
            r.Hokma.PairingCode = Code;
            r.Connect();
            r.Session.OnMessage(HKEnvelope.PlainFrame("pair_offer", new HKJsonObject().Set("pub", "not base64 !")));
            r.Session.OnMessage(HKEnvelope.PlainFrame("pair_offer", new HKJsonObject().Set("pub", Convert.ToBase64String(new byte[65]))));
            r.Session.OnMessage(HKEnvelope.PlainFrame("pair_offer", new HKJsonObject()));
            Assert.False(r.Session.GetPairingInfo().OfferReceived);
            r.Offer();
            Assert.True(r.Session.GetPairingInfo().OfferReceived);
            // a second offer (another key) must not replace the first one
            using (System.Security.Cryptography.ECDiffieHellman other = HKPairing.NewEphemeral())
                r.Session.OnMessage(HKEnvelope.PlainFrame("pair_offer", new HKJsonObject().Set("pub", Convert.ToBase64String(HKPairing.PublicPoint(other)))));
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Pump();
            Assert.True(r.Session.Paired);
        }

        [Fact]
        public void PairedAddOnDoesNotPairAgain()
        {
            Rig r = new Rig(true, Valid);
            r.Session.OnConnected();
            Assert.Equal(HKPairAttempt.NotNeeded, r.Session.Pair(Code));
        }

        [Fact]
        public void TheAddOnProvesFirstAndHokmaNeverSendsAnythingVerifiableBeforeIt()
        {
            Rig r = new Rig(false);
            r.Hokma.PairingCode = Code;
            r.Connect();
            Assert.Empty(r.Hokma.EmittedTypes);
            // the offer is only a public key
            string t;
            HKJsonObject frame;
            Assert.True(HKEnvelope.TryParsePlain(Vectors.OfferFrame(), out t, out frame));
            Assert.Equal("pair_offer", t);
            Assert.Equal(new List<string> { "pub" }, new List<string>(frame.Keys));
            r.Offer();
            Assert.Empty(r.Hokma.EmittedTypes);
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            Assert.Equal("pair_begin", PlainTypes(r.Host)[PlainTypes(r.Host).Count - 1]);
            HKJsonObject begin = LastPlain(r.Host, "pair_begin");
            Assert.Equal(new List<string> { "confirm" }, new List<string>(begin.Keys));
            Assert.Equal(Vectors.Pairing.GetString("confirm_a"), begin.GetString("confirm"));
            Assert.Empty(r.Hokma.EmittedTypes);     // Hokma has not been asked anything verifiable yet: the AddOn went first
            r.Pump();
            Assert.Equal(new List<string> { "pair_ok" }, r.Hokma.EmittedTypes);
        }

        [Fact]
        public void RightCodePairsStoresTheKeyAndContinuesWithTheHandshake()
        {
            Rig r = OfferedRig();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code.ToLowerInvariant().Insert(4, " ")));
            Assert.True(r.Session.GetPairingInfo().WaitingForHokma);
            r.Pump();
            HKJsonObject p = Vectors.Pairing;
            Assert.Equal(new List<string> { "hello", "pair_begin", "hello" }, PlainTypes(r.Host).GetRange(0, 3));
            Assert.True(r.Session.Paired);
            HKLocalState saved = new HKLocalStateStore(r.Secret, Vectors.MachineId).Load();
            Assert.Equal(p.GetString("pair_key_hex"), HKSessionCrypto.ToHex(saved.PairKey));
            Assert.Equal(p.GetString("pair_id"), saved.PairId);
            Assert.Equal(p.GetString("session_key_hex"), HKSessionCrypto.ToHex(r.Hokma.SessionKey));
            Assert.Equal(HKSessionState.Expired, r.Session.State);       // paired, handshake done, no activation yet
            Assert.Equal("none", r.Hokma.AuthOkLicense);
            Assert.False(r.Session.GetPairingInfo().Needed);
            Assert.Equal(0, r.Session.GetPairingInfo().LockSeconds);
        }

        [Fact]
        public void TheCodeItselfNeverGoesOutOnTheWire()
        {
            Rig r = OfferedRig();
            r.Session.Pair(Code);
            r.Pump();
            foreach (string text in r.Host.Sent)
            {
                Assert.DoesNotContain(Code, text);
                Assert.DoesNotContain(Vectors.Pairing.GetString("code_key_hex"), text);
                Assert.DoesNotContain(Vectors.Pairing.GetString("pair_secret_k_hex"), text);
            }
        }

        [Fact]
        public void WrongCodeIsOneAttemptTheCodeDiesAndTheAddOnWaits()
        {
            Rig r = OfferedRig();
            int wait = FailOneAttempt(r, "AAAAAAAA");
            Assert.Equal(30, wait);
            Assert.False(r.Session.Paired);
            Assert.Equal(new List<string> { "pair_failed" }, r.Host.ClosedReasons);
            HKPairingInfo info = r.Session.GetPairingInfo();
            Assert.Equal(HKPairNotice.BadCode, info.Notice);
            Assert.False(info.OfferReceived);
            Assert.False(info.WaitingForHokma);
            Assert.Null(new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().PairId);
        }

        [Fact]
        public void OnlyOneAttemptPerCodeOnAConnection()
        {
            Rig r = OfferedRig();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair("AAAAAAAA"));
            // before Hokma answers, a second try is refused and sends nothing more
            int sent = r.Host.Sent.Count;
            Assert.Equal(HKPairAttempt.InProgress, r.Session.Pair(Code));
            Assert.Equal(sent, r.Host.Sent.Count);
            r.Pump();
            // after the failure even the right code is useless until Hokma makes a new one: the offer is gone and the wait runs
            Assert.Equal(HKPairAttempt.NotConnected, r.Session.Pair(Code));
            r.Session.OnClosed();
            r.Connect();
            r.Offer();
            Assert.Equal(HKPairAttempt.Locked, r.Session.Pair(Code));
            r.Clock.NowMs += 31000;
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Pump();
            Assert.True(r.Session.Paired);
        }

        [Fact]
        public void TheWaitGrowsFrom30SecondsTo2MinutesTo10MinutesThenTheHour()
        {
            Rig r = OfferedRig();
            Assert.Equal(30, FailOneAttempt(r, "AAAAAAAA"));
            r.Clock.NowMs += 31000;
            Reconnect(r);
            Assert.Equal(120, FailOneAttempt(r, "AAAAAAAA"));
            r.Clock.NowMs += 121000;
            Reconnect(r);
            // the third failed attempt inside an hour: the hourly cap wins over the 10 minutes
            int third = FailOneAttempt(r, "AAAAAAAA");
            Assert.InRange(third, 600, 3600);
            Assert.True(third > 3000, "locked for about the rest of the hour, was " + third);
        }

        [Fact]
        public void TheTenMinuteWaitAppliesWhenTheEarlierFailuresAreOlderThanAnHour()
        {
            Rig r = OfferedRig();
            FailOneAttempt(r, "AAAAAAAA");
            r.Clock.NowMs += 70 * 60000;
            Reconnect(r);
            FailOneAttempt(r, "AAAAAAAA");
            r.Clock.NowMs += 70 * 60000;
            Reconnect(r);
            Assert.Equal(600, FailOneAttempt(r, "AAAAAAAA"));
            r.Clock.NowMs += 70 * 60000;
            Reconnect(r);
            Assert.Equal(3600, FailOneAttempt(r, "AAAAAAAA"));     // fourth: the last step, one hour
        }

        [Fact]
        public void ThreeFailedAttemptsInAnHourLockUntilTheHourPasses()
        {
            Rig r = OfferedRig();
            for (int round = 0; round < 3; round++)
            {
                if (round > 0)
                {
                    r.Clock.NowMs += 11 * 60000;
                    Reconnect(r);
                }
                FailOneAttempt(r, "AAAAAAAA");
            }
            r.Clock.NowMs += 12 * 60000;
            Reconnect(r);
            Assert.Equal(HKPairAttempt.Locked, r.Session.Pair(Code));
            r.Clock.NowMs += 61 * 60000;
            r.Session.OnClosed();
            r.Connect();
            r.Offer();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Pump();
            Assert.True(r.Session.Paired);
        }

        [Fact]
        public void PairingWorksAgainAfterOneMistakeAndTheWait()
        {
            Rig r = OfferedRig();
            FailOneAttempt(r, "AAAAAAAA");
            r.Clock.NowMs += 31000;
            Reconnect(r);
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Pump();
            Assert.True(r.Session.Paired);
            Assert.Equal(0, r.Session.GetPairingInfo().LockSeconds);
        }

        [Fact]
        public void TheOfferExpiresAfterFiveMinutesWithoutCostingAnAttempt()
        {
            Rig r = OfferedRig();
            r.Clock.NowMs += HKHokmaSession.CodeLifetimeMs - 1000;
            r.Session.Tick();
            Assert.Empty(r.Host.ClosedReasons);
            r.Clock.NowMs += 1000;
            r.Session.Tick();
            Assert.Equal(new List<string> { "pair_code_expired" }, r.Host.ClosedReasons);
            HKPairingInfo info = r.Session.GetPairingInfo();
            Assert.Equal(HKPairNotice.Expired, info.Notice);
            Assert.Equal(0, info.LockSeconds);
            Assert.False(info.OfferReceived);
            // asking again in Hokma works at once
            r.Session.OnClosed();
            r.Connect();
            r.Offer();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
        }

        [Fact]
        public void TypingAfterTheLifeOfTheCodeIsRefusedWithoutSendingAnything()
        {
            Rig r = OfferedRig();
            r.Clock.NowMs += 299000;
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            Rig late = OfferedRig();
            late.Clock.NowMs += HKHokmaSession.CodeLifetimeMs;
            int sent = late.Host.Sent.Count;
            Assert.Equal(HKPairAttempt.CodeExpired, late.Session.Pair(Code));
            Assert.Equal(sent, late.Host.Sent.Count);
        }

        [Fact]
        public void AFakeServerThatDoesNotKnowTheCodeLearnsOnlyHelloAndConfirmAAndGetsNothingSaved()
        {
            Rig r = new Rig(false);
            r.Hokma.PairingCode = null;           // impostor: no code
            r.Connect();
            r.Offer();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Pump();
            Assert.Equal(new List<string> { "hello", "pair_begin" }, PlainTypes(r.Host));
            Assert.Equal(Vectors.Pairing.GetString("confirm_a"), r.Hokma.ConfirmReceived);
            Assert.False(r.Session.Paired);
            Assert.Null(new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().PairKey);
            Assert.Equal(HKPairNotice.Unverified, r.Session.GetPairingInfo().Notice);
            Assert.Equal(new List<string> { "pair_unverified" }, r.Host.ClosedReasons);
            Assert.True(r.Session.GetPairingInfo().LockSeconds > 0);
            // what a recorder got is not enough to check a guess without the 200000 iterations: the confirmation changes with every code
            byte[] pubA = Convert.FromBase64String(Vectors.Pairing.GetString("addon_pub_b64"));
            byte[] pubH = Convert.FromBase64String(Vectors.Pairing.GetString("hokma_pub_b64"));
            byte[] s = Hokma_Secret();
            byte[] kWrong = HKPairing.PairSecret(s, HKPairing.CodeKey("AAAAAAAA", Vectors.Pairing.GetString("nonce_a"), pubA, pubH));
            Assert.NotEqual(r.Hokma.ConfirmReceived, HKPairing.ConfirmFromAddon(kWrong, pubA, pubH, Vectors.Pairing.GetString("nonce_a")));
        }

        private static byte[] Hokma_Secret()
        {
            return Vectors.Hex(Vectors.Pairing.GetString("shared_secret_sha256_hex"));
        }

        [Fact]
        public void HokmaSayingItIsBusyShowsTheNoticeAndDoesNotCostAnAttempt()
        {
            Rig r = new Rig(false);
            r.Hokma.Busy = true;
            r.Connect();
            Assert.Equal(new List<string> { "pair_busy" }, r.Hokma.EmittedTypes);
            Assert.Equal(new List<string> { "pair_busy" }, r.Host.ClosedReasons);
            HKPairingInfo info = r.Session.GetPairingInfo();
            Assert.Equal(HKPairNotice.Busy, info.Notice);
            Assert.Equal(0, info.LockSeconds);
            Assert.Equal(HKSessionState.Unpaired, r.Session.State);
            // the next try, once Hokma has a new code, starts clean
            r.Session.OnClosed();
            r.Hokma.Busy = false;
            r.Hokma.PairingCode = Code;
            r.Connect();
            r.Offer();
            Assert.Equal(HKPairNotice.None, r.Session.GetPairingInfo().Notice);
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
        }

        [Fact]
        public void ConnectionLostAfterTheCodeWasSentSpendsTheAttempt()
        {
            Rig r = OfferedRig();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Session.OnClosed();         // Hokma never answered
            HKPairingInfo info = r.Session.GetPairingInfo();
            Assert.Equal(HKPairNotice.BadCode, info.Notice);
            Assert.Equal(30, info.LockSeconds);
        }

        [Fact]
        public void HokmaThatNeverAnswersTheProofTimesOutAndSpendsTheAttempt()
        {
            Rig r = OfferedRig();
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Clock.NowMs += HKHokmaSession.HandshakeTimeoutMs;
            r.Session.Tick();
            Assert.Equal(new List<string> { "pair_timeout" }, r.Host.ClosedReasons);
            Assert.Equal(30, r.Session.GetPairingInfo().LockSeconds);
        }

        [Fact]
        public void FailureToStoreThePairDoesNotPair()
        {
            Rig r = OfferedRig(delegate (HKSessionOptions o) { o.SecretStore = new FailingStore(); });
            Assert.Equal(HKPairAttempt.Started, r.Session.Pair(Code));
            r.Pump();
            Assert.Contains("store_failed", PlainTypesWithCodes(r.Host));
            Assert.False(r.Session.Paired);
            Assert.Equal(HKPairNotice.StoreFailed, r.Session.GetPairingInfo().Notice);
        }

        private static List<string> PlainTypesWithCodes(FakeHost host)
        {
            List<string> codes = new List<string>();
            foreach (string text in host.Sent)
            {
                string t;
                HKJsonObject b;
                if (HKEnvelope.TryParsePlain(text, out t, out b) && t == "pair_fail") codes.Add(b.GetString("code"));
            }
            return codes;
        }

        private sealed class FailingStore : HKISecretStore
        {
            public byte[] Load() { return null; }
            public void Save(byte[] data) { throw new IOException("disk full"); }
            public void Delete() { }
        }

        // ---------------------------------------------------------------- commands and license

        [Fact]
        public void PlaceRunsWhenLicensedAndAnswersAck()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Deliver("place", PlaceBody("c1"));
            Assert.Equal("place:Sim101:ES 03-27:buy:1", r.Exec.Calls[0]);
            HKJsonObject ack = Body(r.Hokma.Last("ack"));
            Assert.Equal("c1", ack.GetString("cmd_id"));
            Assert.Equal("ord-1", ack.GetString("order_id"));
        }

        [Fact]
        public void BrokerRefusalBecomesReject()
        {
            Rig r = new Rig(true, Valid);
            r.Exec.NextPlace = HKCommandOutcome.Rejected("unknown_account", "no such account");
            r.Connect();
            r.Deliver("place", PlaceBody("c2"));
            HKJsonObject rej = Body(r.Hokma.Last("reject"));
            Assert.Equal("unknown_account", rej.GetString("code"));
            Assert.Equal("c2", rej.GetString("cmd_id"));
        }

        [Fact]
        public void MalformedOrderIsBadOrderAndNeverReachesNinjaTrader()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            HKJsonObject b = PlaceBody("c3");
            b.Set("qty", 0);
            r.Deliver("place", b);
            Assert.Empty(r.Exec.Calls);
            Assert.Equal("bad_order", Body(r.Hokma.Last("reject")).GetString("code"));
            HKJsonObject limit = PlaceBody("c4");
            limit.Set("type", "limit");
            r.Deliver("place", limit);
            Assert.Equal("bad_order", Body(r.Hokma.Last("reject")).GetString("code"));
        }

        [Fact]
        public void NoActivationMeansExpiredPlaceAndModifyRejectedCancelAndFlattenPass()
        {
            Rig r = new Rig(true, null);
            r.Connect();
            Assert.Equal(HKSessionState.Expired, r.Session.State);
            Assert.Equal("none", r.Hokma.AuthOkLicense);
            AssertExpiredBehaviour(r);
        }

        [Fact]
        public void ActivationEndingMidSessionExpiresItAndTheClockIsCheckedOnEachCommand()
        {
            Rig r = new Rig(true, Vectors.Activation("ends_with_membership"));
            r.Connect();
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            long exp = Vectors.All.GetObject("activation").GetObject("claims").GetLong("iat").Value + 3600;
            // no Tick in between: the command itself must notice the expiry
            r.Clock.NowMs = exp * 1000 + 1000;
            r.Deliver("place", PlaceBody("late"));
            Assert.Equal("license_expired", Body(r.Hokma.Last("reject")).GetString("code"));
            Assert.Empty(r.Exec.Calls);
            r.Session.Tick();
            Assert.Equal(HKSessionState.Expired, r.Session.State);
            AssertExpiredBehaviour(r);
        }

        private static void AssertExpiredBehaviour(Rig r)
        {
            r.Deliver("place", PlaceBody("e1"));
            Assert.Equal("license_expired", Body(r.Hokma.Last("reject")).GetString("code"));
            r.Deliver("modify", new HKJsonObject().Set("cmd_id", "e2").Set("account", "Sim101").Set("order_id", "o1").Set("limit", 5000.25));
            Assert.Equal("license_expired", Body(r.Hokma.Last("reject")).GetString("code"));
            Assert.Empty(r.Exec.Calls);
            r.Deliver("cancel", new HKJsonObject().Set("cmd_id", "e3").Set("account", "Sim101").Set("order_id", "o1"));
            Assert.Equal("e3", Body(r.Hokma.Last("ack")).GetString("cmd_id"));
            r.Deliver("flatten", new HKJsonObject().Set("cmd_id", "e4").Set("account", "Sim101"));
            Assert.Equal("e4", Body(r.Hokma.Last("ack")).GetString("cmd_id"));
            Assert.Equal(new List<string> { "cancel:o1", "flatten:Sim101" }, r.Exec.Calls);
            Assert.True(r.Session.Push("quote", new HKJsonObject().Set("instrument", "ES 03-27").Set("last", 5000.5)));
        }

        [Fact]
        public void ValidActivationMessageLicensesAndIsStored()
        {
            Rig r = new Rig(true, null);
            r.Connect();
            r.Deliver("activation", new HKJsonObject().Set("token", Valid));
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            Assert.Equal("activation", Body(r.Hokma.Last("ack")).GetString("cmd_id"));
            Assert.Equal(Valid, new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().Activation);
            r.Deliver("place", PlaceBody("after"));
            Assert.Equal("place:Sim101:ES 03-27:buy:1", r.Exec.Calls[0]);
        }

        [Fact]
        public void StoredActivationSurvivesARestart()
        {
            Rig r = new Rig(true, null);
            r.Connect();
            r.Deliver("activation", new HKJsonObject().Set("token", Valid));
            HKHokmaSession again = new HKHokmaSession(new FakeHost(), new FakeExecutor(), r.Clock, r.Options);
            Assert.Equal(Valid, new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().Activation);
            Assert.Equal(Vectors.ClaimsExp * 1000, again.ActivationExpiresAtMs);
        }

        [Theory]
        [InlineData("tampered_signature", "bad_signature")]
        [InlineData("wrong_aud", "bad_aud")]
        [InlineData("wrong_iss", "bad_iss")]
        [InlineData("expired", "expired")]
        [InlineData("future_iat", "not_yet_valid")]
        [InlineData("wrong_mid", "wrong_machine")]
        [InlineData("wrong_ent", "wrong_entitlement")]
        [InlineData("unknown_kid", "bad_kid")]
        [InlineData("signed_by_other_key", "bad_signature")]
        public void BadActivationIsRefusedAndNothingChanges(string name, string code)
        {
            Rig r = new Rig(true, null);
            r.Connect();
            r.Deliver("activation", new HKJsonObject().Set("token", Vectors.Activation(name)));
            HKJsonObject rej = Body(r.Hokma.Last("reject"));
            Assert.Equal("activation", rej.GetString("cmd_id"));
            Assert.Equal("activation_refused", rej.GetString("code"));
            Assert.Equal(code, rej.GetString("detail"));
            Assert.Equal(HKSessionState.Expired, r.Session.State);
            Assert.Null(new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().Activation);
        }

        [Fact]
        public void ActivationForAnotherUserOnTheSameMachineIsAccepted()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            HKJsonObject c = Vectors.BaseClaims().Set("sub", 777).Set("jti", "other-user");
            r.Deliver("activation", new HKJsonObject().Set("token", Vectors.MintActivation(c, "k1")));
            Assert.Equal("activation", Body(r.Hokma.Last("ack")).GetString("cmd_id"));
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
        }

        [Fact]
        public void ActivationThatNeedsANewerAddOnBlocksIt()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Deliver("activation", new HKJsonObject().Set("token", Vectors.Activation("min_version_2")));
            Assert.Equal("version_outdated", Body(r.Hokma.Last("reject")).GetString("detail"));
            Assert.Equal(HKSessionState.Blocked, r.Session.State);
            r.Deliver("place", PlaceBody("b1"));
            HKJsonObject rej = Body(r.Hokma.Last("reject"));
            Assert.Equal("license_expired", rej.GetString("code"));
            Assert.Equal("blocked", rej.GetString("detail"));
            Assert.Empty(r.Exec.Calls);
            r.Deliver("cancel", new HKJsonObject().Set("cmd_id", "b2").Set("account", "Sim101").Set("order_id", "o1"));
            Assert.Equal("b2", Body(r.Hokma.Last("ack")).GetString("cmd_id"));
        }

        [Fact]
        public void BlockedVersionStaysBlockedAfterARestartUntilAValidActivationArrives()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Deliver("activation", new HKJsonObject().Set("token", Vectors.Activation("blocked_1_0_0")));
            Assert.Equal(HKSessionState.Blocked, r.Session.State);
            HKHokmaSession again = new HKHokmaSession(new FakeHost(), new FakeExecutor(), r.Clock, r.Options);
            Assert.Equal(HKSessionState.Blocked, again.State);
            // even a newer AddOn starts blocked: the block only lifts with a new valid activation
            r.Options.AddonVersion = "1.0.1";
            HKHokmaSession newer = new HKHokmaSession(new FakeHost(), new FakeExecutor(), r.Clock, r.Options);
            Assert.Equal(HKSessionState.Blocked, newer.State);
        }

        [Fact]
        public void RevokeDeletesTheActivationAndBlocksUntilANewOne()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            r.Deliver("revoke", new HKJsonObject().Set("reason", "revoked"));
            Assert.Equal("revoke", Body(r.Hokma.Last("ack")).GetString("cmd_id"));
            Assert.Equal(HKSessionState.Blocked, r.Session.State);
            HKLocalState saved = new HKLocalStateStore(r.Secret, Vectors.MachineId).Load();
            Assert.Null(saved.Activation);
            Assert.Equal("revoked", saved.BlockedReason);
            r.Deliver("place", PlaceBody("x"));
            Assert.Equal("license_expired", Body(r.Hokma.Last("reject")).GetString("code"));
            r.Deliver("activation", new HKJsonObject().Set("token", Valid));
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            Assert.Null(new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().BlockedReason);
        }

        [Fact]
        public void RevokedStaysBlockedAfterARestart()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Deliver("revoke", new HKJsonObject().Set("reason", "revoked"));
            HKHokmaSession again = new HKHokmaSession(new FakeHost(), new FakeExecutor(), r.Clock, r.Options);
            Assert.Equal(HKSessionState.Blocked, again.State);
            Assert.Equal("revoked", again.BlockedReason);
            Assert.Null(new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().Activation);
        }

        [Fact]
        public void RevokeWithVersionBlockedReasonIsKept()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Deliver("revoke", new HKJsonObject().Set("reason", "version_blocked"));
            Assert.Equal("version_blocked", new HKLocalStateStore(r.Secret, Vectors.MachineId).Load().BlockedReason);
        }

        [Fact]
        public void StartingWithAnAlreadyOutdatedStoredActivationIsBlocked()
        {
            Rig r = new Rig(true, Vectors.Activation("min_version_2"));
            Assert.Equal(HKSessionState.Blocked, r.Session.State);
        }

        // ---------------------------------------------------------------- replay, heartbeat, misc

        [Fact]
        public void ReplayedMessageIsIgnoredAndThreeInARowCloseTheSession()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            string once = r.Hokma.Sign("place", PlaceBody("dup"));
            r.Session.OnMessage(once);
            r.Pump();
            Assert.Single(r.Exec.Calls);
            r.Session.OnMessage(once);
            r.Session.OnMessage(once);
            Assert.Single(r.Exec.Calls);
            Assert.Empty(r.Host.ClosedReasons);
            r.Session.OnMessage(once);
            Assert.Equal(new List<string> { "replay_guard" }, r.Host.ClosedReasons);
            Assert.Equal(HKSessionState.Disconnected, r.Session.State);
        }

        [Fact]
        public void OldTimestampAndForgedMacAreRefused()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Hokma.Seq++;
            string old = HKEnvelope.Create(r.Hokma.SessionKey, "place", "x1", r.Hokma.Seq, r.Clock.NowMs - 31000, HKJson.Serialize(PlaceBody("old"))).ToJson();
            r.Session.OnMessage(old);
            HKEnvelope forged = HKEnvelope.Create(new byte[32], "place", "x2", r.Hokma.Seq + 1, r.Clock.NowMs, HKJson.Serialize(PlaceBody("forged")));
            r.Session.OnMessage(forged.ToJson());
            Assert.Empty(r.Exec.Calls);
            Assert.Empty(r.Host.ClosedReasons);
        }

        [Fact]
        public void HeartbeatEveryFiveSecondsAndTimeoutAtFifteen()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            int before = r.Host.Sent.Count;
            r.Clock.NowMs += 5000;
            r.Session.Tick();
            r.Pump();
            Assert.Equal(before + 1, r.Host.Sent.Count);
            Assert.Equal("heartbeat", r.Hokma.Last("heartbeat").T);
            r.Clock.NowMs += 15000;
            r.Session.Tick();
            Assert.Equal(new List<string> { "heartbeat_timeout" }, r.Host.ClosedReasons);
            Assert.Equal(HKSessionState.Disconnected, r.Session.State);
        }

        // ---------------------------------------------------------------- saturation: orders never dropped, quotes merged

        private static HKJsonObject QuoteBody(string instrument, double last)
        {
            return new HKJsonObject().Set("instrument", instrument).Set("last", last);
        }

        [Fact]
        public void QuotesAreMergedToTheLatestPerInstrumentAndNeverGoThroughTheOperationPath()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            int sentBefore = r.Host.Sent.Count;
            for (int i = 1; i <= 5000; i++)
            {
                Assert.True(r.Session.Push("quote", QuoteBody("ES 03-27", 5000 + i)));
                Assert.True(r.Session.Push("quote", QuoteBody("NQ 03-27", 20000 + i)));
            }
            // nothing used the operation path: the transport was not even asked to hold one of them
            Assert.Equal(sentBefore, r.Host.Sent.Count);
            Assert.True(r.Host.QuotePings > 0);
            Assert.Equal(9998, r.Session.QuotesMerged);

            string first = r.Session.TakeQuote();
            string second = r.Session.TakeQuote();
            Assert.NotNull(first);
            Assert.NotNull(second);
            Assert.Null(r.Session.TakeQuote());
            r.Hokma.Process(first);
            r.Hokma.Process(second);     // the fake verifies the mac and that seq grows
            HKJsonObject a = Body(r.Hokma.Received[r.Hokma.Received.Count - 2]);
            HKJsonObject b = Body(r.Hokma.Received[r.Hokma.Received.Count - 1]);
            Assert.Equal("ES 03-27", a.GetString("instrument"));
            Assert.Equal(10000.0, a.GetDouble("last"));
            Assert.Equal("NQ 03-27", b.GetString("instrument"));
            Assert.Equal(25000.0, b.GetDouble("last"));
        }

        [Fact]
        public void AQuoteTakenLaterGetsASequenceAfterTheOrdersQueuedBeforeIt()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Session.Push("quote", QuoteBody("ES 03-27", 1));
            r.Session.Push("order", new HKJsonObject().Set("account", "Sim101").Set("order_id", "o1").Set("state", "working"));
            r.Session.Push("quote", QuoteBody("ES 03-27", 2));
            r.Pump();                                   // the order goes out first (operation path)
            r.Hokma.Process(r.Session.TakeQuote());     // then the quote, with the newest value and a later seq
            HKEnvelope order = r.Hokma.Last("order");
            HKEnvelope quote = r.Hokma.Last("quote");
            Assert.True(quote.Seq > order.Seq);
            Assert.Equal(2.0, Body(quote).GetDouble("last"));
        }

        [Fact]
        public void QuotesWaitingAreDroppedWhenTheConnectionEnds()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Session.Push("quote", QuoteBody("ES 03-27", 1));
            r.Session.OnClosed("overflow");
            Assert.Null(r.Session.TakeQuote());
            Assert.False(r.Session.Push("quote", QuoteBody("ES 03-27", 2)));
        }

        [Fact]
        public void OverflowClosureLeavesTheSessionDisconnectedWithTheReason()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            r.Session.OnClosed("overflow");
            Assert.Equal(HKSessionState.Disconnected, r.Session.State);
            Assert.Equal("overflow", r.Session.Detail);
            Assert.False(r.Session.Push("order", new HKJsonObject().Set("order_id", "o1")));
        }

        [Fact]
        public void HeartbeatGoesThroughTheHeartbeatPath()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Clock.NowMs += 5000;
            r.Session.Tick();
            Assert.Equal(1, r.Host.Heartbeats);
        }

        [Fact]
        public void SnapshotAfterReconnectReturnsAccountsPositionsAndOrdersOfEveryAccount()
        {
            Rig r = new Rig(true, Valid);
            r.Exec.OnSnapshot = delegate
            {
                r.Session.Push("accounts", "{\"items\":[{\"name\":\"Sim101\"},{\"name\":\"Live1\"}]}");
                foreach (string acct in new[] { "Sim101", "Live1" })
                {
                    r.Session.Push("account_update", new HKJsonObject().Set("account", acct).Set("net_liq", 100000.0));
                    r.Session.Push("positions", new HKJsonObject().Set("account", acct));
                }
                r.Session.Push("order", new HKJsonObject().Set("account", "Sim101").Set("order_id", "w1").Set("state", "working"));
                r.Session.Push("order", new HKJsonObject().Set("account", "Live1").Set("order_id", "f1").Set("state", "filled"));
                r.Session.Push("execution", new HKJsonObject().Set("account", "Live1").Set("exec_id", "e1").Set("order_id", "f1"));
                r.Session.Push("quote", QuoteBody("ES 03-27", 5000));
            };
            r.Connect();
            Assert.Equal(1, r.Exec.Snapshots);

            // the queue overflowed: the transport closes, the link retries with a fresh handshake
            r.Session.OnClosed("overflow");
            r.Hokma = new FakeHokma(r.Clock, Vectors.Hex(Vectors.Pairing.GetString("pair_key_hex")));
            r.Connect();
            Assert.Equal(2, r.Exec.Snapshots);
            Assert.Equal(HKSessionState.Licensed, r.Session.State);

            List<string> types = new List<string>();
            foreach (HKEnvelope e in r.Hokma.Received) types.Add(e.T);
            Assert.Equal(new List<string> { "accounts", "account_update", "positions", "account_update", "positions", "order", "order", "execution" }, types);
            // the quote is separate and arrives after, when the transport has nothing else
            r.Hokma.Process(r.Session.TakeQuote());
            Assert.Equal("quote", r.Hokma.Last("quote").T);

            // Hokma can also ask for it at any time
            r.Deliver("snapshot", new HKJsonObject());
            Assert.Equal(3, r.Exec.Snapshots);
        }

        [Fact]
        public void HandshakeTimesOutAfterTenSeconds()
        {
            Rig r = new Rig(true, Valid);
            r.Session.OnConnected();
            r.Clock.NowMs += 10000;
            r.Session.Tick();
            Assert.Equal(new List<string> { "handshake_timeout" }, r.Host.ClosedReasons);
        }

        [Fact]
        public void UnpairedWaitingForTheCodeDoesNotTimeOut()
        {
            Rig r = new Rig(false);
            r.Session.OnConnected();
            r.Clock.NowMs += 120000;
            r.Session.Tick();
            Assert.Empty(r.Host.ClosedReasons);
        }

        [Fact]
        public void SnapshotAndSubscribeReachTheExecutor()
        {
            Rig r = new Rig(true, Valid);
            r.Connect();
            r.Deliver("snapshot", new HKJsonObject());
            Assert.Equal(2, r.Exec.Snapshots);
            r.Deliver("subscribe", new HKJsonObject().Set("instruments", new List<object> { "ES 03-27", "NQ 03-27" }));
            Assert.Equal("subscribe:ES 03-27,NQ 03-27", r.Exec.Calls[0]);
        }

        [Fact]
        public void ClosedSocketDropsTheSessionAndANewOneGetsANewKey()
        {
            Rig r = new Rig(true, Valid, delegate (HKSessionOptions o) { o.NonceFactory = null; });
            r.Connect();
            string firstKey = HKSessionCrypto.ToHex(r.Hokma.SessionKey);
            r.Session.OnClosed();
            Assert.Equal(HKSessionState.Disconnected, r.Session.State);
            Assert.False(r.Session.Push("quote", new HKJsonObject()));
            r.Hokma.Seq = 0;
            r.Connect();
            Assert.Equal(HKSessionState.Licensed, r.Session.State);
            Assert.NotEqual(firstKey, HKSessionCrypto.ToHex(r.Hokma.SessionKey));
        }

        [Fact]
        public void PlaceholderPortalKeyIsMisconfiguredAndNeverSaysHello()
        {
            HKHokmaSession shipped = new HKHokmaSession(new FakeHost(), new FakeExecutor(), new FakeClock(Vectors.NowMs), new HKSessionOptions { MachineId = Vectors.MachineId });
            Assert.Equal(HKPortalKey.IsPlaceholder, shipped.State == HKSessionState.Misconfigured);
            FakeHost host = new FakeHost();
            System.Collections.Generic.Dictionary<string, System.Collections.Generic.KeyValuePair<string, string>> keys =
                new System.Collections.Generic.Dictionary<string, System.Collections.Generic.KeyValuePair<string, string>>();
            keys["k1"] = new System.Collections.Generic.KeyValuePair<string, string>(HKPortalKey.Placeholder, HKPortalKey.Placeholder);
            HKHokmaSession forced = new HKHokmaSession(host, new FakeExecutor(), new FakeClock(Vectors.NowMs), new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = keys });
            Assert.Equal(HKSessionState.Misconfigured, forced.State);
            Assert.True(forced.Misconfigured);
            forced.OnConnected();
            Assert.Empty(host.Sent);
            Assert.Equal(new List<string> { "misconfigured" }, host.ClosedReasons);
            Assert.False(forced.GetPairingInfo().Needed);
            Assert.Equal(HKPairAttempt.NotNeeded, forced.Pair("K7M2QX9R"));
        }

        [Fact]
        public void MissingMachineIdIsMisconfigured()
        {
            HKHokmaSession s = new HKHokmaSession(new FakeHost(), new FakeExecutor(), new FakeClock(0),
                new HKSessionOptions { MachineId = null, PortalKeys = Vectors.Keys() });
            Assert.Equal(HKSessionState.Misconfigured, s.State);
        }
    }

    public class DiscoveryTests
    {
        [Fact]
        public void BackoffIs1_2_5_10ThenEvery10Seconds()
        {
            Assert.Equal(new[] { 1000, 2000, 5000, 10000, 10000, 10000 }, new[] { HKBackoff.DelayMs(0), HKBackoff.DelayMs(1), HKBackoff.DelayMs(2), HKBackoff.DelayMs(3), HKBackoff.DelayMs(4), HKBackoff.DelayMs(40) });
        }

        private static string TempDir()
        {
            string d = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "hokma-test-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(d);
            return d;
        }

        private sealed class FakeVerifier : HKIPeerVerifier
        {
            public readonly HashSet<int> Hokma = new HashSet<int>();
            public readonly List<string> Asked = new List<string>();
            public bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason) { reason = null; return true; }
            public bool IsHokma(int port, int? expectedPid, out string reason)
            {
                Asked.Add(port + ":" + (expectedPid.HasValue ? expectedPid.Value.ToString() : "-"));
                reason = Hokma.Contains(port) ? null : "not_the_hokma_engine";
                return Hokma.Contains(port);
            }
        }

        [Fact]
        public void LockPortComesFirstThenTheVerifiedRangeWithoutDuplicates()
        {
            string d = TempDir();
            File.WriteAllText(System.IO.Path.Combine(d, "engine.lock"), "{\"pid\": 4242, \"port\": 8770, \"started_at\": \"2026-12-06T10:00:00Z\"}");
            FakeVerifier v = new FakeVerifier();
            v.Hokma.Add(8770);
            v.Hokma.Add(8766);
            IList<int> ports = HKHokmaLocator.VerifiedPorts(d, v);
            Assert.Equal(new List<int> { 8770, 8766 }, new List<int>(ports));
            Assert.Contains("8770:4242", v.Asked);
        }

        [Fact]
        public void LockPortOutsideTheRangeIsUsedWhenVerified()
        {
            string d = TempDir();
            File.WriteAllText(System.IO.Path.Combine(d, "engine.lock"), "{\"pid\":1,\"port\":9100,\"started_at\":\"x\"}");
            FakeVerifier v = new FakeVerifier();
            v.Hokma.Add(9100);
            Assert.Equal(new List<int> { 9100 }, new List<int>(HKHokmaLocator.VerifiedPorts(d, v)));
        }

        [Fact]
        public void NothingIsReturnedWhenNoPortPassesTheCheck()
        {
            string d = TempDir();
            File.WriteAllText(System.IO.Path.Combine(d, "engine.lock"), "{\"pid\":1,\"port\":8765,\"started_at\":\"x\"}");
            Assert.Empty(HKHokmaLocator.VerifiedPorts(d, new FakeVerifier()));
        }

        [Fact]
        public void WithoutALockTheRangeIsProbedAndOnlyVerifiedPortsCome()
        {
            string d = TempDir();
            FakeVerifier v = new FakeVerifier();
            v.Hokma.Add(8768);
            Assert.Equal(new List<int> { 8768 }, new List<int>(HKHokmaLocator.VerifiedPorts(d, v)));
            Assert.Equal(11, v.Asked.Count);
            File.WriteAllText(System.IO.Path.Combine(d, "engine.lock"), "not json");
            Assert.Equal(new List<int> { 8768 }, new List<int>(HKHokmaLocator.VerifiedPorts(d, v)));
            File.WriteAllText(System.IO.Path.Combine(d, "engine.lock"), "{\"pid\":1,\"port\":99999,\"started_at\":\"x\"}");
            Assert.Equal(new List<int> { 8768 }, new List<int>(HKHokmaLocator.VerifiedPorts(d, v)));
        }

        // ---- the decision about who owns the port

        private const string Data = "C:\\Users\\ana\\AppData\\Local\\Hokma";
        private const string Sid = "S-1-5-21-111-222-333-1001";
        private static HKPeerFacts Engine() { return new HKPeerFacts { OwnerPid = 4242, UserSid = Sid, ExePath = Data + "\\runtime\\a\\venv\\Scripts\\pythonw.exe" }; }

        [Fact]
        public void TheRealEngineIsAccepted()
        {
            string reason;
            Assert.True(HKPeerRules.Accept(Engine(), 4242, Sid, Data, out reason), reason);
            Assert.True(HKPeerRules.Accept(Engine(), null, Sid, Data, out reason), reason);
        }

        [Theory]
        [InlineData("pid", "pid_differs_from_lock")]
        [InlineData("user", "other_windows_user")]
        [InlineData("nouser", "other_windows_user")]
        [InlineData("exe_elsewhere", "not_the_hokma_engine")]
        [InlineData("exe_other_name", "not_the_hokma_engine")]
        [InlineData("exe_dotdot", "not_the_hokma_engine")]
        [InlineData("noexe", "not_the_hokma_engine")]
        [InlineData("nobody", "not_listening")]
        public void ImpostorsAreRefused(string what, string expectedReason)
        {
            HKPeerFacts f = Engine();
            int? pid = 4242;
            if (what == "pid") pid = 1;
            if (what == "user") f.UserSid = "S-1-5-21-999-999-999-1002";
            if (what == "nouser") f.UserSid = null;
            if (what == "exe_elsewhere") f.ExePath = "C:\\Python312\\pythonw.exe";
            if (what == "exe_other_name") f.ExePath = Data + "\\runtime\\a\\venv\\Scripts\\evil.exe";
            if (what == "exe_dotdot") f.ExePath = Data + "\\runtime\\..\\..\\evil\\pythonw.exe";
            if (what == "noexe") f.ExePath = null;
            if (what == "nobody") f = null;
            string reason;
            Assert.False(HKPeerRules.Accept(f, pid, Sid, Data, out reason));
            Assert.Equal(expectedReason, reason);
        }

        [Fact]
        public void ExecutablePathCheckIsCaseInsensitiveAndKnowsTheLaunchers()
        {
            Assert.True(HKHokmaExecutables.IsAllowed("c:\\users\\ana\\appdata\\local\\hokma\\RUNTIME\\B\\venv\\Scripts\\HOKMA.EXE", Data));
            Assert.True(HKHokmaExecutables.IsAllowed(Data + "\\runtime\\b\\venv\\Scripts\\python.exe", Data));
            Assert.False(HKHokmaExecutables.IsAllowed(Data + "\\runtimeX\\a\\pythonw.exe", Data));
            Assert.False(HKHokmaExecutables.IsAllowed(null, Data));
        }
    }

    public class JsonTests
    {
        [Fact]
        public void RoundTripsNestedValues()
        {
            string text = "{\"a\":1,\"b\":[true,false,null,\"x\\n\\\"y\\\"\"],\"c\":{\"d\":-2.5e3},\"e\":\"\\u00e9\"}";
            HKJsonObject o = HKJson.ParseObject(text);
            Assert.Equal(1L, o.GetLong("a"));
            Assert.Equal(-2500.0, o.GetObject("c").GetDouble("d"));
            Assert.Equal("é", o.GetString("e"));
            List<object> arr = o.GetArray("b");
            Assert.Equal(4, arr.Count);
            Assert.Equal("x\n\"y\"", arr[3]);
            HKJsonObject again = HKJson.ParseObject(HKJson.Serialize(o));
            Assert.Equal(HKJson.Serialize(o), HKJson.Serialize(again));
        }

        [Theory]
        [InlineData("")]
        [InlineData("{")]
        [InlineData("{\"a\":}")]
        [InlineData("{\"a\":1,}")]
        [InlineData("[1,2")]
        [InlineData("{\"a\":1} x")]
        [InlineData("'single'")]
        public void RejectsBrokenText(string text)
        {
            HKJsonObject o;
            Assert.False(HKJson.TryParseObject(text, out o));
        }

        [Fact]
        public void AbsentNumbersAreOmittedNeverZero()
        {
            HKWireAccountUpdate u = new HKWireAccountUpdate { Account = "Sim101", NetLiq = 100000.5, RealizedPl = null, UnrealizedPl = double.NaN, Ts = 5 };
            string text = HKJson.Serialize(u.ToJson());
            Assert.Contains("\"net_liq\":100000.5", text);
            Assert.DoesNotContain("realized_pl", text);
            Assert.DoesNotContain("unrealized_pl", text);
            Assert.DoesNotContain("cash", text);
        }

        [Fact]
        public void KeepsInsertionOrderAndEscapesControlCharacters()
        {
            string text = HKJson.Serialize(new HKJsonObject().Set("z", 1).Set("a", "t\tq\u0001"));
            Assert.Equal("{\"z\":1,\"a\":\"t\\tq\\u0001\"}", text);
        }
    }
}
