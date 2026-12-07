using System;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>
    /// Anti-replay for incoming messages of one session: mac, strictly increasing seq, |now - ts| &lt;= 30 s.
    /// Three refusals in a row ask to close the session.
    /// </summary>
    public sealed class HKReplayGuard
    {
        public const long MaxSkewMs = 30000;
        public const int MaxConsecutiveRejections = 3;

        private readonly byte[] key;
        private long lastSeq;
        private int consecutiveRejections;

        public HKReplayGuard(byte[] sessionKey)
        {
            if (sessionKey == null) throw new ArgumentNullException("sessionKey");
            key = sessionKey;
        }

        public long LastSeq { get { return lastSeq; } }
        public int ConsecutiveRejections { get { return consecutiveRejections; } }

        /// <summary>True once three messages in a row were refused: the session must close.</summary>
        public bool MustClose { get { return consecutiveRejections >= MaxConsecutiveRejections; } }

        public HKGuardVerdict Check(HKEnvelope env, long nowMs)
        {
            HKGuardVerdict verdict = Evaluate(env, nowMs);
            if (verdict == HKGuardVerdict.Accepted)
            {
                lastSeq = env.Seq;
                consecutiveRejections = 0;
            }
            else
            {
                consecutiveRejections++;
            }
            return verdict;
        }

        /// <summary>Counts a message that could not even be read as a signed message.</summary>
        public void RegisterRefusal()
        {
            consecutiveRejections++;
        }

        private HKGuardVerdict Evaluate(HKEnvelope env, long nowMs)
        {
            if (env == null || !env.VerifyMac(key)) return HKGuardVerdict.BadMac;
            if (env.Seq <= lastSeq) return HKGuardVerdict.ReplayedSeq;
            long skew = nowMs - env.Ts;
            if (skew > MaxSkewMs || skew < -MaxSkewMs) return HKGuardVerdict.StaleTimestamp;
            return HKGuardVerdict.Accepted;
        }
    }
}
