using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection
{
    /// <summary>State of the link to Hokma and of the license.</summary>
    public enum HKSessionState
    {
        /// <summary>The embedded portal key (or the machine id) is not set: the AddOn will not connect.</summary>
        Misconfigured,
        /// <summary>No pair with a Hokma yet. The window shows a 6 digit code to type in Hokma.</summary>
        Unpaired,
        /// <summary>Paired, no session. NinjaTrader keeps operating normally.</summary>
        Disconnected,
        /// <summary>Connected, handshake in progress. No account data leaves yet.</summary>
        Handshaking,
        /// <summary>Valid activation: everything is accepted.</summary>
        Licensed,
        /// <summary>No valid activation (expired or none): data, cancel and flatten only.</summary>
        Expired,
        /// <summary>This AddOn version (or the activation) was shut off: update the AddOn. Same limits as Expired.</summary>
        Blocked
    }

    public interface HKIClock
    {
        long NowMs { get; }
    }

    public sealed class HKSystemClock : HKIClock
    {
        public long NowMs
        {
            get { return (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds; }
        }
    }

    /// <summary>What the session needs from the transport. Implementations must not block.</summary>
    public interface HKISessionHost
    {
        /// <summary>A message that must never be lost. If the transport cannot hold it, it closes the connection ("overflow").</summary>
        void SendText(string text);
        /// <summary>A heartbeat: never blocks, and may be skipped when the transport is saturated.</summary>
        void SendHeartbeat(string text);
        /// <summary>A merged quote is waiting in HKHokmaSession.TakeQuote; the transport asks for it when it has nothing else to write.</summary>
        void QuotesPending();
        void CloseConnection(string reason);
        void StateChanged(HKSessionState state, string detail);
    }

    /// <summary>What the session needs from NinjaTrader. Implemented by the code that touches the platform.</summary>
    public interface HKICommandExecutor
    {
        HKCommandOutcome Place(HKPlaceCommand command);
        HKCommandOutcome Modify(HKModifyCommand command);
        HKCommandOutcome Cancel(HKCancelCommand command);
        HKCommandOutcome Flatten(HKFlattenCommand command);
        void Subscribe(IList<string> instruments);
        void Unsubscribe(IList<string> instruments);
        /// <summary>Pushes the full state (accounts, balances, positions, orders, quotes) through Session.Push.</summary>
        void SendSnapshot();
    }

    public sealed class HKSessionOptions
    {
        public string AddonVersion = NinjaTrader.NinjaScript.AddOns.HKHokma.HKAddonVersion.Current;
        public string MachineId;
        /// <summary>Portal public keys by kid. Defaults to the ones embedded in HKPortalKey.cs.</summary>
        public IDictionary<string, KeyValuePair<string, string>> PortalKeys = HKPortalKey.Embedded();
        /// <summary>Where the pair and the activation are kept. Null = memory only (tests).</summary>
        public HKISecretStore SecretStore;
        /// <summary>Test hooks: fixed nonce and ephemeral key. Null = random.</summary>
        public Func<string> NonceFactory;
        public Func<ECDiffieHellman> EphemeralKeyFactory;
    }

    public enum HKPairAttempt
    {
        /// <summary>The code was used to prove itself (pair_begin sent). Hokma answers with pair_ok or pair_fail.</summary>
        Started,
        /// <summary>The text is not an 8 character code of the Hokma alphabet.</summary>
        BadFormat,
        /// <summary>No connection to Hokma: open Hokma first.</summary>
        NotConnected,
        /// <summary>Hokma has not sent its offer yet (the owner has not confirmed the fingerprint): the code box stays off.</summary>
        WaitingForOffer,
        /// <summary>The code was already used on this connection (one attempt per code) and Hokma has not answered yet.</summary>
        InProgress,
        /// <summary>The offer is older than the life of a code: ask for a new one in Hokma.</summary>
        CodeExpired,
        /// <summary>A failed attempt is being waited out.</summary>
        Locked,
        /// <summary>Already paired (or the AddOn is not configured).</summary>
        NotNeeded
    }

    /// <summary>What the window says about the last pairing attempt.</summary>
    public enum HKPairNotice
    {
        None,
        /// <summary>Hokma refused the hello: it is waiting for another pairing.</summary>
        Busy,
        /// <summary>The typed code was wrong (or Hokma closed after receiving it). The code is dead.</summary>
        BadCode,
        /// <summary>The code was not typed in time.</summary>
        Expired,
        /// <summary>Hokma answered but could not prove it knows the code.</summary>
        Unverified,
        /// <summary>The pair could not be saved on this PC.</summary>
        StoreFailed
    }

    public sealed class HKPairingInfo
    {
        public bool Needed;
        public bool Connected;
        /// <summary>Short fingerprint of this connection's key (XXXX-XXXX-XXXX), shown while there is no pair. Null when not connected.</summary>
        public string Fingerprint;
        /// <summary>Hokma sent its offer: the code box can be used.</summary>
        public bool OfferReceived;
        /// <summary>The code was sent as proof; waiting for Hokma's answer.</summary>
        public bool WaitingForHokma;
        public HKPairNotice Notice;
        public int LockSeconds;
    }

    /// <summary>
    /// Pairing, handshake, activation and license states, heartbeat and command dispatch (PROTOCOL.md v2).
    /// No NinjaTrader types: everything it needs comes through HKISessionHost and HKICommandExecutor.
    /// </summary>
    public sealed class HKHokmaSession
    {
        public const int HeartbeatIntervalMs = 5000;
        public const int HeartbeatTimeoutMs = 15000;
        public const int HandshakeTimeoutMs = 10000;
        /// <summary>A pairing code lives 5 minutes; an offer older than that is dropped.</summary>
        public const long CodeLifetimeMs = 300000;
        public const int MaxFailedRoundsPerHour = 3;
        public const long HourMs = 3600000;
        /// <summary>Wait after each failed attempt (one attempt per code): 30 s, 2 min, 10 min, 1 h (the last one repeats).</summary>
        public static readonly long[] RoundWaitMs = { 30000, 120000, 600000, 3600000 };
        public const int ProtocolVersion = 2;

        private enum Phase { Idle, PairWait, SentHello, SentAuthOk, Ready }

        private readonly object gate = new object();
        private readonly HKISessionHost host;
        private readonly HKICommandExecutor executor;
        private readonly HKIClock clock;
        private readonly HKSessionOptions options;
        private readonly HKLocalStateStore store;
        private readonly HKLocalState local;
        private readonly bool misconfigured;

        private HKSessionState state;
        private string detail = "";
        private string lastCommand = "";
        private Phase phase = Phase.Idle;
        private byte[] sessionKey;
        private HKReplayGuard guard;
        private long outSeq;
        private string nonceA;
        private string sessionId;
        private HKPassClaims claims;
        private long lastRxMs;
        private long lastHeartbeatMs;
        private readonly Dictionary<string, string> quoteSlots = new Dictionary<string, string>(StringComparer.Ordinal);
        private readonly Queue<string> quoteOrder = new Queue<string>();
        private long quotesMerged;
        private long phaseStartMs;
        private ECDiffieHellman ephemeral;
        private byte[] pubA;
        private byte[] pubH;
        private byte[] offerSecret;
        private long offerAtMs;
        private byte[] pendingK;
        private string expectedConfirmH;
        private long proofAtMs;
        private bool proofSent;
        private HKPairNotice notice;
        private int failedRounds;
        private readonly List<long> roundTimesMs = new List<long>();
        private long lockUntilMs;

        public HKHokmaSession(HKISessionHost host, HKICommandExecutor executor, HKIClock clock, HKSessionOptions options)
        {
            if (host == null) throw new ArgumentNullException("host");
            if (executor == null) throw new ArgumentNullException("executor");
            if (clock == null) throw new ArgumentNullException("clock");
            if (options == null) throw new ArgumentNullException("options");
            this.host = host;
            this.executor = executor;
            this.clock = clock;
            this.options = options;

            bool hasKey = false;
            if (options.PortalKeys != null)
            {
                foreach (KeyValuePair<string, KeyValuePair<string, string>> k in options.PortalKeys)
                    if (!HKPortalKey.IsPlaceholderValue(k.Value.Key) && !HKPortalKey.IsPlaceholderValue(k.Value.Value)) hasKey = true;
            }
            if (!hasKey)
            {
                misconfigured = true;
                detail = "portal_key_placeholder";
            }
            else if (string.IsNullOrEmpty(options.MachineId))
            {
                misconfigured = true;
                detail = "machine_id_unavailable";
            }

            if (misconfigured)
            {
                state = HKSessionState.Misconfigured;
                local = new HKLocalState();
                return;
            }

            store = new HKLocalStateStore(options.SecretStore, options.MachineId);
            local = store.Load();
            if (!string.IsNullOrEmpty(local.Activation))
            {
                HKPassResult r = HKPassVerifier.Verify(local.Activation, options.PortalKeys, options.MachineId, clock.NowMs, options.AddonVersion);
                if (r.Ok) claims = r.Claims;
                else if (r.Code == HKPassVerifier.VersionOutdated) local.BlockedReason = HKPassVerifier.VersionOutdated;
            }
            state = ComputeState(clock.NowMs);
        }

        // ------------------------------------------------------------ read-only view (any thread)

        public HKSessionState State { get { lock (gate) { return state; } } }
        public string Detail { get { lock (gate) { return detail; } } }
        public string LastCommand { get { lock (gate) { return lastCommand; } } }
        public bool Misconfigured { get { return misconfigured; } }
        public bool Paired { get { lock (gate) { return local.HasPair; } } }

        /// <summary>Why this AddOn may not operate: version_outdated, version_blocked or revoked. Null when it is not blocked.</summary>
        public string BlockedReason { get { lock (gate) { return local.BlockedReason; } } }

        /// <summary>When the activation in force ends, ms epoch, or 0 without one.</summary>
        public long ActivationExpiresAtMs { get { lock (gate) { return claims == null ? 0 : claims.Exp * 1000; } } }

        /// <summary>What the pairing panel of the window needs to say.</summary>
        public HKPairingInfo GetPairingInfo()
        {
            lock (gate)
            {
                HKPairingInfo info = new HKPairingInfo();
                info.Needed = !misconfigured && !local.HasPair;
                info.Connected = phase == Phase.PairWait;
                info.Fingerprint = info.Connected && pubA != null ? HKPairing.Fingerprint(pubA) : null;
                info.OfferReceived = info.Connected && pubH != null;
                info.WaitingForHokma = proofSent;
                info.Notice = notice;
                long left = lockUntilMs - clock.NowMs;
                info.LockSeconds = left > 0 ? (int)((left + 999) / 1000) : 0;
                return info;
            }
        }

        /// <summary>
        /// The student typed the code Hokma shows and pressed Pair. Only possible after Hokma's offer. The AddOn proves it knows the
        /// code FIRST (pair_begin with confirm_a); the code itself never leaves this PC and is used for one attempt only.
        /// </summary>
        public HKPairAttempt Pair(string code)
        {
            lock (gate)
            {
                return StartPairing(code);
            }
        }

        /// <summary>Clears the last pairing message. The window clears the box; the student asks for the new code in Hokma.</summary>
        public void NewCode()
        {
            lock (gate)
            {
                notice = HKPairNotice.None;
            }
        }

        /// <summary>Upper case, no spaces or hyphens, 8 characters of the unambiguous alphabet. Null when it does not fit.</summary>
        public static string NormalizeCode(string text)
        {
            if (text == null) return null;
            StringBuilder sb = new StringBuilder();
            foreach (char c in text)
            {
                if (c == ' ' || c == '-' || c == '\t') continue;
                sb.Append(char.ToUpperInvariant(c));
            }
            string code = sb.ToString();
            if (code.Length != HKPairing.CodeLength) return null;
            foreach (char c in code)
                if (HKPairing.CodeAlphabet.IndexOf(c) < 0) return null;
            return code;
        }

        public static string StateName(HKSessionState s)
        {
            switch (s)
            {
                case HKSessionState.Misconfigured: return "misconfigured";
                case HKSessionState.Unpaired: return "unpaired";
                case HKSessionState.Disconnected: return "disconnected";
                case HKSessionState.Handshaking: return "handshaking";
                case HKSessionState.Licensed: return "licensed";
                case HKSessionState.Blocked: return "blocked";
                default: return "expired";
            }
        }

        // ------------------------------------------------------------ events from the transport

        /// <summary>The socket opened: say hello.</summary>
        public void OnConnected()
        {
            List<Action> post = new List<Action>();
            lock (gate)
            {
                if (misconfigured)
                {
                    post.Add(delegate { host.CloseConnection("misconfigured"); });
                }
                else
                {
                    ResetSession();
                    SendHello(post);
                }
            }
            Run(post);
        }

        /// <summary>The socket is gone.</summary>
        public void OnClosed()
        {
            OnClosed(null);
        }

        /// <summary>The socket is gone; reason is the transport's word for why (for example "overflow").</summary>
        public void OnClosed(string reason)
        {
            List<Action> post = new List<Action>();
            lock (gate)
            {
                if (misconfigured) return;
                // The code was sent and the connection ended without a pair: that attempt is spent.
                if (proofSent) RegisterFailedAttempt(HKPairNotice.BadCode);
                ResetSession();
                Recompute(string.IsNullOrEmpty(reason) ? "connection_closed" : reason, post);
            }
            Run(post);
        }

        /// <summary>A text message arrived from Hokma.</summary>
        public void OnMessage(string text)
        {
            List<Action> post = new List<Action>();
            lock (gate)
            {
                HandleMessage(text, post);
            }
            Run(post);
        }

        /// <summary>Call about every 250 ms: heartbeat, timeouts and activation expiry.</summary>
        public void Tick()
        {
            List<Action> post = new List<Action>();
            lock (gate)
            {
                long now = clock.NowMs;
                if (phase == Phase.Ready)
                {
                    if (now - lastRxMs >= HeartbeatTimeoutMs)
                    {
                        CloseSession("heartbeat_timeout", post);
                    }
                    else if (now - lastHeartbeatMs >= HeartbeatIntervalMs)
                    {
                        lastHeartbeatMs = now;
                        if (sessionKey != null) host.SendHeartbeat(SignText(HKMsgType.Heartbeat, "{}"));
                    }
                }
                else if ((phase == Phase.SentHello || phase == Phase.SentAuthOk) && now - phaseStartMs >= HandshakeTimeoutMs)
                {
                    CloseSession("handshake_timeout", post);
                }
                else if (phase == Phase.PairWait && proofSent && now - proofAtMs >= HandshakeTimeoutMs)
                {
                    RegisterFailedAttempt(HKPairNotice.BadCode);
                    CloseSession("pair_timeout", post);
                }
                else if (phase == Phase.PairWait && pubH != null && !proofSent && now - offerAtMs >= CodeLifetimeMs)
                {
                    notice = HKPairNotice.Expired;
                    CloseSession("pair_code_expired", post);
                }
                Recompute(detail, post);
            }
            Run(post);
        }

        /// <summary>Sends a data message to Hokma. False (and nothing sent) until the session is ready.</summary>
        public bool Push(string type, HKJsonObject body)
        {
            return Push(type, HKJson.Serialize(body));
        }

        public bool Push(string type, string bodyJson)
        {
            if (type == HKMsgType.Quote)
            {
                HKJsonObject quote;
                string instrument = HKJson.TryParseObject(bodyJson, out quote) ? quote.GetString("instrument") : null;
                if (!string.IsNullOrEmpty(instrument))
                {
                    lock (gate)
                    {
                        if (phase != Phase.Ready) return false;
                        // one slot per instrument, always the latest: a quote is never queued behind orders and never closes the link
                        if (quoteSlots.ContainsKey(instrument)) quotesMerged++;
                        else quoteOrder.Enqueue(instrument);
                        quoteSlots[instrument] = bodyJson;
                    }
                    host.QuotesPending();
                    return true;
                }
            }
            lock (gate)
            {
                if (phase != Phase.Ready) return false;
                SendSigned(type, bodyJson);
                return true;
            }
        }

        /// <summary>
        /// Called by the transport when it has nothing else to write: signs and returns the oldest waiting quote (the latest value of
        /// its instrument), or null. Signing here keeps the sequence numbers in the order the bytes leave.
        /// </summary>
        public string TakeQuote()
        {
            lock (gate)
            {
                if (phase != Phase.Ready || sessionKey == null) return null;
                while (quoteOrder.Count > 0)
                {
                    string instrument = quoteOrder.Dequeue();
                    string body;
                    if (!quoteSlots.TryGetValue(instrument, out body)) continue;
                    quoteSlots.Remove(instrument);
                    return SignText(HKMsgType.Quote, body);
                }
                return null;
            }
        }

        /// <summary>How many quotes were replaced by a newer one of the same instrument before they could be sent.</summary>
        public long QuotesMerged { get { lock (gate) { return quotesMerged; } } }

        // ------------------------------------------------------------ internals (called with the gate held)

        private void SendHello(List<Action> post)
        {
            nonceA = options.NonceFactory != null ? options.NonceFactory() : HKSessionCrypto.ToHex(HKSessionCrypto.RandomBytes(16));
            HKJsonObject hello = new HKJsonObject()
                .Set("proto", ProtocolVersion)
                .Set("addon_version", options.AddonVersion)
                .Set("mid", options.MachineId)
                .Set("nonce", nonceA);
            if (local.HasPair)
            {
                hello.Set("paired", true).Set("pair_id", local.PairId);
                phase = Phase.SentHello;
            }
            else
            {
                DisposeEphemeral();
                ephemeral = options.EphemeralKeyFactory != null ? options.EphemeralKeyFactory() : HKPairing.NewEphemeral();
                pubA = HKPairing.PublicPoint(ephemeral);
                hello.Set("paired", false).Set("pub", Convert.ToBase64String(pubA));
                phase = Phase.PairWait;
            }
            phaseStartMs = clock.NowMs;
            lastRxMs = phaseStartMs;
            SendPlain(HKMsgType.Hello, hello);
            Recompute("hello_sent", post);
        }

        private void HandleMessage(string text, List<Action> post)
        {
            if (phase == Phase.Idle) return;
            long now = clock.NowMs;
            if (phase == Phase.PairWait)
            {
                HandlePairWait(text, post);
                return;
            }
            if (phase == Phase.SentHello)
            {
                HandleAuth(text, post);
                return;
            }

            HKEnvelope env;
            if (!HKEnvelope.TryParse(text, out env))
            {
                guard.RegisterRefusal();
                if (guard.MustClose) CloseSession("replay_guard", post);
                return;
            }
            HKGuardVerdict verdict = guard.Check(env, now);
            if (verdict != HKGuardVerdict.Accepted)
            {
                if (guard.MustClose) CloseSession("replay_guard", post);
                return;
            }
            lastRxMs = now;

            HKJsonObject body;
            if (!HKJson.TryParseObject(env.Body, out body)) body = new HKJsonObject();

            if (phase == Phase.SentAuthOk)
            {
                if (env.T == HKMsgType.Ready)
                {
                    string sid = body.GetString("session_id");
                    if (sid != null && sid != sessionId)
                    {
                        CloseSession("bad_ready", post);
                        return;
                    }
                    phase = Phase.Ready;
                    lastHeartbeatMs = now;
                    Recompute("ready", post);
                    post.Add(delegate { executor.SendSnapshot(); });
                }
                else if (IsCommand(env.T))
                {
                    SendReject(body.GetString("cmd_id") ?? "", HKRejectCode.NotReady, "session not ready");
                }
                return;
            }

            switch (env.T)
            {
                case HKMsgType.Heartbeat:
                    break;
                case HKMsgType.Snapshot:
                    post.Add(delegate { executor.SendSnapshot(); });
                    break;
                case HKMsgType.Subscribe:
                    {
                        IList<string> list = ReadInstruments(body);
                        post.Add(delegate { executor.Subscribe(list); });
                        break;
                    }
                case HKMsgType.Unsubscribe:
                    {
                        IList<string> list = ReadInstruments(body);
                        post.Add(delegate { executor.Unsubscribe(list); });
                        break;
                    }
                case HKMsgType.Activation:
                    HandleActivation(body, now, post);
                    break;
                case HKMsgType.Revoke:
                    HandleRevoke(body, post);
                    break;
                case HKMsgType.Place:
                    HandlePlace(body, now, post);
                    break;
                case HKMsgType.Modify:
                    HandleModify(body, now, post);
                    break;
                case HKMsgType.Cancel:
                    HandleCancel(body, post);
                    break;
                case HKMsgType.Flatten:
                    HandleFlatten(body, post);
                    break;
                default:
                    break;
            }
        }

        // ---- pairing

        private HKPairAttempt StartPairing(string code)
        {
            long now = clock.NowMs;
            if (misconfigured || local.HasPair) return HKPairAttempt.NotNeeded;
            if (phase != Phase.PairWait) return HKPairAttempt.NotConnected;
            roundTimesMs.RemoveAll(delegate (long t) { return now - t >= HourMs; });
            if (roundTimesMs.Count >= MaxFailedRoundsPerHour) lockUntilMs = Math.Max(lockUntilMs, roundTimesMs[0] + HourMs);
            if (lockUntilMs > now) return HKPairAttempt.Locked;
            if (proofSent) return HKPairAttempt.InProgress;
            if (pubH == null) return HKPairAttempt.WaitingForOffer;
            if (now - offerAtMs >= CodeLifetimeMs) return HKPairAttempt.CodeExpired;
            string normalized = NormalizeCode(code);
            if (normalized == null) return HKPairAttempt.BadFormat;

            byte[] codeKey = HKPairing.CodeKey(normalized, nonceA, pubA, pubH);
            byte[] k = HKPairing.PairSecret(offerSecret, codeKey);
            Array.Clear(codeKey, 0, codeKey.Length);
            pendingK = k;
            expectedConfirmH = HKPairing.ConfirmFromHokma(k, pubA, pubH, nonceA);
            proofSent = true;
            proofAtMs = now;
            notice = HKPairNotice.None;
            SendPlain(HKMsgType.PairBegin, new HKJsonObject().Set("confirm", HKPairing.ConfirmFromAddon(k, pubA, pubH, nonceA)));
            return HKPairAttempt.Started;
        }

        /// <summary>Messages of an unpaired connection: the offer, the busy refusal and, after the AddOn proved itself, the answer.</summary>
        private void HandlePairWait(string text, List<Action> post)
        {
            string t;
            HKJsonObject body;
            if (!HKEnvelope.TryParsePlain(text, out t, out body)) return;
            if (t == HKMsgType.PairOffer) HandleOffer(body);
            else if (t == HKMsgType.PairBusy) HandleBusy(post);
            else if (t == HKMsgType.PairOk && proofSent) HandlePairOk(body, post);
            else if (t == HKMsgType.PairFail && proofSent) HandlePairFail(post);
        }

        private void HandleOffer(HKJsonObject body)
        {
            if (pubH != null || proofSent) return;      // one offer per connection
            byte[] point;
            try
            {
                point = Convert.FromBase64String(body.GetString("pub") ?? "");
            }
            catch (FormatException)
            {
                return;
            }
            byte[] secret;
            try
            {
                secret = HKPairing.SharedSecret(ephemeral, point);
            }
            catch (Exception ex)
            {
                if (ex is ArgumentException || ex is CryptographicException) return;
                throw;
            }
            pubH = point;
            offerSecret = secret;
            offerAtMs = clock.NowMs;
            notice = HKPairNotice.None;
        }

        private void HandleBusy(List<Action> post)
        {
            notice = HKPairNotice.Busy;
            CloseSession("pair_busy", post);
        }

        private void HandlePairFail(List<Action> post)
        {
            RegisterFailedAttempt(HKPairNotice.BadCode);
            CloseSession("pair_failed", post);
        }

        private void HandlePairOk(HKJsonObject body, List<Action> post)
        {
            string pairId = body.GetString("pair_id");
            string confirm = body.GetString("confirm");
            if (string.IsNullOrEmpty(pairId) || !HKSessionCrypto.FixedTimeEquals(expectedConfirmH, confirm))
            {
                RegisterFailedAttempt(HKPairNotice.Unverified);
                CloseSession("pair_unverified", post);
                return;
            }

            local.PairId = pairId;
            local.PairKey = HKPairing.PairKey(pendingK, options.MachineId, pairId);
            try
            {
                store.Save(local);
            }
            catch (Exception ex)
            {
                local.PairId = null;
                local.PairKey = null;
                if (ex is System.IO.IOException || ex is UnauthorizedAccessException || ex is CryptographicException)
                {
                    PairFail("store_failed");
                    notice = HKPairNotice.StoreFailed;
                    CloseSession("store_failed", post);
                    return;
                }
                throw;
            }
            failedRounds = 0;
            roundTimesMs.Clear();
            lockUntilMs = 0;
            notice = HKPairNotice.None;
            ClearPairingState();
            DisposeEphemeral();
            // The same connection goes on with the normal handshake.
            SendHello(post);
        }

        /// <summary>A spent attempt (one per code): the code is dead and the wait before the next one grows. Three in an hour lock for the hour.</summary>
        private void RegisterFailedAttempt(HKPairNotice why)
        {
            long now = clock.NowMs;
            failedRounds++;
            roundTimesMs.RemoveAll(delegate (long t) { return now - t >= HourMs; });
            roundTimesMs.Add(now);
            long wait = RoundWaitMs[Math.Min(failedRounds - 1, RoundWaitMs.Length - 1)];
            if (roundTimesMs.Count >= MaxFailedRoundsPerHour) wait = Math.Max(wait, roundTimesMs[0] + HourMs - now);
            lockUntilMs = now + wait;
            notice = why;
            ClearPairingState();
        }

        private void ClearPairingState()
        {
            pubH = null;
            if (offerSecret != null) Array.Clear(offerSecret, 0, offerSecret.Length);
            offerSecret = null;
            if (pendingK != null) Array.Clear(pendingK, 0, pendingK.Length);
            pendingK = null;
            expectedConfirmH = null;
            proofSent = false;
        }

        private void PairFail(string code)
        {
            SendPlain(HKMsgType.PairFail, new HKJsonObject().Set("code", code));
        }

        // ---- session handshake

        private void HandleAuth(string text, List<Action> post)
        {
            string t;
            HKJsonObject body;
            if (!HKEnvelope.TryParsePlain(text, out t, out body) || t != HKMsgType.Auth)
            {
                FailAuth("malformed", post);
                return;
            }
            string nonceH = body.GetString("nonce");
            string proof = body.GetString("proof");
            if (nonceH == null || proof == null)
            {
                FailAuth("malformed", post);
                return;
            }
            string expected = HKPairing.ProofFromHokma(local.PairKey, options.MachineId, nonceA, nonceH);
            if (!HKSessionCrypto.FixedTimeEquals(expected, proof))
            {
                FailAuth("bad_proof", post);
                return;
            }
            sessionKey = HKPairing.SessionKey(local.PairKey, nonceA, nonceH);
            guard = new HKReplayGuard(sessionKey);
            outSeq = 0;
            sessionId = Guid.NewGuid().ToString();
            phase = Phase.SentAuthOk;
            phaseStartMs = clock.NowMs;
            lastRxMs = phaseStartMs;
            string license = LicenseWord(clock.NowMs);
            SendPlain(HKMsgType.AuthOk, new HKJsonObject()
                .Set("proof", HKPairing.ProofFromAddon(local.PairKey, options.MachineId, nonceA, nonceH))
                .Set("session_id", sessionId)
                .Set("license", license));
        }

        private void FailAuth(string code, List<Action> post)
        {
            SendPlain(HKMsgType.AuthFail, new HKJsonObject().Set("code", code));
            CloseSession("auth_fail:" + code, post);
        }

        // ---- activation and license

        private bool CanTrade(long now)
        {
            return local.BlockedReason == null && claims != null && claims.Exp * 1000 > now;
        }

        private string LicenseWord(long now)
        {
            if (local.BlockedReason != null) return "none";
            if (claims == null) return "none";
            return claims.Exp * 1000 > now ? "licensed" : "expired";
        }

        private void HandleActivation(HKJsonObject body, long now, List<Action> post)
        {
            HKPassResult r = HKPassVerifier.Verify(body.GetString("token"), options.PortalKeys, options.MachineId, now, options.AddonVersion);
            if (r.Ok)
            {
                string token = body.GetString("token");
                HKPassClaims previousClaims = claims;
                string previousActivation = local.Activation;
                string previousBlocked = local.BlockedReason;
                local.Activation = token;
                local.BlockedReason = null;
                try
                {
                    store.Save(local);
                }
                catch (Exception ex)
                {
                    local.Activation = previousActivation;
                    local.BlockedReason = previousBlocked;
                    if (ex is System.IO.IOException || ex is UnauthorizedAccessException || ex is CryptographicException)
                    {
                        SendReject("activation", HKRejectCode.ActivationRefused, "store_failed");
                        return;
                    }
                    throw;
                }
                claims = r.Claims;
                SendSigned(HKMsgType.Ack, HKJson.Serialize(new HKJsonObject().Set("cmd_id", "activation")));
                Recompute("activation_accepted", post);
                return;
            }
            if (r.Code == HKPassVerifier.VersionOutdated)
            {
                local.BlockedReason = HKPassVerifier.VersionOutdated;
                local.Activation = null;
                claims = null;
                TrySave();
                Recompute("version_outdated", post);
            }
            SendReject("activation", HKRejectCode.ActivationRefused, r.Code);
        }

        private void HandleRevoke(HKJsonObject body, List<Action> post)
        {
            string reason = body.GetString("reason");
            if (reason != "version_blocked" && reason != "revoked") reason = "revoked";
            local.Activation = null;
            local.BlockedReason = reason;
            claims = null;
            TrySave();
            SendSigned(HKMsgType.Ack, HKJson.Serialize(new HKJsonObject().Set("cmd_id", "revoke")));
            Recompute(reason, post);
        }

        private void TrySave()
        {
            try
            {
                store.Save(local);
            }
            catch (Exception ex)
            {
                if (!(ex is System.IO.IOException || ex is UnauthorizedAccessException || ex is CryptographicException)) throw;
            }
        }

        private void HandlePlace(HKJsonObject body, long now, List<Action> post)
        {
            string cmdId = body.GetString("cmd_id") ?? "";
            if (!CanTrade(now))
            {
                lastCommand = "place: license_expired";
                SendReject(cmdId, HKRejectCode.LicenseExpired, local.BlockedReason != null ? "blocked" : "no valid activation");
                return;
            }
            string error;
            HKPlaceCommand c = HKPlaceCommand.Parse(body, out error);
            if (c == null)
            {
                lastCommand = "place: bad_order";
                SendReject(cmdId, HKRejectCode.BadOrder, error);
                return;
            }
            string label = "place " + c.Account + " " + c.Side + " " + c.Qty + " " + c.Instrument + " " + c.Type;
            post.Add(delegate { Execute(c.CmdId, label, delegate { return executor.Place(c); }); });
        }

        private void HandleModify(HKJsonObject body, long now, List<Action> post)
        {
            string cmdId = body.GetString("cmd_id") ?? "";
            if (!CanTrade(now))
            {
                lastCommand = "modify: license_expired";
                SendReject(cmdId, HKRejectCode.LicenseExpired, local.BlockedReason != null ? "blocked" : "no valid activation");
                return;
            }
            string error;
            HKModifyCommand c = HKModifyCommand.Parse(body, out error);
            if (c == null)
            {
                lastCommand = "modify: bad_order";
                SendReject(cmdId, HKRejectCode.BadOrder, error);
                return;
            }
            post.Add(delegate { Execute(c.CmdId, "modify " + c.Account, delegate { return executor.Modify(c); }); });
        }

        private void HandleCancel(HKJsonObject body, List<Action> post)
        {
            string cmdId = body.GetString("cmd_id") ?? "";
            string error;
            HKCancelCommand c = HKCancelCommand.Parse(body, out error);
            if (c == null)
            {
                lastCommand = "cancel: bad_order";
                SendReject(cmdId, HKRejectCode.BadOrder, error);
                return;
            }
            post.Add(delegate { Execute(c.CmdId, "cancel " + c.Account, delegate { return executor.Cancel(c); }); });
        }

        private void HandleFlatten(HKJsonObject body, List<Action> post)
        {
            string cmdId = body.GetString("cmd_id") ?? "";
            string error;
            HKFlattenCommand c = HKFlattenCommand.Parse(body, out error);
            if (c == null)
            {
                lastCommand = "flatten: bad_order";
                SendReject(cmdId, HKRejectCode.BadOrder, error);
                return;
            }
            post.Add(delegate { Execute(c.CmdId, "flatten " + c.Account + (c.Instrument == null ? "" : " " + c.Instrument), delegate { return executor.Flatten(c); }); });
        }

        /// <summary>Runs one command outside the gate (it talks to NinjaTrader) and answers with ack or reject.</summary>
        private void Execute(string cmdId, string label, Func<HKCommandOutcome> run)
        {
            HKCommandOutcome outcome;
            try
            {
                outcome = run();
            }
            catch (Exception ex)
            {
                outcome = HKCommandOutcome.Rejected(HKRejectCode.RejectedByBroker, ex.GetType().Name + ": " + ex.Message);
            }
            if (outcome == null) outcome = HKCommandOutcome.Rejected(HKRejectCode.RejectedByBroker, "no result");
            lock (gate)
            {
                if (outcome.Ok)
                {
                    lastCommand = label + ": ack";
                    HKJsonObject b = new HKJsonObject().Set("cmd_id", cmdId).SetIf("order_id", outcome.OrderId);
                    if (phase == Phase.Ready) SendSigned(HKMsgType.Ack, HKJson.Serialize(b));
                }
                else
                {
                    lastCommand = label + ": " + outcome.Code;
                    if (phase == Phase.Ready) SendReject(cmdId, outcome.Code, outcome.Detail ?? "");
                }
            }
        }

        // ---- plumbing

        private void SendReject(string cmdId, string code, string detailText)
        {
            HKJsonObject b = new HKJsonObject().Set("cmd_id", cmdId).Set("code", code).Set("detail", detailText ?? "");
            SendSigned(HKMsgType.Reject, HKJson.Serialize(b));
        }

        private void SendSigned(string type, string bodyJson)
        {
            if (sessionKey == null) return;
            host.SendText(SignText(type, bodyJson));
        }

        private string SignText(string type, string bodyJson)
        {
            outSeq++;
            HKEnvelope env = HKEnvelope.Create(sessionKey, type, Guid.NewGuid().ToString(), outSeq, clock.NowMs, bodyJson);
            return env.ToJson();
        }

        private void SendPlain(string type, HKJsonObject body)
        {
            host.SendText(HKEnvelope.PlainFrame(type, body));
        }

        private static bool IsCommand(string t)
        {
            return t == HKMsgType.Place || t == HKMsgType.Modify || t == HKMsgType.Cancel || t == HKMsgType.Flatten;
        }

        private static IList<string> ReadInstruments(HKJsonObject body)
        {
            List<string> list = new List<string>();
            List<object> arr = body.GetArray("instruments");
            if (arr != null)
            {
                foreach (object o in arr)
                {
                    string s = o as string;
                    if (!string.IsNullOrEmpty(s)) list.Add(s);
                }
            }
            return list;
        }

        private void CloseSession(string reason, List<Action> post)
        {
            ResetSession();
            Recompute(reason, post);
            post.Add(delegate { host.CloseConnection(reason); });
        }

        private void ResetSession()
        {
            phase = Phase.Idle;
            if (sessionKey != null) Array.Clear(sessionKey, 0, sessionKey.Length);
            sessionKey = null;
            guard = null;
            sessionId = null;
            nonceA = null;
            outSeq = 0;
            quoteSlots.Clear();
            quoteOrder.Clear();
            ClearPairingState();
            DisposeEphemeral();
        }

        private void DisposeEphemeral()
        {
            if (ephemeral != null) ephemeral.Dispose();
            ephemeral = null;
            pubA = null;
        }

        private HKSessionState ComputeState(long now)
        {
            if (misconfigured) return HKSessionState.Misconfigured;
            if (!local.HasPair) return HKSessionState.Unpaired;
            if (phase == Phase.Ready)
            {
                if (local.BlockedReason != null) return HKSessionState.Blocked;
                return CanTrade(now) ? HKSessionState.Licensed : HKSessionState.Expired;
            }
            if (local.BlockedReason != null) return HKSessionState.Blocked;
            if (phase == Phase.SentHello || phase == Phase.SentAuthOk) return HKSessionState.Handshaking;
            return HKSessionState.Disconnected;
        }

        private void Recompute(string why, List<Action> post)
        {
            HKSessionState next = ComputeState(clock.NowMs);
            if (state == next) return;
            state = next;
            detail = why ?? "";
            HKSessionState s = next;
            string d = detail;
            post.Add(delegate { host.StateChanged(s, d); });
        }

        private static void Run(List<Action> post)
        {
            foreach (Action a in post)
            {
                try { a(); } catch (Exception) { }
            }
        }
    }

    /// <summary>Wait between connection attempts: 1, 2, 5, 10 s and then every 10 s.</summary>
    public static class HKBackoff
    {
        private static readonly int[] StepsMs = { 1000, 2000, 5000, 10000 };

        public static int DelayMs(int attempt)
        {
            if (attempt < 0) attempt = 0;
            return attempt < StepsMs.Length ? StepsMs[attempt] : StepsMs[StepsMs.Length - 1];
        }
    }

    /// <summary>
    /// Keeps a Session connected to Hokma: finds it, opens the socket, feeds the session and reconnects with backoff.
    /// Runs on its own thread; nothing here blocks NinjaTrader.
    /// </summary>
    public sealed class HKHokmaLink : HKISessionHost, IDisposable
    {
        private readonly HKHokmaSession session;
        private readonly Func<IList<int>> ports;
        private readonly HKIPeerVerifier verifier;
        private readonly Func<int, int?> expectedPid;
        private readonly Action<string> log;
        private readonly ManualResetEvent stopEvent = new ManualResetEvent(false);
        private Thread thread;
        private HKHokmaSocket socket;
        private ManualResetEvent socketClosed;
        private volatile bool reachedReady;

        /// <summary>Raised when the state or its detail changes. Raised on a worker thread.</summary>
        public event Action<HKSessionState, string> StateChanged;

        public HKHokmaLink(HKSessionOptions options, HKICommandExecutor executor, HKIClock clock, Func<IList<int>> ports, HKIPeerVerifier verifier, Func<int, int?> expectedPid, Action<string> log)
        {
            if (verifier == null) throw new ArgumentNullException("verifier");
            this.ports = ports;
            this.verifier = verifier;
            this.expectedPid = expectedPid ?? delegate (int p) { return null; };
            this.log = log ?? delegate (string s) { };
            session = new HKHokmaSession(this, executor, clock ?? new HKSystemClock(), options);
        }

        public HKHokmaSession Session { get { return session; } }

        public void Start()
        {
            if (thread != null) return;
            thread = new Thread(new ThreadStart(Run));
            thread.IsBackground = true;
            thread.Name = "HokmaLink";
            thread.Start();
        }

        public void Dispose()
        {
            stopEvent.Set();
            HKHokmaSocket s = socket;
            if (s != null) s.Dispose();
            Thread t = thread;
            if (t != null && t != Thread.CurrentThread) t.Join(3000);
        }

        // HKISessionHost
        void HKISessionHost.SendText(string text)
        {
            HKHokmaSocket s = socket;
            if (s != null) s.Send(text);
        }

        void HKISessionHost.SendHeartbeat(string text)
        {
            HKHokmaSocket s = socket;
            if (s != null) s.SendHeartbeat(text);
        }

        void HKISessionHost.QuotesPending()
        {
            HKHokmaSocket s = socket;
            if (s != null) s.QuotesPending();
        }

        void HKISessionHost.CloseConnection(string reason)
        {
            HKHokmaSocket s = socket;
            if (s != null) s.Close(reason);
        }

        void HKISessionHost.StateChanged(HKSessionState state, string detail)
        {
            if (state == HKSessionState.Licensed || state == HKSessionState.Expired || state == HKSessionState.Blocked) reachedReady = true;
            log("Hokma: " + HKHokmaSession.StateName(state) + (string.IsNullOrEmpty(detail) ? "" : " (" + detail + ")"));
            Action<HKSessionState, string> handler = StateChanged;
            if (handler != null) handler(state, detail);
        }

        private void Run()
        {
            int attempt = 0;
            while (!stopEvent.WaitOne(0))
            {
                if (session.Misconfigured)
                {
                    if (stopEvent.WaitOne(2000)) return;
                    continue;
                }
                bool connected = false;
                reachedReady = false;
                IList<int> candidates;
                try { candidates = ports(); }
                catch (Exception) { candidates = new List<int>(); }
                foreach (int port in candidates)
                {
                    if (stopEvent.WaitOne(0)) return;
                    HKHokmaSocket s = new HKHokmaSocket();
                    int? pid = null;
                    try { pid = expectedPid(port); } catch (Exception) { }
                    if (!s.Connect(port, 1500, verifier, pid))
                    {
                        if (s.Rejection != null) log("Hokma: connection to port " + port + " refused, nothing was sent (" + s.Rejection + ")");
                        s.Dispose();
                        continue;
                    }
                    connected = true;
                    Pump(s);
                    break;
                }
                if (connected && reachedReady) attempt = 0;
                int delay = HKBackoff.DelayMs(attempt);
                if (!connected || !reachedReady) attempt++;
                if (stopEvent.WaitOne(delay)) return;
            }
        }

        private void Pump(HKHokmaSocket s)
        {
            ManualResetEvent closed = new ManualResetEvent(false);
            socketClosed = closed;
            socket = s;
            s.Received += delegate (string text) { session.OnMessage(text); };
            string closeReason = null;
            s.Closed += delegate (string reason) { if (closeReason == null) closeReason = reason; closed.Set(); };
            s.QuoteSource = session.TakeQuote;
            session.OnConnected();
            while (!stopEvent.WaitOne(0) && !closed.WaitOne(250) && s.IsOpen) session.Tick();
            if (closeReason == HKHokmaSocket.OverflowReason)
                log("Hokma: connection closed, the send queue was full (" + HKHokmaSocket.OverflowReason + "); reconnecting and Hokma will ask for a snapshot");
            session.OnClosed(closeReason == HKHokmaSocket.OverflowReason ? closeReason : null);
            socket = null;
            s.Dispose();
            closed.Dispose();
        }
    }
}
