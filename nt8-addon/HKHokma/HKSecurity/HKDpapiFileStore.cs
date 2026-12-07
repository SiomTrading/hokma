using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>
    /// Secret store backed by Windows DPAPI (current user) in a file under Documents\NinjaTrader 8\Hokma. Calls crypt32 directly,
    /// so it needs no extra assembly reference inside NinjaTrader.
    /// </summary>
    public sealed class HKDpapiFileStore : HKISecretStore
    {
        private const int UiForbidden = 0x1;
        private static readonly byte[] Entropy = Encoding.UTF8.GetBytes("hokma-nt8-local-state-v1");
        private readonly string path;

        public HKDpapiFileStore(string path)
        {
            this.path = path;
        }

        /// <summary>The default file: Documents\NinjaTrader 8\Hokma\state.bin</summary>
        public static string DefaultPath()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "NinjaTrader 8", "Hokma", "state.bin");
        }

        public byte[] Load()
        {
            if (!File.Exists(path)) return null;
            return Unprotect(File.ReadAllBytes(path));
        }

        public void Save(byte[] data)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            string temp = path + ".tmp";
            File.WriteAllBytes(temp, Protect(data));
            if (File.Exists(path)) File.Delete(path);
            File.Move(temp, path);
        }

        public void Delete()
        {
            if (File.Exists(path)) File.Delete(path);
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct DataBlob
        {
            public int cbData;
            public IntPtr pbData;
        }

        [DllImport("crypt32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool CryptProtectData(ref DataBlob dataIn, string description, ref DataBlob entropy, IntPtr reserved, IntPtr prompt, int flags, out DataBlob dataOut);

        [DllImport("crypt32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool CryptUnprotectData(ref DataBlob dataIn, IntPtr description, ref DataBlob entropy, IntPtr reserved, IntPtr prompt, int flags, out DataBlob dataOut);

        [DllImport("kernel32.dll")]
        private static extern IntPtr LocalFree(IntPtr handle);

        private static byte[] Protect(byte[] plain)
        {
            return Transform(plain, true);
        }

        private static byte[] Unprotect(byte[] cipher)
        {
            return Transform(cipher, false);
        }

        private static byte[] Transform(byte[] input, bool protect)
        {
            DataBlob inBlob = new DataBlob();
            DataBlob entropyBlob = new DataBlob();
            DataBlob outBlob = new DataBlob();
            IntPtr inPtr = IntPtr.Zero;
            IntPtr entropyPtr = IntPtr.Zero;
            try
            {
                inPtr = Marshal.AllocHGlobal(input.Length);
                Marshal.Copy(input, 0, inPtr, input.Length);
                inBlob.cbData = input.Length;
                inBlob.pbData = inPtr;
                entropyPtr = Marshal.AllocHGlobal(Entropy.Length);
                Marshal.Copy(Entropy, 0, entropyPtr, Entropy.Length);
                entropyBlob.cbData = Entropy.Length;
                entropyBlob.pbData = entropyPtr;
                bool ok = protect
                    ? CryptProtectData(ref inBlob, "Hokma", ref entropyBlob, IntPtr.Zero, IntPtr.Zero, UiForbidden, out outBlob)
                    : CryptUnprotectData(ref inBlob, IntPtr.Zero, ref entropyBlob, IntPtr.Zero, IntPtr.Zero, UiForbidden, out outBlob);
                if (!ok) throw new System.Security.Cryptography.CryptographicException(Marshal.GetLastWin32Error());
                byte[] result = new byte[outBlob.cbData];
                Marshal.Copy(outBlob.pbData, result, 0, outBlob.cbData);
                return result;
            }
            finally
            {
                if (outBlob.pbData != IntPtr.Zero) LocalFree(outBlob.pbData);
                if (inPtr != IntPtr.Zero) Marshal.FreeHGlobal(inPtr);
                if (entropyPtr != IntPtr.Zero) Marshal.FreeHGlobal(entropyPtr);
            }
        }
    }
}
