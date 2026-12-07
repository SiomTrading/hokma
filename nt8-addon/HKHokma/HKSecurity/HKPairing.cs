using System;
using System.Security.Cryptography;
using System.Text;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>
    /// Local pairing between this AddOn and one Hokma (PROTOCOL.md "Emparejamiento"): P-256 ECDH, an 8 character code that Hokma
    /// shows and the student types here, a short fingerprint to compare, and the derived pair key. No server is involved.
    /// </summary>
    public static class HKPairing
    {
        public const int PointBytes = 65;
        public const int CodeLength = 8;
        public const int PbkdfIterations = 200000;
        /// <summary>Characters of the pairing code (no 0, O, 1, I, L).</summary>
        public const string CodeAlphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";

        /// <summary>Short fingerprint of a public point: first 12 hex digits of SHA-256, upper case, as XXXX-XXXX-XXXX.</summary>
        public static string Fingerprint(byte[] pub)
        {
            using (SHA256 sha = SHA256.Create())
            {
                string hex = HKSessionCrypto.ToHex(sha.ComputeHash(pub)).Substring(0, 12).ToUpperInvariant();
                return hex.Substring(0, 4) + "-" + hex.Substring(4, 4) + "-" + hex.Substring(8, 4);
            }
        }

        /// <summary>A new ephemeral P-256 key.</summary>
        public static ECDiffieHellman NewEphemeral()
        {
            return ECDiffieHellman.Create(ECCurve.NamedCurves.nistP256);
        }

        /// <summary>Uncompressed point (0x04 || X || Y, 65 bytes) of a key.</summary>
        public static byte[] PublicPoint(ECDiffieHellman key)
        {
            ECParameters p = key.ExportParameters(false);
            byte[] point = new byte[PointBytes];
            point[0] = 4;
            CopyRight(p.Q.X, point, 1, 32);
            CopyRight(p.Q.Y, point, 33, 32);
            return point;
        }

        /// <summary>S = SHA-256 of the raw x coordinate of the ECDH secret, 32 bytes.</summary>
        public static byte[] SharedSecret(ECDiffieHellman mine, byte[] peerPoint)
        {
            if (peerPoint == null || peerPoint.Length != PointBytes || peerPoint[0] != 4) throw new ArgumentException("not an uncompressed P-256 point");
            ECParameters peer = new ECParameters();
            peer.Curve = ECCurve.NamedCurves.nistP256;
            peer.Q.X = Slice(peerPoint, 1, 32);
            peer.Q.Y = Slice(peerPoint, 33, 32);
            using (ECDiffieHellman other = ECDiffieHellman.Create(peer))
            {
                return mine.DeriveKeyFromHash(other.PublicKey, HashAlgorithmName.SHA256);
            }
        }

        /// <summary>
        /// code_key = PBKDF2-HMAC-SHA256(password = code, salt = "hokma-pair-v2" \n nonce_a \n hex(pub_a) \n hex(pub_h), 200000 iterations, 32 bytes).
        /// Slow on purpose: someone who recorded a confirmation cannot test codes cheaply.
        /// </summary>
        public static byte[] CodeKey(string code, string nonceA, byte[] pubA, byte[] pubH)
        {
            byte[] salt = Encoding.UTF8.GetBytes("hokma-pair-v2\n" + nonceA + "\n" + HKSessionCrypto.ToHex(pubA) + "\n" + HKSessionCrypto.ToHex(pubH));
            using (Rfc2898DeriveBytes kdf = new Rfc2898DeriveBytes(Encoding.UTF8.GetBytes(code), salt, PbkdfIterations, HashAlgorithmName.SHA256))
            {
                return kdf.GetBytes(32);
            }
        }

        /// <summary>K = HMAC-SHA256(key = S, message = code_key bytes). Mixes the ECDH secret with the code.</summary>
        public static byte[] PairSecret(byte[] s, byte[] codeKey)
        {
            using (HMACSHA256 h = new HMACSHA256(s))
            {
                return h.ComputeHash(codeKey);
            }
        }

        /// <summary>hex(HMAC(K, "hokma-pair-h" \n hex(pub_a) \n hex(pub_h) \n nonce_a)): what Hokma proves (only after the AddOn proved first).</summary>
        public static string ConfirmFromHokma(byte[] k, byte[] pubA, byte[] pubH, string nonceA)
        {
            return HKSessionCrypto.HmacHex(k, "hokma-pair-h", HKSessionCrypto.ToHex(pubA), HKSessionCrypto.ToHex(pubH), nonceA);
        }

        /// <summary>hex(HMAC(K, "hokma-pair-a" ...)): what the AddOn proves.</summary>
        public static string ConfirmFromAddon(byte[] k, byte[] pubA, byte[] pubH, string nonceA)
        {
            return HKSessionCrypto.HmacHex(k, "hokma-pair-a", HKSessionCrypto.ToHex(pubA), HKSessionCrypto.ToHex(pubH), nonceA);
        }

        /// <summary>pair_key = HMAC(K, "hokma-pair-key" \n mid \n pair_id), 32 bytes.</summary>
        public static byte[] PairKey(byte[] k, string mid, string pairId)
        {
            return HKSessionCrypto.Hmac(k, "hokma-pair-key", mid, pairId);
        }

        public static string ProofFromHokma(byte[] pairKey, string mid, string nonceA, string nonceH)
        {
            return HKSessionCrypto.HmacHex(pairKey, "hokma-auth-h", mid, nonceA, nonceH);
        }

        public static string ProofFromAddon(byte[] pairKey, string mid, string nonceA, string nonceH)
        {
            return HKSessionCrypto.HmacHex(pairKey, "hokma-auth-a", mid, nonceA, nonceH);
        }

        /// <summary>session_key = HMAC(pair_key, "hokma-session" \n nonce_a \n nonce_h), 32 bytes.</summary>
        public static byte[] SessionKey(byte[] pairKey, string nonceA, string nonceH)
        {
            return HKSessionCrypto.Hmac(pairKey, "hokma-session", nonceA, nonceH);
        }

        private static byte[] Slice(byte[] source, int offset, int count)
        {
            byte[] r = new byte[count];
            Buffer.BlockCopy(source, offset, r, 0, count);
            return r;
        }

        private static void CopyRight(byte[] source, byte[] target, int offset, int width)
        {
            if (source == null || source.Length > width) throw new CryptographicException("bad point coordinate");
            Buffer.BlockCopy(source, 0, target, offset + width - source.Length, source.Length);
        }
    }
}
