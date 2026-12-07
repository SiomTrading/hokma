using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;
using Xunit;

namespace Hokma.Tests
{
    /// <summary>Verifier for tests that do not care about the peer: accepts every connection.</summary>
    public sealed class AcceptConnections : HKIPeerVerifier
    {
        public bool IsHokma(int port, int? expectedPid, out string reason) { reason = null; return true; }
        public bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason) { reason = null; return true; }
    }

    /// <summary>A simulated TCP table: one row (the Hokma end of the connection) is added for the exact ports of the real socket.</summary>
    public sealed class SimulatedMachine : HKIPeerVerifier
    {
        public const string Data = "C:\\Users\\ana\\AppData\\Local\\Hokma";
        public const string Sid = "S-1-5-21-111-222-333-1001";
        public readonly Dictionary<int, HKPeerFacts> Processes = new Dictionary<int, HKPeerFacts>();
        public readonly List<HKTcpRow> ExtraRows = new List<HKTcpRow>();
        /// <summary>Pid that owns the Hokma end of the connection in the table, or 0 for "no row at all".</summary>
        public volatile int OwnerOfHokmaEnd = 4242;
        public volatile int ListenerPid = 4242;
        public string MySid = Sid;
        public int LastLocal, LastRemote;

        public static HKPeerFacts Engine(int pid) { return new HKPeerFacts { OwnerPid = pid, UserSid = Sid, ExePath = Data + "\\runtime\\a\\venv\\Scripts\\pythonw.exe" }; }

        public SimulatedMachine() { Processes[4242] = Engine(4242); }

        private sealed class Table : HKITcpTable
        {
            public IList<HKTcpRow> Rows;
            public IList<HKTcpRow> LoopbackConnections() { return Rows; }
        }

        private sealed class Describer : HKIProcessDescriber
        {
            public Dictionary<int, HKPeerFacts> All;
            public HKPeerFacts Describe(int pid) { HKPeerFacts f; return All.TryGetValue(pid, out f) ? f : null; }
        }

        /// <summary>The cheap pre-check: it only knows the listener, which is the real engine.</summary>
        public bool IsHokma(int port, int? expectedPid, out string reason)
        {
            return HKPeerRules.Accept(Processes.ContainsKey(ListenerPid) ? Processes[ListenerPid] : null, expectedPid, MySid, Data, out reason);
        }

        public bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason)
        {
            LastLocal = localPort;
            LastRemote = remotePort;
            List<HKTcpRow> rows = new List<HKTcpRow>(ExtraRows);
            rows.Add(new HKTcpRow { LocalPort = localPort, RemotePort = remotePort, OwnerPid = Environment.ProcessId });     // the AddOn's own end
            if (OwnerOfHokmaEnd > 0) rows.Add(new HKTcpRow { LocalPort = remotePort, RemotePort = localPort, OwnerPid = OwnerOfHokmaEnd });
            return new HKConnectionPeerCheck(new Table { Rows = rows }, new Describer { All = Processes }, MySid, Data, 2, 1).Verify(localPort, remotePort, expectedPid, out reason);
        }
    }

    public class PostConnectPeerTests
    {
        // ---- the logic that pairs the socket with its row and judges the other end

        private static bool Check(SimulatedMachine m, int? expected, out string reason)
        {
            return m.VerifyConnection(50001, 8770, expected, out reason);
        }

        [Fact]
        public void TheExactRowOwnedByTheRealEngineIsAccepted()
        {
            string reason;
            Assert.True(Check(new SimulatedMachine(), 4242, out reason), reason);
            Assert.True(Check(new SimulatedMachine(), null, out reason), reason);
        }

        [Fact]
        public void AnotherPidOwningTheRemotePortIsRejected()
        {
            SimulatedMachine m = new SimulatedMachine { OwnerOfHokmaEnd = 6666 };
            m.Processes[6666] = SimulatedMachine.Engine(6666);     // even a perfect-looking engine: the lock says 4242
            string reason;
            Assert.False(Check(m, 4242, out reason));
            Assert.Equal("pid_differs_from_lock", reason);
        }

        [Fact]
        public void AnotherWindowsUserIsRejected()
        {
            SimulatedMachine m = new SimulatedMachine();
            m.Processes[4242] = new HKPeerFacts { OwnerPid = 4242, UserSid = "S-1-5-21-999-999-999-1002", ExePath = SimulatedMachine.Data + "\\runtime\\a\\venv\\Scripts\\pythonw.exe" };
            string reason;
            Assert.False(Check(m, 4242, out reason));
            Assert.Equal("other_windows_user", reason);
        }

        [Fact]
        public void AnotherExecutableIsRejected()
        {
            SimulatedMachine m = new SimulatedMachine();
            m.Processes[4242] = new HKPeerFacts { OwnerPid = 4242, UserSid = SimulatedMachine.Sid, ExePath = "C:\\Users\\ana\\Downloads\\pythonw.exe" };
            string reason;
            Assert.False(Check(m, 4242, out reason));
            Assert.Equal("not_the_hokma_engine", reason);
        }

        [Fact]
        public void AConnectionThatIsNotInTheTableIsRejected()
        {
            SimulatedMachine m = new SimulatedMachine { OwnerOfHokmaEnd = 0 };
            string reason;
            Assert.False(Check(m, 4242, out reason));
            Assert.Equal("connection_not_in_table", reason);
        }

        [Fact]
        public void OnlyTheAddOnEndInTheTableDoesNotCountAsThePeer()
        {
            // the row local=my port, remote=Hokma port belongs to me (the AddOn); taking it as the peer would accept anything
            SimulatedMachine m = new SimulatedMachine { OwnerOfHokmaEnd = 0 };
            m.ExtraRows.Add(new HKTcpRow { LocalPort = 50001, RemotePort = 8770, OwnerPid = 4242 });
            string reason;
            Assert.False(Check(m, 4242, out reason));
        }

        [Fact]
        public void TwoDifferentOwnersForTheSameConnectionAreRejected()
        {
            SimulatedMachine m = new SimulatedMachine();
            m.ExtraRows.Add(new HKTcpRow { LocalPort = 8770, RemotePort = 50001, OwnerPid = 6666 });
            string reason;
            Assert.False(Check(m, 4242, out reason));
            Assert.Equal("ambiguous_connection", reason);
        }

        [Fact]
        public void RowOfAnotherConnectionOnTheSamePortIsIgnored()
        {
            SimulatedMachine m = new SimulatedMachine();
            m.ExtraRows.Add(new HKTcpRow { LocalPort = 8770, RemotePort = 50002, OwnerPid = 6666 });
            string reason;
            Assert.True(Check(m, 4242, out reason), reason);
        }

        [Fact]
        public void AnUnreadableTableFailsClosed()
        {
            HKConnectionPeerCheck check = new HKConnectionPeerCheck(new ThrowingTable(), new NullDescriber(), SimulatedMachine.Sid, SimulatedMachine.Data, 2, 1);
            string reason;
            Assert.False(check.Verify(50001, 8770, null, out reason));
            Assert.Equal("tcp_table_unavailable", reason);
        }

        private sealed class ThrowingTable : HKITcpTable { public IList<HKTcpRow> LoopbackConnections() { throw new InvalidOperationException(); } }
        private sealed class NullDescriber : HKIProcessDescriber { public HKPeerFacts Describe(int pid) { return null; } }

        // ---- the socket: no byte leaves before the check passes

        /// <summary>A plain TCP server that counts every byte it receives and says whether a connection arrived.</summary>
        private sealed class ByteCounter : IDisposable
        {
            private readonly TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
            public readonly int Port;
            public volatile int Accepted;
            public volatile int Bytes;
            public readonly ManualResetEvent Ended = new ManualResetEvent(false);

            public ByteCounter()
            {
                listener.Start();
                Port = ((IPEndPoint)listener.LocalEndpoint).Port;
                ThreadPool.QueueUserWorkItem(delegate
                {
                    try
                    {
                        using (TcpClient c = listener.AcceptTcpClient())
                        {
                            Accepted = 1;
                            c.ReceiveTimeout = 3000;
                            byte[] buf = new byte[4096];
                            NetworkStream s = c.GetStream();
                            int n;
                            while ((n = s.Read(buf, 0, buf.Length)) > 0) Bytes += n;
                        }
                    }
                    catch (Exception) { }
                    Ended.Set();
                });
            }

            public void Dispose() { try { listener.Stop(); } catch (Exception) { } }
        }

        [Fact]
        public void ARejectedPeerGetsZeroBytesAndTheSocketIsClosed()
        {
            foreach (int variant in new[] { 0, 1, 2, 3, 4 })
            {
                using (ByteCounter server = new ByteCounter())
                {
                    SimulatedMachine m = new SimulatedMachine();
                    if (variant == 0) m.OwnerOfHokmaEnd = 6666;                 // another pid holds the port
                    if (variant == 1) { m.OwnerOfHokmaEnd = 6666; m.Processes[6666] = SimulatedMachine.Engine(6666); }
                    if (variant == 2) m.Processes[4242] = new HKPeerFacts { OwnerPid = 4242, UserSid = "S-1-5-21-0-0-0-1", ExePath = SimulatedMachine.Engine(1).ExePath };
                    if (variant == 3) m.Processes[4242] = new HKPeerFacts { OwnerPid = 4242, UserSid = SimulatedMachine.Sid, ExePath = "C:\\temp\\evil.exe" };
                    if (variant == 4) m.OwnerOfHokmaEnd = 0;                    // not in the table
                    using (HKHokmaSocket socket = new HKHokmaSocket())
                    {
                        Assert.False(socket.Connect(server.Port, 1500, m, 4242));
                        Assert.NotNull(socket.Rejection);
                    }
                    Assert.True(server.Ended.WaitOne(4000), "the connection was never closed (variant " + variant + ")");
                    Assert.Equal(1, server.Accepted);
                    Assert.Equal(0, server.Bytes);
                    Assert.Equal(server.Port, m.LastRemote);
                }
            }
        }

        [Fact]
        public void AThrowingVerifierFailsClosedWithZeroBytes()
        {
            using (ByteCounter server = new ByteCounter())
            using (HKHokmaSocket socket = new HKHokmaSocket())
            {
                Assert.False(socket.Connect(server.Port, 1500, new ThrowingVerifier(), null));
                Assert.True(server.Ended.WaitOne(4000));
                Assert.Equal(0, server.Bytes);
            }
        }

        private sealed class ThrowingVerifier : HKIPeerVerifier
        {
            public bool IsHokma(int port, int? expectedPid, out string reason) { throw new InvalidOperationException(); }
            public bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason) { throw new InvalidOperationException(); }
        }

        [Fact]
        public void WithoutAVerifierThereIsNoConnection()
        {
            using (ByteCounter server = new ByteCounter())
            using (HKHokmaSocket socket = new HKHokmaSocket())
            {
                Assert.False(socket.Connect(server.Port, 1500, null, null));
                Thread.Sleep(200);
                Assert.Equal(0, server.Accepted);
            }
        }

        [Fact]
        public void TheRaceTheOwnerChangesAfterThePreCheckAndThroughTheLinkNothingIsSent()
        {
            // the pre-check saw the real engine (pid 4242); by the time the connection exists, another process holds the port
            using (ByteCounter server = new ByteCounter())
            {
                SimulatedMachine m = new SimulatedMachine();
                string reason;
                Assert.True(m.IsHokma(server.Port, 4242, out reason), reason);
                m.OwnerOfHokmaEnd = 6666;
                m.Processes[6666] = new HKPeerFacts { OwnerPid = 6666, UserSid = SimulatedMachine.Sid, ExePath = "C:\\Users\\ana\\AppData\\Local\\Temp\\x.exe" };
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys() };
                using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), new FakeClock(Vectors.NowMs), delegate { return new List<int> { server.Port }; }, m, delegate (int p) { return 4242; }, null))
                {
                    link.Start();
                    Assert.True(server.Ended.WaitOne(4000), "the connection was never closed");
                    Assert.Equal(1, server.Accepted);
                    Assert.Equal(0, server.Bytes);
                    Assert.False(link.Session.GetPairingInfo().Connected);
                }
            }
        }

        // ---- a real WebSocket server, written by hand, to check the framing of the client we now own

        private sealed class HandWrittenServer : IDisposable
        {
            private readonly TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
            public readonly int Port;
            public readonly List<string> Got = new List<string>();
            public volatile bool ClientFramesWereMasked = true;
            public Action<Stream> Script;
            public readonly ManualResetEvent Done = new ManualResetEvent(false);

            public HandWrittenServer()
            {
                listener.Start();
                Port = ((IPEndPoint)listener.LocalEndpoint).Port;
                ThreadPool.QueueUserWorkItem(delegate
                {
                    try
                    {
                        using (TcpClient c = listener.AcceptTcpClient())
                        {
                            c.ReceiveTimeout = 5000;
                            Stream s = c.GetStream();
                            StringBuilder head = new StringBuilder();
                            while (!head.ToString().EndsWith("\r\n\r\n")) head.Append((char)s.ReadByte());
                            string key = null;
                            foreach (string line in head.ToString().Split(new[] { "\r\n" }, StringSplitOptions.RemoveEmptyEntries))
                                if (line.StartsWith("Sec-WebSocket-Key:", StringComparison.OrdinalIgnoreCase)) key = line.Substring(18).Trim();
                            string accept = Convert.ToBase64String(SHA1.Create().ComputeHash(Encoding.ASCII.GetBytes(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")));
                            byte[] answer = Encoding.ASCII.GetBytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n");
                            s.Write(answer, 0, answer.Length);
                            if (Script != null) Script(s);
                            // read the client's frames until it ends
                            while (true)
                            {
                                int b0 = s.ReadByte();
                                if (b0 < 0) break;
                                int b1 = s.ReadByte();
                                if ((b1 & 0x80) == 0) ClientFramesWereMasked = false;
                                long len = b1 & 0x7F;
                                if (len == 126) len = (s.ReadByte() << 8) | s.ReadByte();
                                else if (len == 127) { len = 0; for (int i = 0; i < 8; i++) len = (len << 8) | (long)s.ReadByte(); }
                                byte[] mask = new byte[4];
                                for (int i = 0; i < 4; i++) mask[i] = (byte)s.ReadByte();
                                byte[] payload = new byte[len];
                                for (int i = 0; i < len; i++) payload[i] = (byte)(s.ReadByte() ^ mask[i & 3]);
                                int op = b0 & 0x0F;
                                if (op == 8) break;
                                if (op == 1) lock (Got) { Got.Add(Encoding.UTF8.GetString(payload)); }
                            }
                        }
                    }
                    catch (Exception) { }
                    Done.Set();
                });
            }

            public static void Frame(Stream s, int b0, byte[] payload)
            {
                s.WriteByte((byte)b0);
                if (payload.Length < 126) s.WriteByte((byte)payload.Length);
                else if (payload.Length <= 0xFFFF) { s.WriteByte(126); s.WriteByte((byte)(payload.Length >> 8)); s.WriteByte((byte)payload.Length); }
                else { s.WriteByte(127); for (int i = 7; i >= 0; i--) s.WriteByte((byte)((long)payload.Length >> (8 * i))); }
                s.Write(payload, 0, payload.Length);
                s.Flush();
            }

            public void Dispose() { try { listener.Stop(); } catch (Exception) { } }
        }

        [Fact]
        public void TheOwnClientFramesAndParsesMessagesFragmentsPingsAndLargePayloads()
        {
            string big = new string('x', 70000) + "end";
            using (HandWrittenServer server = new HandWrittenServer())
            {
                server.Script = delegate (Stream s)
                {
                    HandWrittenServer.Frame(s, 0x89, new byte[] { 1, 2 });                                   // ping: must be answered, not delivered
                    HandWrittenServer.Frame(s, 0x01, Encoding.UTF8.GetBytes("he"));                          // text, not final
                    HandWrittenServer.Frame(s, 0x00, Encoding.UTF8.GetBytes("llo "));                        // continuation
                    HandWrittenServer.Frame(s, 0x80, Encoding.UTF8.GetBytes("ni\u00f1o"));                    // final continuation, multi byte char
                    HandWrittenServer.Frame(s, 0x81, Encoding.UTF8.GetBytes(big));                           // 64 bit length form
                };
                List<string> received = new List<string>();
                using (HKHokmaSocket socket = new HKHokmaSocket())
                {
                    socket.Received += delegate (string t) { lock (received) { received.Add(t); } };
                    Assert.True(socket.Connect(server.Port, 1500, new AcceptConnections(), null));
                    DateTime end = DateTime.UtcNow.AddSeconds(5);
                    while (DateTime.UtcNow < end) { lock (received) { if (received.Count >= 2) break; } Thread.Sleep(10); }
                    lock (received)
                    {
                        Assert.Equal(2, received.Count);
                        Assert.Equal("hello ni\u00f1o", received[0]);
                        Assert.Equal(big, received[1]);
                    }
                    Assert.True(socket.Send("hola"));
                    Assert.True(socket.Send(big));
                    end = DateTime.UtcNow.AddSeconds(5);
                    while (DateTime.UtcNow < end) { lock (server.Got) { if (server.Got.Count >= 2) break; } Thread.Sleep(10); }
                    lock (server.Got)
                    {
                        Assert.Equal(2, server.Got.Count);
                        Assert.Equal("hola", server.Got[0]);
                        Assert.Equal(big, server.Got[1]);
                    }
                    Assert.True(server.ClientFramesWereMasked);
                }
                Assert.True(server.Done.WaitOne(5000));
            }
        }

        [Fact]
        public void AnUpgradeAnswerWithTheWrongKeyIsRefused()
        {
            TcpListener l = new TcpListener(IPAddress.Loopback, 0);
            l.Start();
            int port = ((IPEndPoint)l.LocalEndpoint).Port;
            ThreadPool.QueueUserWorkItem(delegate
            {
                try
                {
                    using (TcpClient c = l.AcceptTcpClient())
                    {
                        Stream s = c.GetStream();
                        StringBuilder head = new StringBuilder();
                        while (!head.ToString().EndsWith("\r\n\r\n")) head.Append((char)s.ReadByte());
                        byte[] a = Encoding.ASCII.GetBytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: AAAA\r\n\r\n");
                        s.Write(a, 0, a.Length);
                        Thread.Sleep(300);
                    }
                }
                catch (Exception) { }
            });
            using (HKHokmaSocket socket = new HKHokmaSocket())
                Assert.False(socket.Connect(port, 1500, new AcceptConnections(), null));
            l.Stop();
        }

        [Fact]
        public void ThroughTheLinkTheVerifiedEngineGetsItsHelloAndNobodyElse()
        {
            using (HandWrittenServer server = new HandWrittenServer())
            {
                SimulatedMachine m = new SimulatedMachine();
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys() };
                using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), new FakeClock(Vectors.NowMs), delegate { return new List<int> { server.Port }; }, m, delegate (int p) { return 4242; }, null))
                {
                    link.Start();
                    DateTime end = DateTime.UtcNow.AddSeconds(5);
                    while (DateTime.UtcNow < end) { lock (server.Got) { if (server.Got.Count >= 1) break; } Thread.Sleep(20); }
                    lock (server.Got)
                    {
                        Assert.True(server.Got.Count >= 1, "no hello");
                        Assert.Contains("\"hello\"", server.Got[0]);
                    }
                    Assert.Equal(server.Port, m.LastRemote);
                }
            }
        }
    }
}
