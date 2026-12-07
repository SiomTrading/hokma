using System;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>Identity of this PC and Windows user: hex(SHA-256(MachineGuid + SID)), lower case.</summary>
    public static class HKMachineId
    {
        /// <summary>Pure function used by the tests: the same string Hokma computes on the Python side.</summary>
        public static string Compute(string machineGuid, string sid)
        {
            if (machineGuid == null) throw new ArgumentNullException("machineGuid");
            if (sid == null) throw new ArgumentNullException("sid");
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(machineGuid + sid));
                StringBuilder sb = new StringBuilder(hash.Length * 2);
                for (int i = 0; i < hash.Length; i++) sb.Append(hash[i].ToString("x2"));
                return sb.ToString();
            }
        }

        /// <summary>Machine id of this PC for the Windows user running NinjaTrader. Throws if Windows does not give the two values.</summary>
        public static string Current()
        {
            return Compute(ReadMachineGuid(), ReadUserSid());
        }

        public static string ReadMachineGuid()
        {
            using (RegistryKey baseKey = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
            using (RegistryKey key = baseKey.OpenSubKey(@"SOFTWARE\Microsoft\Cryptography"))
            {
                object value = key == null ? null : key.GetValue("MachineGuid");
                string text = value as string;
                if (string.IsNullOrEmpty(text)) throw new InvalidOperationException("MachineGuid not available");
                return text;
            }
        }

        public static string ReadUserSid()
        {
            using (WindowsIdentity identity = WindowsIdentity.GetCurrent())
            {
                if (identity == null || identity.User == null) throw new InvalidOperationException("Windows SID not available");
                return identity.User.Value;
            }
        }
    }
}
