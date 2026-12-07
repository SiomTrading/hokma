using System;
using System.Collections.Generic;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKTransport
{
    public enum HKEnqueueResult
    {
        Accepted,
        /// <summary>The queue is full. The message was NOT added and no later message will be: the connection must be closed.</summary>
        Overflow,
        /// <summary>The queue was completed (the socket is closing).</summary>
        Completed
    }

    /// <summary>
    /// Bounded FIFO of the messages that must reach Hokma (orders, executions, accounts, positions, acks, rejects). It never drops
    /// one: a full queue reports Overflow and refuses everything after it, so what was accepted before is exactly what a writer drains,
    /// in order. Only heartbeats may be refused when full, because a lost heartbeat costs nothing and must never block the caller.
    /// Quotes do not live here (they are merged per instrument in the session).
    /// </summary>
    public sealed class HKOutboundQueue
    {
        private readonly object gate = new object();
        private readonly Queue<string> items = new Queue<string>();
        private readonly int capacity;
        private bool completed;
        private bool overflowed;

        public HKOutboundQueue(int capacity)
        {
            if (capacity < 1) throw new ArgumentOutOfRangeException("capacity");
            this.capacity = capacity;
        }

        public int Capacity { get { return capacity; } }

        public int Count
        {
            get { lock (gate) { return items.Count; } }
        }

        public bool Overflowed
        {
            get { lock (gate) { return overflowed; } }
        }

        /// <summary>Adds a message that must never be lost. Never blocks.</summary>
        public HKEnqueueResult Enqueue(string text)
        {
            lock (gate)
            {
                if (completed) return HKEnqueueResult.Completed;
                if (overflowed) return HKEnqueueResult.Overflow;
                if (items.Count >= capacity)
                {
                    overflowed = true;
                    return HKEnqueueResult.Overflow;
                }
                items.Enqueue(text);
                return HKEnqueueResult.Accepted;
            }
        }

        /// <summary>Adds a heartbeat. False (and nothing added, nothing marked) when the queue is full or closed. Never blocks.</summary>
        public bool TryEnqueueDroppable(string text)
        {
            lock (gate)
            {
                if (completed || overflowed || items.Count >= capacity) return false;
                items.Enqueue(text);
                return true;
            }
        }

        public bool TryDequeue(out string text)
        {
            lock (gate)
            {
                if (completed || items.Count == 0) { text = null; return false; }
                text = items.Dequeue();
                return true;
            }
        }

        public void Complete()
        {
            lock (gate)
            {
                completed = true;
                items.Clear();
            }
        }
    }
}
