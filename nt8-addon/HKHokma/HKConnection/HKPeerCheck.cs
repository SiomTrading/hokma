using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection
{
    /// <summary>Says whether the program listening on a local port is this user's Hokma. Checked BEFORE anything is sent to it.</summary>
    public interface HKIPeerVerifier
    {
        /// <summary>True when 127.0.0.1:port is listened by the Hokma engine of this Windows user. expectedPid comes from engine.lock when there is one.</summary>
        bool IsHokma(int port, int? expectedPid, out string reason);

        /// <summary>
        /// The check that counts, made AFTER the TCP connect and before any byte is sent: the process on the other end of the exact connection
        /// (my ephemeral port to the Hokma port) is this user's Hokma engine. expectedPid is the pid of engine.lock when there is one.
        /// Fails closed: false on anything unknown.
        /// </summary>
        bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason);
    }

    /// <summary>One IPv4 loopback TCP connection as the operating system lists it.</summary>
    public sealed class HKTcpRow
    {
        public int LocalPort;
        public int RemotePort;
        public int OwnerPid;
    }

    /// <summary>The system TCP table (loopback IPv4 connections with their owner process). Simulated in tests.</summary>
    public interface HKITcpTable
    {
        IList<HKTcpRow> LoopbackConnections();
    }

    /// <summary>Facts about a process by pid. Null when the process cannot be described.</summary>
    public interface HKIProcessDescriber
    {
        HKPeerFacts Describe(int pid);
    }

    /// <summary>
    /// Pairs the AddOn's socket with its row in the TCP table and judges the process that owns the OTHER side. The table lists each
    /// connection twice, once per end, each with the pid of its own end; the Hokma end is the row local=Hokma port, remote=my port.
    /// </summary>
    public sealed class HKConnectionPeerCheck
    {
        private readonly HKITcpTable table;
        private readonly HKIProcessDescriber describer;
        private readonly string mySid;
        private readonly string dataDir;
        private readonly int attempts;
        private readonly int pauseMs;

        public HKConnectionPeerCheck(HKITcpTable table, HKIProcessDescriber describer, string mySid, string dataDir, int attempts, int pauseMs)
        {
            this.table = table;
            this.describer = describer;
            this.mySid = mySid;
            this.dataDir = dataDir;
            this.attempts = attempts < 1 ? 1 : attempts;
            this.pauseMs = pauseMs;
        }

        public bool Verify(int localPort, int remotePort, int? expectedPid, out string reason)
        {
            reason = "connection_not_in_table";
            for (int attempt = 0; attempt < attempts; attempt++)
            {
                if (attempt > 0 && pauseMs > 0) System.Threading.Thread.Sleep(pauseMs);
                IList<HKTcpRow> rows;
                try { rows = table.LoopbackConnections(); }
                catch (Exception) { reason = "tcp_table_unavailable"; return false; }
                int pid = 0;
                bool found = false;
                if (rows != null)
                {
                    foreach (HKTcpRow row in rows)
                    {
                        if (row == null || row.LocalPort != remotePort || row.RemotePort != localPort) continue;
                        if (found && row.OwnerPid != pid) { reason = "ambiguous_connection"; return false; }
                        found = true;
                        pid = row.OwnerPid;
                    }
                }
                if (!found) continue;
                if (pid <= 0) { reason = "no_owner"; return false; }
                HKPeerFacts facts;
                try { facts = describer.Describe(pid); }
                catch (Exception) { reason = "process_unreadable"; return false; }
                return HKPeerRules.Accept(facts, expectedPid, mySid, dataDir, out reason);
            }
            return false;
        }
    }

    /// <summary>Which programs count as the Hokma engine. Taken from how Hokma starts it (core/launcher.py, update/detached.py).</summary>
    public static class HKHokmaExecutables
    {
        /// <summary>The engine runs as the slot's pythonw.exe (python.exe or hokma.exe when started from a console).</summary>
        public static readonly string[] FileNames = { "pythonw.exe", "python.exe", "hokma.exe" };

        /// <summary>The engine always lives under the Hokma data folder: &lt;data&gt;\runtime\a|b\venv\Scripts\.</summary>
        public const string RuntimeFolder = "runtime";

        /// <summary>True when the executable is one of FileNames and sits inside &lt;dataDir&gt;\runtime.</summary>
        public static bool IsAllowed(string exePath, string dataDir)
        {
            if (string.IsNullOrEmpty(exePath) || string.IsNullOrEmpty(dataDir)) return false;
            string exe = Normalize(exePath);
            string root = Normalize(dataDir).TrimEnd('/') + "/" + RuntimeFolder + "/";
            if (exe.IndexOf("/../", StringComparison.Ordinal) >= 0 || exe.EndsWith("/..", StringComparison.Ordinal)) return false;
            if (!exe.StartsWith(root, StringComparison.Ordinal)) return false;
            string name = exe.Substring(exe.LastIndexOf('/') + 1);
            foreach (string allowed in FileNames)
                if (name == allowed) return true;
            return false;
        }

        private static string Normalize(string path)
        {
            return path.Replace('\\', '/').ToLowerInvariant();
        }
    }

    /// <summary>What the operating system says about the owner of a listening port.</summary>
    public sealed class HKPeerFacts
    {
        public int OwnerPid;
        public string ExePath;
        public string UserSid;
    }

    /// <summary>The decision, without any operating system call (so it is tested on Linux).</summary>
    public static class HKPeerRules
    {
        public static bool Accept(HKPeerFacts facts, int? expectedPid, string mySid, string dataDir, out string reason)
        {
            reason = null;
            if (facts == null) { reason = "not_listening"; return false; }
            if (expectedPid.HasValue && facts.OwnerPid != expectedPid.Value) { reason = "pid_differs_from_lock"; return false; }
            if (string.IsNullOrEmpty(mySid) || !string.Equals(facts.UserSid, mySid, StringComparison.OrdinalIgnoreCase)) { reason = "other_windows_user"; return false; }
            if (!HKHokmaExecutables.IsAllowed(facts.ExePath, dataDir)) { reason = "not_the_hokma_engine"; return false; }
            return true;
        }
    }

    /// <summary>Windows implementation: GetExtendedTcpTable (who listens on the port), then the process owner and its executable.</summary>
    public sealed class HKWindowsPeerVerifier : HKIPeerVerifier
    {
        private readonly string dataDir;
        private readonly string mySid;
        private readonly HKConnectionPeerCheck connectionCheck;
        private readonly System.Collections.Concurrent.ConcurrentDictionary<int, int> ownerSeenBefore = new System.Collections.Concurrent.ConcurrentDictionary<int, int>();

        public HKWindowsPeerVerifier(string dataDir, string mySid)
        {
            this.dataDir = dataDir;
            this.mySid = mySid;
            HKNativeSystem system = new HKNativeSystem();
            connectionCheck = new HKConnectionPeerCheck(system, system, mySid, dataDir, 10, 30);
        }

        /// <summary>Checks the exact connection. Without a pid from engine.lock, the pid the cheap pre-check saw on that port is used.</summary>
        public bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason)
        {
            int seen;
            if (!expectedPid.HasValue && ownerSeenBefore.TryGetValue(remotePort, out seen)) expectedPid = seen;
            try
            {
                return connectionCheck.Verify(localPort, remotePort, expectedPid, out reason);
            }
            catch (Exception ex)
            {
                if (!(ex is DllNotFoundException || ex is EntryPointNotFoundException || ex is System.ComponentModel.Win32Exception || ex is InvalidOperationException)) throw;
                reason = "check_unavailable";
                return false;
            }
        }

        public bool IsHokma(int port, int? expectedPid, out string reason)
        {
            HKPeerFacts facts = null;
            try
            {
                int pid = OwnerOfLoopbackListener(port);
                if (pid > 0) { facts = HKNativeSystem.DescribeProcess(pid); ownerSeenBefore[port] = pid; }
            }
            catch (Exception ex)
            {
                if (!(ex is DllNotFoundException || ex is EntryPointNotFoundException || ex is System.ComponentModel.Win32Exception || ex is InvalidOperationException)) throw;
                facts = null;
            }
            return HKPeerRules.Accept(facts, expectedPid, mySid, dataDir, out reason);
        }

        private static int OwnerOfLoopbackListener(int port)
        {
            return HKNativeSystem.ListenerOwner(port);
        }
    }

    /// <summary>The Windows calls behind the peer check: the TCP table, and who a process is (owner SID and executable).</summary>
    internal sealed class HKNativeSystem : HKITcpTable, HKIProcessDescriber
    {
        // ------------------------------------------------------------ native

        private const int AfInet = 2;
        private const int TcpTableOwnerPidListener = 3;
        private const int TcpTableOwnerPidConnections = 4;
        private const uint ProcessQueryLimitedInformation = 0x1000;
        private const uint TokenQuery = 0x8;
        private const int TokenUser = 1;
        private const uint LoopbackNetworkOrder = 0x0100007F;

        [DllImport("iphlpapi.dll", SetLastError = true)]
        private static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool sort, int family, int tableClass, uint reserved);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint access, bool inherit, int pid);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder name, ref int size);

        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);

        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool GetTokenInformation(IntPtr token, int infoClass, IntPtr info, int length, out int returned);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr handle);

        /// <summary>PID that listens on 127.0.0.1:port, or 0.</summary>
        internal static int ListenerOwner(int port)
        {
            foreach (RawRow row in ReadTable(TcpTableOwnerPidListener))
                if (row.LocalPort == port && row.LocalAddr == LoopbackNetworkOrder) return row.Pid;
            return 0;
        }

        public IList<HKTcpRow> LoopbackConnections()
        {
            List<HKTcpRow> result = new List<HKTcpRow>();
            foreach (RawRow row in ReadTable(TcpTableOwnerPidConnections))
                if (row.LocalAddr == LoopbackNetworkOrder && row.RemoteAddr == LoopbackNetworkOrder)
                    result.Add(new HKTcpRow { LocalPort = row.LocalPort, RemotePort = row.RemotePort, OwnerPid = row.Pid });
            return result;
        }

        public HKPeerFacts Describe(int pid)
        {
            return DescribeProcess(pid);
        }

        private struct RawRow
        {
            public uint LocalAddr;
            public uint RemoteAddr;
            public int LocalPort;
            public int RemotePort;
            public int Pid;
        }

        private static int PortOf(int raw)
        {
            int p = raw & 0xFFFF;
            return ((p & 0xFF) << 8) | ((p >> 8) & 0xFF);
        }

        /// <summary>The IPv4 TCP table of the given class. Throws Win32Exception when Windows refuses; an empty table is an empty list.</summary>
        private static List<RawRow> ReadTable(int tableClass)
        {
            List<RawRow> rows = new List<RawRow>();
            int size = 0;
            GetExtendedTcpTable(IntPtr.Zero, ref size, false, AfInet, tableClass, 0);
            for (int attempt = 0; attempt < 6 && size > 0; attempt++)
            {
                IntPtr buffer = Marshal.AllocHGlobal(size);
                try
                {
                    uint result = GetExtendedTcpTable(buffer, ref size, false, AfInet, tableClass, 0);
                    if (result == 122) continue;      // ERROR_INSUFFICIENT_BUFFER: the table grew, ask again with the new size
                    if (result != 0) throw new System.ComponentModel.Win32Exception((int)result);
                    int count = Marshal.ReadInt32(buffer);
                    // MIB_TCPROW_OWNER_PID: state, localAddr, localPort, remoteAddr, remotePort, owningPid (six 32 bit values)
                    for (int i = 0; i < count; i++)
                    {
                        IntPtr row = IntPtr.Add(buffer, 4 + i * 24);
                        rows.Add(new RawRow
                        {
                            LocalAddr = (uint)Marshal.ReadInt32(row, 4),
                            LocalPort = PortOf(Marshal.ReadInt32(row, 8)),
                            RemoteAddr = (uint)Marshal.ReadInt32(row, 12),
                            RemotePort = PortOf(Marshal.ReadInt32(row, 16)),
                            Pid = Marshal.ReadInt32(row, 20)
                        });
                    }
                    return rows;
                }
                finally
                {
                    Marshal.FreeHGlobal(buffer);
                }
            }
            return rows;
        }

        internal static HKPeerFacts DescribeProcess(int pid)
        {
            IntPtr process = OpenProcess(ProcessQueryLimitedInformation, false, pid);
            if (process == IntPtr.Zero) return new HKPeerFacts { OwnerPid = pid };
            IntPtr token = IntPtr.Zero;
            try
            {
                HKPeerFacts facts = new HKPeerFacts { OwnerPid = pid };
                StringBuilder name = new StringBuilder(1024);
                int length = name.Capacity;
                if (QueryFullProcessImageName(process, 0, name, ref length)) facts.ExePath = name.ToString(0, length);
                if (OpenProcessToken(process, TokenQuery, out token))
                {
                    int needed;
                    GetTokenInformation(token, TokenUser, IntPtr.Zero, 0, out needed);
                    if (needed > 0)
                    {
                        IntPtr info = Marshal.AllocHGlobal(needed);
                        try
                        {
                            int returned;
                            if (GetTokenInformation(token, TokenUser, info, needed, out returned))
                            {
                                IntPtr sidPointer = Marshal.ReadIntPtr(info);      // TOKEN_USER starts with the SID pointer
                                facts.UserSid = new System.Security.Principal.SecurityIdentifier(sidPointer).Value;
                            }
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(info);
                        }
                    }
                }
                return facts;
            }
            finally
            {
                if (token != IntPtr.Zero) CloseHandle(token);
                CloseHandle(process);
            }
        }
    }

    /// <summary>Finds Hokma on this PC: the port in engine.lock first, then 8765 to 8775. Only ports that pass the peer check are returned. Never opens a port.</summary>
    public static class HKHokmaLocator
    {
        public const int FirstPort = 8765;
        public const int LastPort = 8775;

        /// <summary>Hokma data folder, as hokma_data_dir() on Windows: HOKMA_DATA_DIR, else %LOCALAPPDATA%\Hokma.</summary>
        public static string DataDir()
        {
            string over = Environment.GetEnvironmentVariable("HOKMA_DATA_DIR");
            if (!string.IsNullOrEmpty(over)) return over;
            string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
            if (string.IsNullOrEmpty(local))
                local = System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "AppData", "Local");
            return System.IO.Path.Combine(local, "Hokma");
        }

        /// <summary>Ports to connect to, in order: the verified lock port, then the verified ports of 8765 to 8775. No blind sweep.</summary>
        public static IList<int> VerifiedPorts(string dataDir, HKIPeerVerifier verifier)
        {
            List<int> ports = new List<int>();
            int pid;
            int lockPort = ReadLock(System.IO.Path.Combine(dataDir, "engine.lock"), out pid);
            string reason;
            if (lockPort > 0 && verifier.IsHokma(lockPort, pid > 0 ? (int?)pid : null, out reason)) ports.Add(lockPort);
            for (int p = FirstPort; p <= LastPort; p++)
            {
                if (ports.Contains(p)) continue;
                if (verifier.IsHokma(p, null, out reason)) ports.Add(p);
            }
            return ports;
        }

        /// <summary>The pid engine.lock names for this port, or null when there is no lock or it is for another port.</summary>
        public static int? LockPidFor(string dataDir, int port)
        {
            int pid;
            int lockPort = ReadLock(System.IO.Path.Combine(dataDir, "engine.lock"), out pid);
            return lockPort == port && pid > 0 ? (int?)pid : null;
        }

        /// <summary>Port and pid written in engine.lock ({"pid","port","started_at"}); port 0 when there is no usable lock.</summary>
        public static int ReadLock(string lockPath, out int pid)
        {
            pid = 0;
            try
            {
                HKJsonObject o;
                if (!HKJson.TryParseObject(File.ReadAllText(lockPath), out o)) return 0;
                long? port = o.GetLong("port");
                long? p = o.GetLong("pid");
                if (p.HasValue && p.Value > 0 && p.Value < int.MaxValue) pid = (int)p.Value;
                if (port.HasValue && port.Value > 0 && port.Value < 65536) return (int)port.Value;
            }
            catch (Exception ex)
            {
                if (!(ex is IOException || ex is UnauthorizedAccessException || ex is ArgumentException || ex is NotSupportedException)) throw;
            }
            return 0;
        }
    }
}
