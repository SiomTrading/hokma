using System;
using System.Collections.Generic;
using System.Security.Cryptography;
using System.Text;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>Claims of a verified activation.</summary>
    public sealed class HKPassClaims
    {
        public string Kid;
        public string Iss;
        public string Aud;
        public string Sub;
        public string Mid;
        public string Ent;
        public long Iat;
        public long Exp;
        public string Jti;
        public string MinAddonVersion;
        public List<string> BlockedVersions = new List<string>();
    }

    /// <summary>Outcome of checking an activation. Code is one of the activation_refused codes when Ok is false.</summary>
    public sealed class HKPassResult
    {
        public bool Ok;
        public string Code;
        public HKPassClaims Claims;

        public static HKPassResult Fail(string code) { return new HKPassResult { Ok = false, Code = code }; }
    }

    /// <summary>Checks the RS256 activation the portal signs for one user and one PC (PROTOCOL.md "Activacion").</summary>
    public static class HKPassVerifier
    {
        public const string Issuer = "siomtrading-portal";
        public const string Audience = "hokma-nt8";
        public const string Entitlement = "hokma";
        public const long FutureSkewSeconds = 60;
        public const string VersionOutdated = "version_outdated";

        /// <summary>
        /// Verifies kid, signature, iss, aud, exp, iat, mid, ent and finally the AddOn version policy.
        /// The keys, the clock and the version are parameters so tests can pin them.
        /// Codes: malformed, bad_kid, bad_signature, bad_iss, bad_aud, expired, not_yet_valid, wrong_machine, wrong_entitlement, version_outdated.
        /// </summary>
        public static HKPassResult Verify(string jwt, IDictionary<string, KeyValuePair<string, string>> keys, string expectedMachineId, long nowMs, string addonVersion)
        {
            if (string.IsNullOrEmpty(jwt)) return HKPassResult.Fail("malformed");
            string[] parts = jwt.Split('.');
            if (parts.Length != 3) return HKPassResult.Fail("malformed");

            byte[] signature;
            HKJsonObject header;
            HKJsonObject payload;
            try
            {
                signature = HKBase64Url.Decode(parts[2]);
                header = HKJson.ParseObject(Encoding.UTF8.GetString(HKBase64Url.Decode(parts[0])));
                payload = HKJson.ParseObject(Encoding.UTF8.GetString(HKBase64Url.Decode(parts[1])));
            }
            catch (Exception ex)
            {
                if (ex is FormatException || ex is HKHokmaJsonException || ex is ArgumentException) return HKPassResult.Fail("malformed");
                throw;
            }
            if (header.GetString("alg") != "RS256") return HKPassResult.Fail("malformed");

            string kid = header.GetString("kid");
            KeyValuePair<string, string> key;
            if (kid == null || keys == null || !keys.TryGetValue(kid, out key) || HKPortalKey.IsPlaceholderValue(key.Key) || HKPortalKey.IsPlaceholderValue(key.Value))
                return HKPassResult.Fail("bad_kid");

            bool signatureOk;
            try
            {
                using (RSA rsa = RSA.Create())
                {
                    rsa.ImportParameters(HKSessionCrypto.PublicParameters(key.Key, key.Value));
                    signatureOk = rsa.VerifyData(Encoding.ASCII.GetBytes(parts[0] + "." + parts[1]), signature, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
                }
            }
            catch (Exception ex)
            {
                if (ex is CryptographicException || ex is FormatException || ex is ArgumentException) return HKPassResult.Fail("bad_signature");
                throw;
            }
            if (!signatureOk) return HKPassResult.Fail("bad_signature");

            HKPassClaims c = ReadClaims(payload);
            if (c == null) return HKPassResult.Fail("malformed");
            c.Kid = kid;
            if (c.Iss != Issuer) return HKPassResult.Fail("bad_iss");
            if (c.Aud != Audience) return HKPassResult.Fail("bad_aud");
            long nowSeconds = nowMs / 1000;
            if (c.Exp <= nowSeconds) return HKPassResult.Fail("expired");
            if (c.Iat > nowSeconds + FutureSkewSeconds) return HKPassResult.Fail("not_yet_valid");
            if (!HKSessionCrypto.FixedTimeEquals(c.Mid, expectedMachineId)) return HKPassResult.Fail("wrong_machine");
            if (c.Ent != Entitlement) return HKPassResult.Fail("wrong_entitlement");
            if (!HKAddonVersion.IsAllowed(addonVersion, c.MinAddonVersion, c.BlockedVersions))
                return new HKPassResult { Ok = false, Code = VersionOutdated, Claims = c };
            return new HKPassResult { Ok = true, Claims = c };
        }

        private static HKPassClaims ReadClaims(HKJsonObject p)
        {
            HKPassClaims c = new HKPassClaims();
            c.Iss = p.GetString("iss");
            c.Aud = p.GetString("aud");
            c.Mid = p.GetString("mid");
            c.Ent = p.GetString("ent");
            c.Jti = p.GetString("jti");
            c.MinAddonVersion = p.GetString("min_addon_version");
            List<object> blocked = p.GetArray("blocked_versions");
            if (blocked != null)
            {
                foreach (object o in blocked)
                {
                    string s = o as string;
                    if (s != null) c.BlockedVersions.Add(s);
                }
            }
            object sub = p.Get("sub");
            if (sub is long) c.Sub = ((long)sub).ToString(System.Globalization.CultureInfo.InvariantCulture);
            else c.Sub = sub as string;
            long? iat = p.GetLong("iat");
            long? exp = p.GetLong("exp");
            if (!iat.HasValue || !exp.HasValue || c.Sub == null) return null;
            c.Iat = iat.Value;
            c.Exp = exp.Value;
            return c;
        }
    }
}
