using System;
using System.Globalization;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport
{
    /// <summary>Signed message: {"t","id","seq","ts","body","mac"}. The body travels as text so nobody has to canonicalize JSON.</summary>
    public sealed class HKEnvelope
    {
        public string T;
        public string Id;
        public long Seq;
        public long Ts;
        public string Body;
        public string Mac;

        /// <summary>mac = hex(HMAC-SHA256(key, t \n id \n seq \n ts \n body)).</summary>
        public static string ComputeMac(byte[] key, string t, string id, long seq, long ts, string body)
        {
            string message = t + "\n" + id + "\n" + seq.ToString(CultureInfo.InvariantCulture) + "\n" + ts.ToString(CultureInfo.InvariantCulture) + "\n" + body;
            return HKSessionCrypto.HmacHex(key, message);
        }

        public static HKEnvelope Create(byte[] key, string t, string id, long seq, long ts, string body)
        {
            HKEnvelope e = new HKEnvelope { T = t, Id = id, Seq = seq, Ts = ts, Body = body };
            e.Mac = ComputeMac(key, t, id, seq, ts, body);
            return e;
        }

        public bool VerifyMac(byte[] key)
        {
            if (string.IsNullOrEmpty(Mac) || T == null || Id == null || Body == null) return false;
            return HKSessionCrypto.FixedTimeEquals(ComputeMac(key, T, Id, Seq, Ts, Body), Mac);
        }

        public string ToJson()
        {
            return HKJson.Serialize(new HKJsonObject().Set("t", T).Set("id", Id).Set("seq", Seq).Set("ts", Ts).Set("body", Body).Set("mac", Mac));
        }

        /// <summary>Reads a signed message. False when the text is not one (a plain frame, or malformed).</summary>
        public static bool TryParse(string text, out HKEnvelope env)
        {
            env = null;
            HKJsonObject o;
            if (!HKJson.TryParseObject(text, out o)) return false;
            string t = o.GetString("t");
            string id = o.GetString("id");
            string body = o.GetString("body");
            string mac = o.GetString("mac");
            long? seq = o.GetLong("seq");
            long? ts = o.GetLong("ts");
            if (t == null || id == null || body == null || mac == null || !seq.HasValue || !ts.HasValue) return false;
            env = new HKEnvelope { T = t, Id = id, Seq = seq.Value, Ts = ts.Value, Body = body, Mac = mac };
            return true;
        }

        // ------------------------------------------------------------ plain frames (before auth_ok)

        /// <summary>Frame used before the session key exists: {"t":..., "body":{...}}.</summary>
        public static string PlainFrame(string t, HKJsonObject body)
        {
            return HKJson.Serialize(new HKJsonObject().Set("t", t).Set("body", body ?? new HKJsonObject()));
        }

        public static bool TryParsePlain(string text, out string t, out HKJsonObject body)
        {
            t = null;
            body = null;
            HKJsonObject o;
            if (!HKJson.TryParseObject(text, out o)) return false;
            if (o.Has("mac")) return false;
            t = o.GetString("t");
            body = o.GetObject("body");
            return t != null && body != null;
        }
    }

    /// <summary>Why a message was refused.</summary>
    public enum HKGuardVerdict
    {
        Accepted,
        BadMac,
        ReplayedSeq,
        StaleTimestamp
    }
}
