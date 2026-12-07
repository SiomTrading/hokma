using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;
using Xunit;

namespace Hokma.Tests
{
    public class OutboundQueueTests
    {
        [Fact]
        public void FillingTheQueueReportsOverflowAndNothingAcceptedBeforeIsLost()
        {
            HKOutboundQueue q = new HKOutboundQueue(16);
            for (int i = 0; i < 16; i++) Assert.Equal(HKEnqueueResult.Accepted, q.Enqueue("order-" + i));
            Assert.Equal(HKEnqueueResult.Overflow, q.Enqueue("order-16"));
            Assert.True(q.Overflowed);
            // after overflow nothing else is taken in, so what was accepted is exactly what drains, in order
            Assert.Equal(HKEnqueueResult.Overflow, q.Enqueue("order-17"));
            List<string> drained = new List<string>();
            string text;
            while (q.TryDequeue(out text)) drained.Add(text);
            Assert.Equal(16, drained.Count);
            for (int i = 0; i < 16; i++) Assert.Equal("order-" + i, drained[i]);
        }

        [Fact]
        public void AFullQueueNeverDropsTheOldestMessage()
        {
            HKOutboundQueue q = new HKOutboundQueue(4);
            for (int i = 0; i < 10; i++) q.Enqueue("m" + i);
            string text;
            Assert.True(q.TryDequeue(out text));
            Assert.Equal("m0", text);
        }

        [Fact]
        public void HeartbeatNeverBlocksAndNeverMarksOverflow()
        {
            HKOutboundQueue q = new HKOutboundQueue(2);
            Assert.True(q.TryEnqueueDroppable("hb1"));
            Assert.True(q.TryEnqueueDroppable("hb2"));
            Stopwatch w = Stopwatch.StartNew();
            Assert.False(q.TryEnqueueDroppable("hb3"));
            Assert.True(w.ElapsedMilliseconds < 200);
            Assert.False(q.Overflowed);
            Assert.Equal(2, q.Count);
        }

        [Fact]
        public void CompletedQueueRefusesEverything()
        {
            HKOutboundQueue q = new HKOutboundQueue(2);
            q.Enqueue("a");
            q.Complete();
            Assert.Equal(HKEnqueueResult.Completed, q.Enqueue("b"));
            Assert.False(q.TryEnqueueDroppable("c"));
            string text;
            Assert.False(q.TryDequeue(out text));
        }

        /// <summary>A Hokma that accepts the WebSocket upgrade and then never reads a byte.</summary>
        private sealed class StalledServer : IDisposable
        {
            public readonly int Port;
            private readonly TcpListener listener;
            private TcpClient client;

            public StalledServer()
            {
                listener = new TcpListener(IPAddress.Loopback, 0);
                listener.Start();
                Port = ((IPEndPoint)listener.LocalEndpoint).Port;
                new Thread(new ThreadStart(Run)) { IsBackground = true }.Start();
            }

            private void Run()
            {
                try
                {
                    client = listener.AcceptTcpClient();
                    Stream s = client.GetStream();
                    StringBuilder head = new StringBuilder();
                    byte[] one = new byte[1];
                    while (!head.ToString().EndsWith("\r\n\r\n", StringComparison.Ordinal))
                    {
                        if (s.Read(one, 0, 1) != 1) return;
                        head.Append((char)one[0]);
                    }
                    string key = null;
                    foreach (string line in head.ToString().Split(new[] { "\r\n" }, StringSplitOptions.None))
                        if (line.StartsWith("Sec-WebSocket-Key:", StringComparison.OrdinalIgnoreCase)) key = line.Substring(18).Trim();
                    string accept;
                    using (SHA1 sha = SHA1.Create()) accept = Convert.ToBase64String(sha.ComputeHash(Encoding.ASCII.GetBytes(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")));
                    byte[] answer = Encoding.ASCII.GetBytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n");
                    s.Write(answer, 0, answer.Length);
                    Thread.Sleep(60000);        // never reads again
                }
                catch (Exception) { }
            }

            public void Dispose()
            {
                try { listener.Stop(); } catch (Exception) { }
                try { if (client != null) client.Close(); } catch (Exception) { }
            }
        }

        [Fact]
        public void ASocketWhoseHokmaStopsReadingClosesWithOverflowInsteadOfDroppingOrders()
        {
            using (StalledServer server = new StalledServer())
            using (HKHokmaSocket socket = new HKHokmaSocket(8))
            {
                string closedReason = null;
                socket.Closed += delegate (string reason) { closedReason = reason; };
                Assert.True(socket.Connect(server.Port, 3000, new AcceptConnections(), null));

                string big = new string('x', 512 * 1024);
                int accepted = 0;
                bool refused = false;
                Stopwatch w = Stopwatch.StartNew();
                for (int i = 0; i < 400 && w.ElapsedMilliseconds < 4000; i++)
                {
                    if (socket.Send(big)) accepted++;
                    else { refused = true; break; }
                }
                Assert.True(refused, "the queue never filled");
                Assert.True(accepted >= 8, "accepted " + accepted);
                Assert.Equal("overflow", closedReason);
                Assert.False(socket.IsOpen);
                Assert.False(socket.Send("after the close"));
            }
        }

        [Fact]
        public void HeartbeatOnAStalledSocketReturnsAtOnce()
        {
            using (StalledServer server = new StalledServer())
            using (HKHokmaSocket socket = new HKHokmaSocket(4))
            {
                Assert.True(socket.Connect(server.Port, 3000, new AcceptConnections(), null));
                string big = new string('x', 512 * 1024);
                for (int i = 0; i < 3 && socket.IsOpen; i++) socket.Send(big);
                Stopwatch w = Stopwatch.StartNew();
                for (int i = 0; i < 50; i++) socket.SendHeartbeat("{}");
                Assert.True(w.ElapsedMilliseconds < 500, "heartbeat blocked " + w.ElapsedMilliseconds + " ms");
            }
        }
    }
}
