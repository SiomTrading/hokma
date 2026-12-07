#region Using declarations
using System;
using System.Collections.Generic;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
#endregion

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKMarket
{
    /// <summary>
    /// Pushes the prices of the instruments Hokma subscribed to, on every change (event driven, never polled).
    /// This file only compiles inside NinjaTrader 8.
    /// </summary>
    public sealed class HKQuoteFeed : IDisposable
    {
        private sealed class Sub
        {
            public string Name;
            public Instrument Instrument;
            public EventHandler<MarketDataEventArgs> Handler;
            public double? Bid, Ask, Last, BidSize, AskSize;
        }

        private readonly object gate = new object();
        private readonly Dictionary<string, Sub> subs = new Dictionary<string, Sub>(StringComparer.Ordinal);
        private readonly Action<string, string> push;

        /// <summary>push(type, bodyJson) sends a message to Hokma when the session is ready.</summary>
        public HKQuoteFeed(Action<string, string> push)
        {
            this.push = push;
        }

        /// <summary>Starts listening to the instruments. Returns the names NinjaTrader does not know.</summary>
        public IList<string> Subscribe(IList<string> names)
        {
            List<string> unknown = new List<string>();
            foreach (string name in names)
            {
                lock (gate)
                {
                    if (subs.ContainsKey(name)) continue;
                }
                Instrument instrument = Instrument.GetInstrument(name);
                if (instrument == null)
                {
                    unknown.Add(name);
                    continue;
                }
                Sub sub = new Sub { Name = name, Instrument = instrument };
                sub.Handler = delegate (object sender, MarketDataEventArgs e) { OnMarketData(sub, e); };
                lock (gate)
                {
                    subs[name] = sub;
                }
                instrument.MarketDataUpdate += sub.Handler;
            }
            return unknown;
        }

        public void Unsubscribe(IList<string> names)
        {
            foreach (string name in names)
            {
                Sub sub;
                lock (gate)
                {
                    if (!subs.TryGetValue(name, out sub)) continue;
                    subs.Remove(name);
                }
                sub.Instrument.MarketDataUpdate -= sub.Handler;
            }
        }

        /// <summary>Names of the instruments in use.</summary>
        public IList<string> Subscribed()
        {
            lock (gate)
            {
                return new List<string>(subs.Keys);
            }
        }

        /// <summary>Last traded price seen for an instrument, or null.</summary>
        public double? LastPrice(string instrumentName)
        {
            lock (gate)
            {
                Sub sub;
                return subs.TryGetValue(instrumentName, out sub) ? sub.Last : null;
            }
        }

        /// <summary>Sends the latest known quote of every subscribed instrument (used by the snapshot).</summary>
        public void SendAll()
        {
            List<HKWireQuote> items = new List<HKWireQuote>();
            lock (gate)
            {
                foreach (Sub s in subs.Values)
                    if (s.Bid.HasValue || s.Ask.HasValue || s.Last.HasValue) items.Add(Build(s, NowMs()));
            }
            foreach (HKWireQuote q in items) push(HKMsgType.Quote, HKJson.Serialize(q.ToJson()));
        }

        private void OnMarketData(Sub sub, MarketDataEventArgs e)
        {
            HKWireQuote q;
            lock (gate)
            {
                switch (e.MarketDataType)
                {
                    case MarketDataType.Ask:
                        sub.Ask = e.Price;
                        sub.AskSize = (double)e.Volume;
                        break;
                    case MarketDataType.Bid:
                        sub.Bid = e.Price;
                        sub.BidSize = (double)e.Volume;
                        break;
                    case MarketDataType.Last:
                        sub.Last = e.Price;
                        break;
                    default:
                        return;
                }
                q = Build(sub, ToMs(e.Time));
            }
            push(HKMsgType.Quote, HKJson.Serialize(q.ToJson()));
        }

        private static HKWireQuote Build(Sub s, long ts)
        {
            return new HKWireQuote { Instrument = s.Name, Bid = s.Bid, Ask = s.Ask, Last = s.Last, BidSize = s.BidSize, AskSize = s.AskSize, Ts = ts };
        }

        internal static long ToMs(DateTime time)
        {
            DateTime t = time.Kind == DateTimeKind.Unspecified ? DateTime.SpecifyKind(time, DateTimeKind.Local) : time;
            return new DateTimeOffset(t).ToUnixTimeMilliseconds();
        }

        internal static long NowMs()
        {
            return DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        }

        public void Dispose()
        {
            List<Sub> all;
            lock (gate)
            {
                all = new List<Sub>(subs.Values);
                subs.Clear();
            }
            foreach (Sub s in all)
            {
                try { s.Instrument.MarketDataUpdate -= s.Handler; } catch (Exception) { }
            }
        }
    }
}
