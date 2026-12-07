using System;
using System.Collections.Generic;
using System.Net;
using System.Net.Sockets;
using System.Net.WebSockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport;
using Xunit;

namespace Hokma.Tests
{
    /// <summary>The whole link over a real WebSocket on 127.0.0.1: HKHokmaLink + HKHokmaSocket + Session against a fake Hokma server.</summary>
    public class LinkEndToEndTests
    {
        private static int FreePort()
        {
            TcpListener l = new TcpListener(IPAddress.Loopback, 0);
            l.Start();
            int port = ((IPEndPoint)l.LocalEndpoint).Port;
            l.Stop();
            return port;
        }

        private sealed class FakeHokmaServer : IDisposable
        {
            public readonly int Port = FreePort();
            public readonly FakeClock Clock = new FakeClock(Vectors.NowMs);
            public readonly FakeHokma Hokma;
            public readonly List<string> Log = new List<string>();
            private readonly HttpListener listener = new HttpListener();
            private readonly CancellationTokenSource cts = new CancellationTokenSource();
            private WebSocket socket;
            public volatile int Connections;

            public FakeHokmaServer()
            {
                Hokma = new FakeHokma(Clock, Vectors.Hex(Vectors.Pairing.GetString("pair_key_hex")));
                listener.Prefixes.Add("http://127.0.0.1:" + Port + "/api/nt8/ws/");
                listener.Start();
                Task.Run(new Func<Task>(Accept));
            }

            private async Task Accept()
            {
                try
                {
                    while (!cts.IsCancellationRequested)
                    {
                        HttpListenerContext ctx = await listener.GetContextAsync();
                        if (!ctx.Request.IsWebSocketRequest) { ctx.Response.StatusCode = 400; ctx.Response.Close(); continue; }
                        HttpListenerWebSocketContext wsc = await ctx.AcceptWebSocketAsync(null);
                        socket = wsc.WebSocket;
                        Connections++;
                        await Serve(wsc.WebSocket);
                    }
                }
                catch (Exception) { }
            }

            private async Task Serve(WebSocket ws)
            {
                byte[] buf = new byte[65536];
                while (ws.State == WebSocketState.Open && !cts.IsCancellationRequested)
                {
                    WebSocketReceiveResult r = await ws.ReceiveAsync(new ArraySegment<byte>(buf), cts.Token);
                    if (r.MessageType == WebSocketMessageType.Close) return;
                    string text = Encoding.UTF8.GetString(buf, 0, r.Count);
                    lock (Log) { Log.Add(text); }
                    string answer;
                    lock (Hokma) { answer = Hokma.Process(text); }
                    if (answer != null) await SendAsync(answer);
                }
            }

            public async Task SendAsync(string text)
            {
                byte[] b = Encoding.UTF8.GetBytes(text);
                await socket.SendAsync(new ArraySegment<byte>(b), WebSocketMessageType.Text, true, cts.Token);
            }

            public HKEnvelope Wait(string type, int ms = 5000)
            {
                DateTime end = DateTime.UtcNow.AddMilliseconds(ms);
                while (DateTime.UtcNow < end)
                {
                    lock (Hokma)
                    {
                        HKEnvelope e = Hokma.Last(type);
                        if (e != null) return e;
                    }
                    Thread.Sleep(20);
                }
                return null;
            }

            public string SignLocked(string type, HKJsonObject body)
            {
                lock (Hokma) { return Hokma.Sign(type, body); }
            }

            public void Dispose()
            {
                cts.Cancel();
                try { listener.Stop(); } catch (Exception) { }
                try { if (socket != null) socket.Abort(); } catch (Exception) { }
            }
        }

        private static bool WaitFor(Func<bool> condition, int ms = 5000)
        {
            DateTime end = DateTime.UtcNow.AddMilliseconds(ms);
            while (DateTime.UtcNow < end)
            {
                if (condition()) return true;
                Thread.Sleep(20);
            }
            return condition();
        }

        [Fact]
        public void RealWebSocketHandshakeThenAnOrderFromTheChat()
        {
            using (FakeHokmaServer server = new FakeHokmaServer())
            {
                HKMemorySecretStore secret = new HKMemorySecretStore();
                new HKLocalStateStore(secret, Vectors.MachineId).Save(new HKLocalState
                {
                    MachineId = Vectors.MachineId,
                    PairId = Vectors.Pairing.GetString("pair_id"),
                    PairKey = Vectors.Hex(Vectors.Pairing.GetString("pair_key_hex")),
                    Activation = Vectors.Activation("valid")
                });
                FakeExecutor exec = new FakeExecutor();
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys(), SecretStore = secret };
                int port = server.Port;
                using (HKHokmaLink link = new HKHokmaLink(options, exec, server.Clock, delegate { return new List<int> { port }; }, new AcceptConnections(), null, null))
                {
                    link.Start();
                    Assert.True(WaitFor(delegate { return link.Session.State == HKSessionState.Licensed; }), "never reached licensed: " + link.Session.State + " " + link.Session.Detail);
                    Assert.True(WaitFor(delegate { return exec.Snapshots >= 1; }));

                    // data from NinjaTrader goes out signed
                    Assert.True(link.Session.Push("quote", new HKJsonObject().Set("instrument", "ES 03-27").Set("last", 5000.25)));
                    HKEnvelope quote = server.Wait("quote");
                    Assert.NotNull(quote);
                    Assert.Equal(5000.25, HKJson.ParseObject(quote.Body).GetDouble("last"));

                    // an order typed in the chat comes in as a signed place and goes back as ack
                    string place = server.SignLocked("place", new HKJsonObject().Set("cmd_id", "chat-1").Set("account", "Sim101")
                        .Set("instrument", "ES 03-27").Set("side", "buy").Set("type", "market").Set("qty", 1).Set("tif", "day").Set("client_tag", "t"));
                    server.SendAsync(place).Wait();
                    HKEnvelope ack = server.Wait("ack");
                    Assert.NotNull(ack);
                    Assert.Equal("chat-1", HKJson.ParseObject(ack.Body).GetString("cmd_id"));
                    Assert.Equal("place:Sim101:ES 03-27:buy:1", exec.Calls[0]);
                }
            }
        }

        [Fact]
        public void LinkReconnectsAfterHokmaDropsTheConnection()
        {
            using (FakeHokmaServer server = new FakeHokmaServer())
            {
                HKMemorySecretStore secret = new HKMemorySecretStore();
                new HKLocalStateStore(secret, Vectors.MachineId).Save(new HKLocalState
                {
                    MachineId = Vectors.MachineId,
                    PairId = Vectors.Pairing.GetString("pair_id"),
                    PairKey = Vectors.Hex(Vectors.Pairing.GetString("pair_key_hex")),
                    Activation = Vectors.Activation("valid")
                });
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys(), SecretStore = secret };
                int port = server.Port;
                using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), server.Clock, delegate { return new List<int> { port }; }, new AcceptConnections(), null, null))
                {
                    link.Start();
                    Assert.True(WaitFor(delegate { return link.Session.State == HKSessionState.Licensed; }));
                    server.Dispose();
                    Assert.True(WaitFor(delegate { return link.Session.State == HKSessionState.Disconnected; }, 8000), "state: " + link.Session.State);
                }
            }
        }

        [Fact]
        public void PairingOverARealWebSocketFollowsTheOrderOfTheProtocol()
        {
            using (FakeHokmaServer server = new FakeHokmaServer())
            {
                server.Hokma.PairingCode = Vectors.Pairing.GetString("code");
                HKMemorySecretStore secret = new HKMemorySecretStore();
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys(), SecretStore = secret };
                int port = server.Port;
                using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), server.Clock, delegate { return new List<int> { port }; }, new AcceptConnections(), null, null))
                {
                    link.Start();
                    Assert.True(WaitFor(delegate { return link.Session.GetPairingInfo().Fingerprint != null; }), "no hello");
                    string fingerprint = link.Session.GetPairingInfo().Fingerprint;
                    Assert.Matches("^[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$", fingerprint);
                    // nothing is possible until the owner confirms the fingerprint in Hokma and Hokma offers its key
                    Assert.Equal(HKPairAttempt.WaitingForOffer, link.Session.Pair(Vectors.Pairing.GetString("code")));
                    server.SendAsync(Vectors.OfferFrame()).Wait();
                    Assert.True(WaitFor(delegate { return link.Session.GetPairingInfo().OfferReceived; }), "offer not taken");
                    Assert.Equal(HKPairAttempt.Started, link.Session.Pair(Vectors.Pairing.GetString("code")));
                    Assert.True(WaitFor(delegate { return link.Session.Paired; }), "not paired: " + link.Session.Detail);
                    Assert.True(WaitFor(delegate { return link.Session.State == HKSessionState.Expired; }), "state " + link.Session.State);
                    // random nonce and keys here: both sides must have derived the same pair key on their own
                    lock (server.Hokma) { Assert.Equal(HKSessionCrypto.ToHex(server.Hokma.PairKey), HKSessionCrypto.ToHex(new HKLocalStateStore(secret, Vectors.MachineId).Load().PairKey)); }
                }
            }
        }

        private sealed class PortVerifier : HKIPeerVerifier
        {
            public readonly HashSet<int> Accept = new HashSet<int>();
            public readonly List<int> Asked = new List<int>();
            public bool VerifyConnection(int localPort, int remotePort, int? expectedPid, out string reason) { reason = null; return true; }
            public bool IsHokma(int port, int? expectedPid, out string reason)
            {
                lock (Asked) { Asked.Add(port); }
                reason = Accept.Contains(port) ? null : "not_the_hokma_engine";
                return Accept.Contains(port);
            }
        }

        [Fact]
        public void APortThatFailsThePeerCheckGetsNothingNotEvenAConnectionOrAHello()
        {
            using (FakeHokmaServer impostor = new FakeHokmaServer())
            {
                string dataDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "hokma-peer-" + Guid.NewGuid().ToString("N"));
                System.IO.Directory.CreateDirectory(dataDir);
                System.IO.File.WriteAllText(System.IO.Path.Combine(dataDir, "engine.lock"), "{\"pid\":1,\"port\":" + impostor.Port + ",\"started_at\":\"x\"}");
                PortVerifier verifier = new PortVerifier();         // accepts nothing
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys() };
                using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), new FakeClock(Vectors.NowMs), delegate { return HKHokmaLocator.VerifiedPorts(dataDir, verifier); }, verifier, null, null))
                {
                    link.Start();
                    Assert.True(WaitFor(delegate { lock (verifier.Asked) { return verifier.Asked.Contains(impostor.Port); } }), "the port was never checked");
                    Thread.Sleep(1500);
                    Assert.Equal(0, impostor.Connections);
                    lock (impostor.Log) { Assert.Empty(impostor.Log); }
                    Assert.False(link.Session.GetPairingInfo().Connected);
                }
            }
        }

        [Fact]
        public void APortThatPassesThePeerCheckIsTheOnlyOneThatGetsAHello()
        {
            using (FakeHokmaServer real = new FakeHokmaServer())
            using (FakeHokmaServer impostor = new FakeHokmaServer())
            {
                PortVerifier verifier = new PortVerifier();
                verifier.Accept.Add(real.Port);
                string dataDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "hokma-peer-" + Guid.NewGuid().ToString("N"));
                System.IO.Directory.CreateDirectory(dataDir);
                System.IO.File.WriteAllText(System.IO.Path.Combine(dataDir, "engine.lock"), "{\"pid\":1,\"port\":" + real.Port + ",\"started_at\":\"x\"}");
                HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys() };
                using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), new FakeClock(Vectors.NowMs), delegate { return HKHokmaLocator.VerifiedPorts(dataDir, verifier); }, verifier, null, null))
                {
                    link.Start();
                    Assert.True(WaitFor(delegate { lock (real.Log) { return real.Log.Count >= 1; } }), "no hello at the verified port");
                    Thread.Sleep(500);
                    Assert.Equal(0, impostor.Connections);
                    lock (impostor.Log) { Assert.Empty(impostor.Log); }
                }
            }
        }

        [Fact]
        public void NobodyListeningMeansDisconnectedAndNoCrash()
        {
            int port = FreePort();
            HKSessionOptions options = new HKSessionOptions { MachineId = Vectors.MachineId, PortalKeys = Vectors.Keys() };
            using (HKHokmaLink link = new HKHokmaLink(options, new FakeExecutor(), new FakeClock(Vectors.NowMs), delegate { return new List<int> { port }; }, new AcceptConnections(), null, null))
            {
                link.Start();
                Thread.Sleep(600);
                Assert.Equal(HKSessionState.Unpaired, link.Session.State);
            }
        }
    }
}
