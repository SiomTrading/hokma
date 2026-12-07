using System;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity
{
    /// <summary>Where the secret local state lives. The real one encrypts with Windows DPAPI (HKDpapiFileStore).</summary>
    public interface HKISecretStore
    {
        /// <summary>The stored bytes, or null when there is nothing (or it cannot be read).</summary>
        byte[] Load();
        void Save(byte[] data);
        void Delete();
    }

    public sealed class HKMemorySecretStore : HKISecretStore
    {
        private byte[] data;
        public byte[] Load() { return data == null ? null : (byte[])data.Clone(); }
        public void Save(byte[] value) { data = (byte[])value.Clone(); }
        public void Delete() { data = null; }
    }

    /// <summary>What the AddOn keeps between runs: the pair with one Hokma, the activation, and why it is blocked (if it is).</summary>
    public sealed class HKLocalState
    {
        public string MachineId;
        public string PairId;
        public byte[] PairKey;
        public string Activation;
        public string BlockedReason;

        public bool HasPair { get { return !string.IsNullOrEmpty(PairId) && PairKey != null && PairKey.Length == 32; } }

        public string ToJson()
        {
            return HKJson.Serialize(new HKJsonObject()
                .Set("mid", MachineId)
                .SetIf("pair_id", PairId)
                .SetIf("pair_key", PairKey == null ? null : HKSessionCrypto.ToHex(PairKey))
                .SetIf("activation", Activation)
                .SetIf("blocked", BlockedReason));
        }

        public static HKLocalState Parse(string text)
        {
            HKJsonObject o;
            if (!HKJson.TryParseObject(text, out o)) return null;
            HKLocalState s = new HKLocalState();
            s.MachineId = o.GetString("mid");
            s.PairId = o.GetString("pair_id");
            s.Activation = o.GetString("activation");
            s.BlockedReason = o.GetString("blocked");
            string key = o.GetString("pair_key");
            if (key != null)
            {
                try { s.PairKey = HKSessionCrypto.FromHex(key); }
                catch (FormatException) { s.PairKey = null; }
            }
            return s;
        }
    }

    /// <summary>Reads and writes the HKLocalState through a secret store. A state that belongs to another machine id is ignored.</summary>
    public sealed class HKLocalStateStore
    {
        private readonly HKISecretStore store;
        private readonly string machineId;

        public HKLocalStateStore(HKISecretStore store, string machineId)
        {
            this.store = store ?? new HKMemorySecretStore();
            this.machineId = machineId;
        }

        public HKLocalState Load()
        {
            HKLocalState s = null;
            try
            {
                byte[] raw = store.Load();
                if (raw != null) s = HKLocalState.Parse(System.Text.Encoding.UTF8.GetString(raw));
            }
            catch (Exception ex)
            {
                if (!(ex is System.IO.IOException || ex is UnauthorizedAccessException || ex is System.Security.Cryptography.CryptographicException || ex is ArgumentException)) throw;
            }
            if (s == null || s.MachineId != machineId) return new HKLocalState { MachineId = machineId };
            return s;
        }

        /// <summary>Writes the state. Throws if it cannot be stored: the caller must not tell Hokma it worked.</summary>
        public void Save(HKLocalState s)
        {
            s.MachineId = machineId;
            store.Save(System.Text.Encoding.UTF8.GetBytes(s.ToJson()));
        }
    }
}
