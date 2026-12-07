using System.Collections.Generic;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>
    /// Public keys of the SiomTrading portal that signs the Hokma activation, one per key id (kid), RSA-2048, modulus and
    /// exponent in base64url. This is the ONLY file that holds the keys. The constants below are PLACEHOLDERS: before the AddOn
    /// is given to anyone, replace them with the public half of the production key (secret HOKMA_PASS_PRIVATE_KEY of the portal)
    /// and keep the kid equal to HOKMA_PASS_KID of the portal.
    /// While they are placeholders the AddOn shows "Hokma sin configurar" and never connects.
    /// To rotate a key: add a second kid here, ship a new AddOn, then change HOKMA_PASS_KID in the portal.
    /// The script nt8-addon/build_zip.py can write the constants for you: python build_zip.py --portal-public-pem key.pem
    /// </summary>
    public static class HKPortalKey
    {
        public const string Placeholder = "REPLACE_WITH_PRODUCTION_PORTAL_KEY";

        public const string HOKMA_PORTAL_KID = "k1";
        public const string HOKMA_PORTAL_PUBLIC_N = "REPLACE_WITH_PRODUCTION_PORTAL_KEY";
        public const string HOKMA_PORTAL_PUBLIC_E = "REPLACE_WITH_PRODUCTION_PORTAL_KEY";

        /// <summary>True while the embedded key has not been replaced with the real one.</summary>
        public static bool IsPlaceholder
        {
            get { return IsPlaceholderValue(HOKMA_PORTAL_PUBLIC_N) || IsPlaceholderValue(HOKMA_PORTAL_PUBLIC_E); }
        }

        public static bool IsPlaceholderValue(string value)
        {
            return string.IsNullOrEmpty(value) || value.StartsWith("REPLACE_", System.StringComparison.Ordinal);
        }

        /// <summary>The keys this build trusts: kid -> (modulus, exponent).</summary>
        public static IDictionary<string, KeyValuePair<string, string>> Embedded()
        {
            Dictionary<string, KeyValuePair<string, string>> keys = new Dictionary<string, KeyValuePair<string, string>>();
            keys[HOKMA_PORTAL_KID] = new KeyValuePair<string, string>(HOKMA_PORTAL_PUBLIC_N, HOKMA_PORTAL_PUBLIC_E);
            return keys;
        }
    }
}
