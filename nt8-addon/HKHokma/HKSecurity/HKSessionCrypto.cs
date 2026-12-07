using System;
using System.Security.Cryptography;
using System.Text;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>Base64url helpers (no padding), as used by the activation token and the RSA key parameters.</summary>
    public static class HKBase64Url
    {
        public static byte[] Decode(string text)
        {
            if (text == null) throw new FormatException("null");
            string s = text.Replace('-', '+').Replace('_', '/');
            switch (s.Length % 4)
            {
                case 0: break;
                case 2: s += "=="; break;
                case 3: s += "="; break;
                default: throw new FormatException("bad base64url length");
            }
            return Convert.FromBase64String(s);
        }

        public static string Encode(byte[] data)
        {
            return Convert.ToBase64String(data).TrimEnd('=').Replace('+', '-').Replace('/', '_');
        }
    }

    /// <summary>Random bytes, HMAC and constant-time comparison used by the Hokma link.</summary>
    public static class HKSessionCrypto
    {
        public static byte[] RandomBytes(int count)
        {
            byte[] b = new byte[count];
            using (RandomNumberGenerator rng = RandomNumberGenerator.Create())
            {
                rng.GetBytes(b);
            }
            return b;
        }

        /// <summary>RSA public key from the base64url modulus and exponent.</summary>
        public static RSAParameters PublicParameters(string nB64Url, string eB64Url)
        {
            RSAParameters p = new RSAParameters();
            p.Modulus = StripLeadingZeros(HKBase64Url.Decode(nB64Url));
            p.Exponent = StripLeadingZeros(HKBase64Url.Decode(eB64Url));
            return p;
        }

        /// <summary>HMAC-SHA256 over the parts joined with a line feed (UTF-8). Raw bytes.</summary>
        public static byte[] Hmac(byte[] key, params string[] parts)
        {
            using (HMACSHA256 h = new HMACSHA256(key))
            {
                return h.ComputeHash(Encoding.UTF8.GetBytes(string.Join("\n", parts)));
            }
        }

        /// <summary>HMAC-SHA256 over the parts joined with a line feed, as lower case hex.</summary>
        public static string HmacHex(byte[] key, params string[] parts)
        {
            return ToHex(Hmac(key, parts));
        }

        /// <summary>Comparison whose time does not depend on where the texts differ.</summary>
        public static bool FixedTimeEquals(string a, string b)
        {
            if (a == null || b == null) return false;
            int diff = a.Length ^ b.Length;
            int n = Math.Min(a.Length, b.Length);
            for (int i = 0; i < n; i++) diff |= a[i] ^ b[i];
            return diff == 0;
        }

        public static string ToHex(byte[] data)
        {
            StringBuilder sb = new StringBuilder(data.Length * 2);
            for (int i = 0; i < data.Length; i++) sb.Append(data[i].ToString("x2"));
            return sb.ToString();
        }

        public static byte[] FromHex(string hex)
        {
            if (hex == null || hex.Length % 2 != 0) throw new FormatException("bad hex");
            byte[] b = new byte[hex.Length / 2];
            for (int i = 0; i < b.Length; i++) b[i] = Convert.ToByte(hex.Substring(i * 2, 2), 16);
            return b;
        }

        private static byte[] StripLeadingZeros(byte[] b)
        {
            int i = 0;
            while (i < b.Length - 1 && b[i] == 0) i++;
            if (i == 0) return b;
            byte[] r = new byte[b.Length - i];
            Buffer.BlockCopy(b, i, r, 0, r.Length);
            return r;
        }
    }
}
