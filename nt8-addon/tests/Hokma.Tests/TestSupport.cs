using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;

namespace Hokma.Tests
{
    /// <summary>The shared test vectors (nt8-addon/vectors/nt8_vectors_v2.json). Test keys only.</summary>
    public static class Vectors
    {
        public const string FileName = "nt8_vectors_v2.json";
        private static HKJsonObject data;

        public static string Dir
        {
            get
            {
                string d = AppContext.BaseDirectory.TrimEnd(System.IO.Path.DirectorySeparatorChar);
                for (int i = 0; i < 12 && d != null; i++)
                {
                    if (File.Exists(System.IO.Path.Combine(d, "vectors", FileName))) return System.IO.Path.Combine(d, "vectors");
                    DirectoryInfo parent = Directory.GetParent(d);
                    d = parent == null ? null : parent.FullName;
                }
                throw new FileNotFoundException("vectors/" + FileName + " not found above " + AppContext.BaseDirectory);
            }
        }

        public static HKJsonObject All
        {
            get
            {
                if (data == null) data = HKJson.ParseObject(File.ReadAllText(System.IO.Path.Combine(Dir, FileName)));
                return data;
            }
        }

        public static HKJsonObject Pairing { get { return All.GetObject("pairing"); } }
        public static string MachineId { get { return All.GetObject("machine_id").GetString("expected"); } }
        public static long NowMs { get { return All.GetLong("now_ms").Value; } }
        public static string PortalN { get { return All.GetObject("portal_public").GetString("n"); } }
        public static string PortalE { get { return All.GetObject("portal_public").GetString("e"); } }
        public static string Activation(string name) { return All.GetObject("activation").GetString(name); }
        public static long ClaimsExp { get { return All.GetObject("activation").GetObject("claims").GetLong("exp").Value; } }

        public static IDictionary<string, KeyValuePair<string, string>> Keys()
        {
            Dictionary<string, KeyValuePair<string, string>> k = new Dictionary<string, KeyValuePair<string, string>>();
            k["k1"] = new KeyValuePair<string, string>(PortalN, PortalE);
            return k;
        }

        /// <summary>P-256 key from the private scalar and public point of the vectors.</summary>
        public static ECDiffieHellman EcKey(string dHex, string pubB64)
        {
            byte[] pub = Convert.FromBase64String(pubB64);
            ECParameters p = new ECParameters();
            p.Curve = ECCurve.NamedCurves.nistP256;
            p.D = HKSessionCrypto.FromHex(dHex);
            p.Q.X = new byte[32];
            p.Q.Y = new byte[32];
            Buffer.BlockCopy(pub, 1, p.Q.X, 0, 32);
            Buffer.BlockCopy(pub, 33, p.Q.Y, 0, 32);
            return ECDiffieHellman.Create(p);
        }

        /// <summary>The pair_offer frame an honest Hokma sends after its owner confirms the fingerprint.</summary>
        public static string OfferFrame()
        {
            return HKEnvelope.PlainFrame(HKMsgType.PairOffer, new HKJsonObject().Set("pub", HKPairing.GetString("hokma_pub_b64")));
        }

        public static byte[] Hex(string s) { return HKSessionCrypto.FromHex(s); }

        /// <summary>Signs an activation the way the portal does, with the portal TEST key of the vectors.</summary>
        public static string MintActivation(HKJsonObject claims, string kid)
        {
            string header = HKBase64Url.Encode(Encoding.UTF8.GetBytes("{\"alg\":\"RS256\",\"typ\":\"JWT\",\"kid\":\"" + kid + "\"}"));
            string payload = HKBase64Url.Encode(Encoding.UTF8.GetBytes(HKJson.Serialize(claims)));
            using (RSA rsa = RSA.Create())
            {
                rsa.ImportFromPem(All.GetString("portal_private_pem"));
                byte[] sig = rsa.SignData(Encoding.ASCII.GetBytes(header + "." + payload), HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
                return header + "." + payload + "." + HKBase64Url.Encode(sig);
            }
        }

        public static HKJsonObject BaseClaims()
        {
            HKJsonObject src = All.GetObject("activation").GetObject("claims");
            HKJsonObject copy = new HKJsonObject();
            foreach (string k in src.Keys) copy.Set(k, src.Get(k));
            return copy;
        }
    }

    public sealed class FakeClock : HKIClock
    {
        public long NowMs { get; set; }
        public FakeClock(long start) { NowMs = start; }
    }

    public sealed class FakeHost : HKISessionHost
    {
        public readonly List<string> Sent = new List<string>();
        public readonly List<string> ClosedReasons = new List<string>();
        public readonly List<HKSessionState> States = new List<HKSessionState>();

        public int Heartbeats;
        public int QuotePings;

        public void SendText(string text) { Sent.Add(text); }
        public void SendHeartbeat(string text) { Heartbeats++; Sent.Add(text); }
        public void QuotesPending() { QuotePings++; }
        public void CloseConnection(string reason) { ClosedReasons.Add(reason); }
        public void StateChanged(HKSessionState state, string detail) { States.Add(state); }
    }

    public sealed class FakeExecutor : HKICommandExecutor
    {
        public readonly List<string> Calls = new List<string>();
        public int Snapshots;
        public HKCommandOutcome NextPlace = HKCommandOutcome.Accepted("ord-1");

        public HKCommandOutcome Place(HKPlaceCommand c) { Calls.Add("place:" + c.Account + ":" + c.Instrument + ":" + c.Side + ":" + c.Qty); return NextPlace; }
        public HKCommandOutcome Modify(HKModifyCommand c) { Calls.Add("modify:" + c.OrderId); return HKCommandOutcome.Accepted(c.OrderId); }
        public HKCommandOutcome Cancel(HKCancelCommand c) { Calls.Add("cancel:" + c.OrderId); return HKCommandOutcome.Accepted(c.OrderId); }
        public HKCommandOutcome Flatten(HKFlattenCommand c) { Calls.Add("flatten:" + c.Account); return HKCommandOutcome.Accepted(null); }
        public void Subscribe(IList<string> i) { Calls.Add("subscribe:" + string.Join(",", i)); }
        public void Unsubscribe(IList<string> i) { Calls.Add("unsubscribe:" + string.Join(",", i)); }
        /// <summary>What the real executor does on a snapshot: pushes the whole state through the session.</summary>
        public Action OnSnapshot;
        public void SendSnapshot() { Snapshots++; if (OnSnapshot != null) OnSnapshot(); }
    }

    /// <summary>Plays the Hokma side of the pairing and of the paired handshake against the text the AddOn sends.</summary>
    public sealed class FakeHokma
    {
        public byte[] PairKey;
        /// <summary>The code Hokma shows. Null = this Hokma does not know any code (an impostor).</summary>
        public string PairingCode;
        /// <summary>Answer to an unpaired hello with pair_busy (another pairing is waiting).</summary>
        public bool Busy;
        /// <summary>Hokma answers pair_ok with a confirmation it cannot back (used when PairingCode is null).</summary>
        public bool ForgeConfirm;
        /// <summary>Everything verifiable Hokma ever emitted, in order: pair_offer and pair_ok frames.</summary>
        public readonly List<string> EmittedTypes = new List<string>();
        public string ConfirmReceived;
        public byte[] AddonPub;
        public string NonceH = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
        public bool CorruptProof;
        public byte[] SessionKey;
        public string NonceA;
        public string Mid;
        public string AuthOkProof;
        public string AuthOkLicense;
        public long Seq;
        public readonly List<HKEnvelope> Received = new List<HKEnvelope>();
        public readonly List<string> PlainReceived = new List<string>();
        public readonly List<HKJsonObject> PlainBodies = new List<HKJsonObject>();
        private long inSeq;
        private readonly HKIClock clock;

        public FakeHokma(HKIClock clock, byte[] pairKey) { this.clock = clock; PairKey = pairKey; }

        public string Process(string text)
        {
            string t;
            HKJsonObject body;
            if (HKEnvelope.TryParsePlain(text, out t, out body))
            {
                PlainReceived.Add(t);
                PlainBodies.Add(body);
                if (t == HKMsgType.PairBegin) return AnswerPairBegin(body);
                if (t == HKMsgType.Hello && body.GetBool("paired") == false)
                {
                    NonceA = body.GetString("nonce");
                    Mid = body.GetString("mid");
                    AddonPub = Convert.FromBase64String(body.GetString("pub"));
                    if (Busy) { EmittedTypes.Add(HKMsgType.PairBusy); return HKEnvelope.PlainFrame(HKMsgType.PairBusy, new HKJsonObject()); }
                    return null;
                }
                if (t == HKMsgType.Hello && body.GetBool("paired") == true)
                {
                    NonceA = body.GetString("nonce");
                    Mid = body.GetString("mid");
                    string proof = HKPairing.ProofFromHokma(PairKey, Mid, NonceA, NonceH);
                    if (CorruptProof) proof = "0" + proof.Substring(1);
                    return HKEnvelope.PlainFrame(HKMsgType.Auth, new HKJsonObject().Set("nonce", NonceH).Set("proof", proof));
                }
                if (t == HKMsgType.AuthOk)
                {
                    AuthOkProof = body.GetString("proof");
                    AuthOkLicense = body.GetString("license");
                    if (AuthOkProof != HKPairing.ProofFromAddon(PairKey, Mid, NonceA, NonceH)) throw new InvalidOperationException("auth_ok proof is wrong");
                    SessionKey = HKPairing.SessionKey(PairKey, NonceA, NonceH);
                    return Sign(HKMsgType.Ready, new HKJsonObject().Set("session_id", body.GetString("session_id")));
                }
                return null;
            }
            HKEnvelope env;
            if (HKEnvelope.TryParse(text, out env))
            {
                if (!env.VerifyMac(SessionKey)) throw new InvalidOperationException("addon mac is wrong");
                if (env.Seq <= inSeq) throw new InvalidOperationException("addon seq did not grow");
                inSeq = env.Seq;
                Received.Add(env);
            }
            return null;
        }

        private string AnswerPairBegin(HKJsonObject body)
        {
            ConfirmReceived = body.GetString("confirm");
            HKJsonObject v = Vectors.Pairing;
            byte[] pubH = Convert.FromBase64String(v.GetString("hokma_pub_b64"));
            if (PairingCode == null || ForgeConfirm)
            {
                EmittedTypes.Add(HKMsgType.PairOk);
                return HKEnvelope.PlainFrame(HKMsgType.PairOk, new HKJsonObject().Set("pair_id", v.GetString("pair_id")).Set("confirm", new string('a', 64)));
            }
            using (System.Security.Cryptography.ECDiffieHellman hokma = Vectors.EcKey(v.GetString("hokma_private_d_hex"), v.GetString("hokma_pub_b64")))
            {
                byte[] s = HKPairing.SharedSecret(hokma, AddonPub);
                byte[] k = HKPairing.PairSecret(s, HKPairing.CodeKey(PairingCode, NonceA, AddonPub, pubH));
                if (!HKSessionCrypto.FixedTimeEquals(HKPairing.ConfirmFromAddon(k, AddonPub, pubH, NonceA), ConfirmReceived))
                    return HKEnvelope.PlainFrame(HKMsgType.PairFail, new HKJsonObject().Set("code", "bad_code"));
                PairKey = HKPairing.PairKey(k, Mid, v.GetString("pair_id"));
                EmittedTypes.Add(HKMsgType.PairOk);
                return HKEnvelope.PlainFrame(HKMsgType.PairOk, new HKJsonObject().Set("pair_id", v.GetString("pair_id")).Set("confirm", HKPairing.ConfirmFromHokma(k, AddonPub, pubH, NonceA)));
            }
        }

        public string Sign(string type, HKJsonObject body)
        {
            Seq++;
            return HKEnvelope.Create(SessionKey, type, Guid.NewGuid().ToString(), Seq, clock.NowMs, HKJson.Serialize(body)).ToJson();
        }

        public HKEnvelope Last(string type)
        {
            for (int i = Received.Count - 1; i >= 0; i--) if (Received[i].T == type) return Received[i];
            return null;
        }
    }
}
