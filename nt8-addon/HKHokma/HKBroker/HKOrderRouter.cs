#region Using declarations
using System;
using System.Collections.Generic;
using NinjaTrader.Cbi;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
#endregion

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKBroker
{
    /// <summary>
    /// Runs Hokma's orders in NinjaTrader: create, submit, change, cancel, flatten, and the stop loss / take profit pair
    /// (OCO) that is placed when the entry order fills. This file only compiles inside NinjaTrader 8.
    /// </summary>
    public sealed class HKOrderRouter
    {
        private sealed class Protection
        {
            public Account Account;
            public Instrument Instrument;
            public OrderAction ExitAction;
            public TimeInForce Tif;
            public double? StopLoss;
            public double? TakeProfit;
            public string Tag;
        }

        private readonly object gate = new object();
        private readonly Dictionary<string, Protection> pending = new Dictionary<string, Protection>(StringComparer.Ordinal);

        public static Account FindAccount(string name)
        {
            lock (Account.All)
            {
                foreach (Account a in Account.All)
                    if (a.Name == name) return a;
            }
            return null;
        }

        private static Order FindOrder(Account account, string orderId)
        {
            lock (account.Orders)
            {
                foreach (Order o in account.Orders)
                    if (o.OrderId == orderId) return o;
            }
            return null;
        }

        public HKCommandOutcome Place(HKPlaceCommand c)
        {
            Account account = FindAccount(c.Account);
            if (account == null) return HKCommandOutcome.Rejected(HKRejectCode.UnknownAccount, "account not found");
            Instrument instrument = Instrument.GetInstrument(c.Instrument);
            if (instrument == null) return HKCommandOutcome.Rejected(HKRejectCode.UnknownInstrument, "instrument not found");
            try
            {
                OrderAction action = c.Side == "buy" ? OrderAction.Buy : OrderAction.Sell;
                OrderType type = ToOrderType(c.Type);
                TimeInForce tif = c.Tif == "gtc" ? TimeInForce.Gtc : TimeInForce.Day;
                string name = string.IsNullOrEmpty(c.ClientTag) ? "Hokma" : c.ClientTag;
                Order order = account.CreateOrder(instrument, action, type, OrderEntry.Manual, tif, c.Qty,
                    c.Limit.HasValue ? c.Limit.Value : 0, c.Stop.HasValue ? c.Stop.Value : 0, string.Empty, name, Core.Globals.MaxDate, null);
                if (c.StopLoss.HasValue || c.TakeProfit.HasValue)
                {
                    lock (gate)
                    {
                        pending[order.OrderId] = new Protection
                        {
                            Account = account,
                            Instrument = instrument,
                            ExitAction = action == OrderAction.Buy ? OrderAction.Sell : OrderAction.Buy,
                            Tif = tif == TimeInForce.Gtc ? TimeInForce.Gtc : TimeInForce.Day,
                            StopLoss = c.StopLoss,
                            TakeProfit = c.TakeProfit,
                            Tag = name
                        };
                    }
                }
                account.Submit(new[] { order });
                return HKCommandOutcome.Accepted(order.OrderId);
            }
            catch (Exception ex)
            {
                return HKCommandOutcome.Rejected(HKRejectCode.RejectedByBroker, ex.Message);
            }
        }

        public HKCommandOutcome Modify(HKModifyCommand c)
        {
            Account account = FindAccount(c.Account);
            if (account == null) return HKCommandOutcome.Rejected(HKRejectCode.UnknownAccount, "account not found");
            Order order = FindOrder(account, c.OrderId);
            if (order == null) return HKCommandOutcome.Rejected(HKRejectCode.BadOrder, "order not found");
            try
            {
                if (c.Qty.HasValue) order.QuantityChanged = c.Qty.Value;
                if (c.Limit.HasValue) order.LimitPriceChanged = c.Limit.Value;
                if (c.Stop.HasValue) order.StopPriceChanged = c.Stop.Value;
                account.Change(new[] { order });
                return HKCommandOutcome.Accepted(order.OrderId);
            }
            catch (Exception ex)
            {
                return HKCommandOutcome.Rejected(HKRejectCode.RejectedByBroker, ex.Message);
            }
        }

        public HKCommandOutcome Cancel(HKCancelCommand c)
        {
            Account account = FindAccount(c.Account);
            if (account == null) return HKCommandOutcome.Rejected(HKRejectCode.UnknownAccount, "account not found");
            Order order = FindOrder(account, c.OrderId);
            if (order == null) return HKCommandOutcome.Rejected(HKRejectCode.BadOrder, "order not found");
            try
            {
                lock (gate) { pending.Remove(order.OrderId); }
                account.Cancel(new[] { order });
                return HKCommandOutcome.Accepted(order.OrderId);
            }
            catch (Exception ex)
            {
                return HKCommandOutcome.Rejected(HKRejectCode.RejectedByBroker, ex.Message);
            }
        }

        /// <summary>Closes the positions and cancels the working orders of one instrument, or of the whole account.</summary>
        public HKCommandOutcome Flatten(HKFlattenCommand c)
        {
            Account account = FindAccount(c.Account);
            if (account == null) return HKCommandOutcome.Rejected(HKRejectCode.UnknownAccount, "account not found");
            try
            {
                List<Instrument> instruments = new List<Instrument>();
                if (c.Instrument != null)
                {
                    Instrument one = Instrument.GetInstrument(c.Instrument);
                    if (one == null) return HKCommandOutcome.Rejected(HKRejectCode.UnknownInstrument, "instrument not found");
                    instruments.Add(one);
                }
                else
                {
                    lock (account.Positions)
                    {
                        foreach (Position p in account.Positions)
                            if (p.MarketPosition != MarketPosition.Flat) AddOnce(instruments, p.Instrument);
                    }
                    lock (account.Orders)
                    {
                        foreach (Order o in account.Orders)
                            if (IsWorking(o.OrderState)) AddOnce(instruments, o.Instrument);
                    }
                }
                lock (gate)
                {
                    List<string> drop = new List<string>();
                    foreach (KeyValuePair<string, Protection> kv in pending)
                        if (kv.Value.Account == account && (c.Instrument == null || kv.Value.Instrument.FullName == c.Instrument)) drop.Add(kv.Key);
                    foreach (string id in drop) pending.Remove(id);
                }
                if (instruments.Count > 0) account.Flatten(instruments);
                return HKCommandOutcome.Accepted(null);
            }
            catch (Exception ex)
            {
                return HKCommandOutcome.Rejected(HKRejectCode.RejectedByBroker, ex.Message);
            }
        }

        /// <summary>Called for every order event. When an entry order that carries protection is filled, places the OCO exit pair.</summary>
        public void OnOrderUpdate(Order order)
        {
            if (order == null) return;
            Protection p;
            lock (gate)
            {
                if (!pending.TryGetValue(order.OrderId, out p)) return;
                if (order.OrderState == OrderState.Cancelled || order.OrderState == OrderState.Rejected)
                {
                    pending.Remove(order.OrderId);
                    return;
                }
                if (order.OrderState != OrderState.Filled) return;
                pending.Remove(order.OrderId);
            }
            try
            {
                int quantity = order.Filled;
                string oco = p.StopLoss.HasValue && p.TakeProfit.HasValue ? Guid.NewGuid().ToString() : string.Empty;
                List<Order> exits = new List<Order>();
                if (p.StopLoss.HasValue)
                    exits.Add(p.Account.CreateOrder(p.Instrument, p.ExitAction, OrderType.StopMarket, OrderEntry.Manual, p.Tif, quantity, 0, p.StopLoss.Value, oco, p.Tag + "-sl", Core.Globals.MaxDate, null));
                if (p.TakeProfit.HasValue)
                    exits.Add(p.Account.CreateOrder(p.Instrument, p.ExitAction, OrderType.Limit, OrderEntry.Manual, p.Tif, quantity, p.TakeProfit.Value, 0, oco, p.Tag + "-tp", Core.Globals.MaxDate, null));
                if (exits.Count > 0) p.Account.Submit(exits);
            }
            catch (Exception ex)
            {
                NinjaTrader.Code.Output.Process("Hokma: no pude poner el stop o el objetivo: " + ex.Message, PrintTo.OutputTab1);
            }
        }

        private static void AddOnce(List<Instrument> list, Instrument instrument)
        {
            foreach (Instrument i in list)
                if (i.FullName == instrument.FullName) return;
            list.Add(instrument);
        }

        internal static bool IsWorking(OrderState s)
        {
            return s == OrderState.Accepted || s == OrderState.Working || s == OrderState.PartFilled || s == OrderState.Submitted
                || s == OrderState.TriggerPending || s == OrderState.ChangePending || s == OrderState.ChangeSubmitted;
        }

        private static OrderType ToOrderType(string type)
        {
            switch (type)
            {
                case "limit": return OrderType.Limit;
                case "stop": return OrderType.StopMarket;
                case "stop_limit": return OrderType.StopLimit;
                default: return OrderType.Market;
            }
        }
    }
}
