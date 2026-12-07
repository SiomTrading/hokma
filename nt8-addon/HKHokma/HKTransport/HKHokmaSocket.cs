using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport
{
    /// <summary>
    /// WebSocket client to Hokma on this PC (127.0.0.1 only). The AddOn owns the TCP socket, so it knows its own ephemeral port and
    /// can prove WHO is on the other end of THIS exact connection before a single byte is sent (no hello, not even the HTTP upgrade).
    /// Outgoing messages go through a bounded queue and one writer, so no caller ever waits for the network.
    /// The AddOn is always the client: nothing here listens on a port.
    /// </summary>
    public sealed class HKHokmaSocket : IDisposable
    {
        public const string Host = "127.0.0.1";
        public const string Endpoint = "/api/nt8/ws";
        public const int QueueCapacity = 512;
        public const string OverflowReason = "overflow";
        private const int MaxMessageBytes = 1024 * 1024;
        private const int MaxHeaderBytes = 8192;
        private const string AcceptGuid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

        private readonly HKOutboundQueue outgoing;
        private readonly AutoResetEvent wake = new AutoResetEvent(false);
        private readonly CancellationTokenSource cts = new CancellationTokenSource();
        private readonly object writeLock = new object();
        private TcpClient tcp;
        private Stream stream;
        private int closedRaised;
        private int disposed;
        private volatile bool open;

        public HKHokmaSocket() : this(QueueCapacity) { }

        public HKHokmaSocket(int queueCapacity)
        {
            outgoing = new HKOutboundQueue(queueCapacity);
        }

        /// <summary>
        /// Gives the writer the next merged quote, already signed, or null when none is waiting. Asked only when the operation queue
        /// is empty, so quotes never compete with orders, executions or accounts.
        /// </summary>
        public Func<string> QuoteSource { get; set; }

        /// <summary>Tells the writer that a quote is waiting in the QuoteSource.</summary>
        public void QuotesPending()
        {
            WakeWriter();
        }

        /// <summary>A complete text message arrived. Raised on the reader thread.</summary>
        public event Action<string> Received;

        /// <summary>The connection ended (once). The argument says why.</summary>
        public event Action<string> Closed;

        /// <summary>Why the last Connect refused to talk (peer check), or null.</summary>
        public string Rejection { get; private set; }

        public bool IsOpen
        {
            get { return open && disposed == 0; }
        }

        /// <summary>
        /// Opens the connection to Hokma on the given port. The peer check of THIS connection (my ephemeral port to the Hokma port)
        /// runs right after the TCP connect and before any byte goes out; if it fails the socket is closed having sent nothing.
        /// False when nobody answers, when the check fails or when the check cannot be made (it always fails closed).
        /// </summary>
        public bool Connect(int port, int timeoutMs, HKIPeerVerifier verifier, int? expectedPid)
        {
            if (port < 1 || port > 65535 || verifier == null) return false;
            TcpClient candidate = new TcpClient(AddressFamily.InterNetwork);
            try
            {
                candidate.NoDelay = true;
                IAsyncResult pending = candidate.BeginConnect(IPAddress.Loopback, port, null, null);
                if (!pending.AsyncWaitHandle.WaitOne(timeoutMs)) { candidate.Close(); return false; }
                candidate.EndConnect(pending);

                IPEndPoint local = (IPEndPoint)candidate.Client.LocalEndPoint;
                IPEndPoint remote = (IPEndPoint)candidate.Client.RemoteEndPoint;
                string reason;
                if (!verifier.VerifyConnection(local.Port, remote.Port, expectedPid, out reason))
                {
                    Rejection = reason ?? "peer_check_failed";
                    candidate.Close();
                    return false;
                }

                candidate.SendTimeout = 5000;
                candidate.ReceiveTimeout = 3000;
                Stream s = candidate.GetStream();
                Upgrade(s, port);
                candidate.ReceiveTimeout = 0;
                tcp = candidate;
                stream = s;
            }
            catch (Exception)
            {
                try { candidate.Close(); } catch (Exception) { }
                return false;
            }
            open = true;
            Task.Run(new Action(ReadLoop));
            Task.Run(new Action(WriteLoop));
            return true;
        }

        private static void Upgrade(Stream s, int port)
        {
            byte[] keyBytes = new byte[16];
            using (RandomNumberGenerator rng = RandomNumberGenerator.Create()) rng.GetBytes(keyBytes);
            string key = Convert.ToBase64String(keyBytes);
            string request = "GET " + Endpoint + " HTTP/1.1\r\nHost: " + Host + ":" + port + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
                             "Sec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n\r\n";
            byte[] bytes = Encoding.ASCII.GetBytes(request);
            s.Write(bytes, 0, bytes.Length);
            s.Flush();

            // read the answer one byte at a time so nothing that belongs to the first frame is swallowed
            StringBuilder head = new StringBuilder();
            byte[] one = new byte[1];
            while (head.Length < MaxHeaderBytes)
            {
                if (s.Read(one, 0, 1) != 1) throw new IOException("closed during upgrade");
                head.Append((char)one[0]);
                int n = head.Length;
                if (n >= 4 && head[n - 4] == '\r' && head[n - 3] == '\n' && head[n - 2] == '\r' && head[n - 1] == '\n') break;
            }
            string text = head.ToString();
            if (!text.EndsWith("\r\n\r\n", StringComparison.Ordinal)) throw new IOException("upgrade answer too long");
            string[] lines = text.Split(new[] { "\r\n" }, StringSplitOptions.None);
            string[] status = lines[0].Split(' ');
            if (status.Length < 2 || status[1] != "101") throw new IOException("upgrade refused");
            string expected;
            using (SHA1 sha = SHA1.Create()) expected = Convert.ToBase64String(sha.ComputeHash(Encoding.ASCII.GetBytes(key + AcceptGuid)));
            string accepted = null;
            for (int i = 1; i < lines.Length; i++)
            {
                int colon = lines[i].IndexOf(':');
                if (colon <= 0) continue;
                if (string.Equals(lines[i].Substring(0, colon).Trim(), "Sec-WebSocket-Accept", StringComparison.OrdinalIgnoreCase)) accepted = lines[i].Substring(colon + 1).Trim();
            }
            if (accepted != expected) throw new IOException("bad accept key");
        }

        /// <summary>
        /// Queues a message that must never be lost (orders, executions, accounts, positions, acks, rejects). It is never dropped:
        /// when the queue is full the connection is CLOSED with the reason "overflow" and false is returned. The normal retry then
        /// reconnects with a new handshake and Hokma asks for a snapshot. Never blocks.
        /// </summary>
        public bool Send(string text)
        {
            if (disposed != 0) return false;
            HKEnqueueResult result = outgoing.Enqueue(text);
            if (result == HKEnqueueResult.Accepted)
            {
                WakeWriter();
                return true;
            }
            if (result == HKEnqueueResult.Overflow) Close(OverflowReason);
            return false;
        }

        /// <summary>Queues a heartbeat. When the queue is full it is skipped (a lost heartbeat is harmless); it never blocks and never closes.</summary>
        public bool SendHeartbeat(string text)
        {
            if (disposed != 0) return false;
            if (!outgoing.TryEnqueueDroppable(text)) return false;
            WakeWriter();
            return true;
        }

        /// <summary>Messages waiting for the writer (for tests and the log).</summary>
        public int Pending { get { return outgoing.Count; } }

        private void WakeWriter()
        {
            try { wake.Set(); } catch (ObjectDisposedException) { }
        }

        public void Close(string reason)
        {
            RaiseClosed(reason);
            Dispose();
        }

        private void ReadLoop()
        {
            string reason = "closed";
            try
            {
                MemoryStream message = new MemoryStream();
                bool messageIsText = false;
                byte[] head = new byte[2];
                while (!cts.IsCancellationRequested)
                {
                    ReadExactly(head, 2);
                    bool fin = (head[0] & 0x80) != 0;
                    int opcode = head[0] & 0x0F;
                    if ((head[0] & 0x70) != 0) { reason = "bad_frame"; break; }
                    if ((head[1] & 0x80) != 0) { reason = "bad_frame"; break; }      // a server never masks
                    long length = head[1] & 0x7F;
                    if (length == 126) { byte[] b = new byte[2]; ReadExactly(b, 2); length = (b[0] << 8) | b[1]; }
                    else if (length == 127)
                    {
                        byte[] b = new byte[8]; ReadExactly(b, 8);
                        length = 0;
                        for (int i = 0; i < 8; i++) length = (length << 8) | b[i];
                        if (length < 0) { reason = "bad_frame"; break; }
                    }
                    bool control = opcode >= 8;
                    if (control && (!fin || length > 125)) { reason = "bad_frame"; break; }
                    if (length > MaxMessageBytes || message.Length + length > MaxMessageBytes) { reason = "message_too_large"; break; }
                    byte[] payload = new byte[length];
                    if (length > 0) ReadExactly(payload, (int)length);

                    if (opcode == 8) { reason = "peer_closed"; break; }
                    if (opcode == 9) { WriteFrame(0xA, payload); continue; }
                    if (opcode == 0xA) continue;
                    if (opcode == 1 || opcode == 2)
                    {
                        if (message.Length > 0) { reason = "bad_frame"; break; }
                        messageIsText = opcode == 1;
                    }
                    else if (opcode != 0) { reason = "bad_frame"; break; }
                    message.Write(payload, 0, payload.Length);
                    if (!fin) continue;
                    byte[] whole = message.ToArray();
                    message.SetLength(0);
                    if (!messageIsText) continue;
                    Action<string> handler = Received;
                    if (handler != null) handler(Encoding.UTF8.GetString(whole));
                }
            }
            catch (Exception ex)
            {
                reason = "read_error:" + ex.GetType().Name;
            }
            RaiseClosed(reason);
        }

        private void ReadExactly(byte[] buffer, int count)
        {
            int done = 0;
            while (done < count)
            {
                int n = stream.Read(buffer, done, count - done);
                if (n <= 0) throw new EndOfStreamException();
                done += n;
            }
        }

        private void WriteLoop()
        {
            try
            {
                while (!cts.IsCancellationRequested)
                {
                    string text;
                    if (outgoing.TryDequeue(out text))
                    {
                        WriteFrame(1, Encoding.UTF8.GetBytes(text));
                        continue;
                    }
                    // nothing of operations is waiting: only now may a merged quote go out
                    Func<string> source = QuoteSource;
                    string quote = source == null ? null : source();
                    if (quote != null)
                    {
                        WriteFrame(1, Encoding.UTF8.GetBytes(quote));
                        continue;
                    }
                    WaitHandle.WaitAny(new WaitHandle[] { wake, cts.Token.WaitHandle }, 250);
                }
            }
            catch (Exception ex)
            {
                if (!cts.IsCancellationRequested) RaiseClosed("write_error:" + ex.GetType().Name);
            }
        }

        /// <summary>One final, masked client frame (clients must mask).</summary>
        private void WriteFrame(int opcode, byte[] payload)
        {
            byte[] mask = new byte[4];
            using (RandomNumberGenerator rng = RandomNumberGenerator.Create()) rng.GetBytes(mask);
            int headerLength = payload.Length < 126 ? 2 : (payload.Length <= 0xFFFF ? 4 : 10);
            byte[] frame = new byte[headerLength + 4 + payload.Length];
            frame[0] = (byte)(0x80 | opcode);
            if (payload.Length < 126) frame[1] = (byte)(0x80 | payload.Length);
            else if (payload.Length <= 0xFFFF) { frame[1] = 0x80 | 126; frame[2] = (byte)(payload.Length >> 8); frame[3] = (byte)payload.Length; }
            else
            {
                frame[1] = 0x80 | 127;
                long len = payload.Length;
                for (int i = 0; i < 8; i++) frame[2 + i] = (byte)(len >> (8 * (7 - i)));
            }
            Buffer.BlockCopy(mask, 0, frame, headerLength, 4);
            for (int i = 0; i < payload.Length; i++) frame[headerLength + 4 + i] = (byte)(payload[i] ^ mask[i & 3]);
            lock (writeLock)
            {
                Stream s = stream;
                if (s == null) return;
                s.Write(frame, 0, frame.Length);
                s.Flush();
            }
        }

        private void RaiseClosed(string reason)
        {
            if (Interlocked.Exchange(ref closedRaised, 1) != 0) return;
            Action<string> handler = Closed;
            if (handler != null)
            {
                try { handler(reason); } catch (Exception) { }
            }
        }

        public void Dispose()
        {
            if (Interlocked.Exchange(ref disposed, 1) != 0) return;
            RaiseClosed("disposed");
            open = false;
            try { outgoing.Complete(); } catch (Exception) { }
            try { cts.Cancel(); } catch (Exception) { }
            TcpClient t = tcp;
            if (t != null)
            {
                try
                {
                    if (Monitor.TryEnter(writeLock, 100))
                    {
                        try { stream.Write(new byte[] { 0x88, 0x80, 0, 0, 0, 0 }, 0, 6); } catch (Exception) { }
                        finally { Monitor.Exit(writeLock); }
                    }
                }
                catch (Exception) { }
                try { t.Close(); } catch (Exception) { }
            }
        }
    }
}
