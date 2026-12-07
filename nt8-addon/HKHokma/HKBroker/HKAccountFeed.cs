#region Using declarations
using System;
using System.Collections.Generic;
using System.Threading;
using NinjaTrader.Cbi;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
#endregion

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKBroker
{
    /// <summary>
    /// Pushes accounts, balances, positions, orders and executions to Hokma as NinjaTrader reports them.
    /// account_update goes out at most 4 times a second per account; a figure NinjaTrader does not give is left out.
    /// This file only compiles inside NinjaTrader 8.
    /// </summary>
    public sealed class HKAccountFeed : IDisposable
    {
        private const int MinUpdateGapMs = 250;

        private sealed class Hooked
        {
            public Account Account;
            public EventHandler<AccountItemEventArgs> OnItem;
            public EventHandler<PositionEventArgs> OnPosition;
            public EventHandler<OrderEventArgs> OnOrder;
            public EventHandler<ExecutionEventArgs> OnExecution;
            public long LastUpdateMs;
            public bool Dirty;
        }

        private readonly object gate = new object();
        private readonly Dictionary<string, Hooked> hooked = new Dictionary<string, Hooked>(StringComparer.Ordinal);
        private readonly Action<string, string> push;
        private readonly Action<Order> orderObserver;
        private readonly Func<string, double?> lastPrice;
        private Timer timer;
        private int ticks;
        private string accountsSignature = "";

        public HKAccountFeed(Action<string, string> push, Action<Order> orderObserver, Func<string, double?> lastPrice)
        {
            this.push = push;
            this.orderObserver = orderObserver;
            this.lastPrice = lastPrice;
        }

        public void Start()
        {
            Scan();
            timer = new Timer(delegate { Tick(); }, null, MinUpdateGapMs, MinUpdateGapMs);
        }

        /// <summary>Names of the accounts hooked right now (for the window).</summary>
        public IList<string> AccountNames()
        {
            lock (gate)
            {
                return new List<string>(hooked.Keys);
            }
        }

        /// <summary>
        /// Sends the COMPLETE state NinjaTrader shows right now, so Hokma can rebuild it after any reconnect: accounts, one account_update and
        /// one positions message per account, every order of the day (working ones and the finished ones, so none is guessed) and every
        /// execution of the day.
        /// </summary>
        public void SendSnapshot()
        {
            Scan();
            PushAccounts();
            List<Hooked> all;
            lock (gate) { all = new List<Hooked>(hooked.Values); }
            foreach (Hooked h in all)
            {
                SendAccountUpdate(h);
                PushPositions(h.Account);
                List<Order> orders = new List<Order>();
                lock (h.Account.Orders)
                {
                    foreach (Order o in h.Account.Orders)
                    {
                        // working orders first in the list below; finished ones follow so the state of each order is explicit
                        if (HKOrderRouter.IsWorking(o.OrderState)) orders.Insert(0, o);
                        else orders.Add(o);
                    }
                }
                foreach (Order o in orders) PushOrder(h.Account, o);
                List<Execution> executions = new List<Execution>();
                DateTime today = DateTime.Now.Date;
                lock (h.Account.Executions)
                {
                    foreach (Execution e in h.Account.Executions)
                        if (e.Time.Date == today) executions.Add(e);
                }
                foreach (Execution e in executions) PushExecution(h.Account, e);
            }
        }

        // ------------------------------------------------------------ discovery

        private void Tick()
        {
            try
            {
                ticks++;
                if (ticks % 8 == 0) Scan();
                List<Hooked> due = new List<Hooked>();
                long now = QuoteNow();
                lock (gate)
                {
                    foreach (Hooked h in hooked.Values)
                        if (h.Dirty && now - h.LastUpdateMs >= MinUpdateGapMs) due.Add(h);
                }
                foreach (Hooked h in due) SendAccountUpdate(h);
            }
            catch (Exception ex)
            {
                NinjaTrader.Code.Output.Process("Hokma: error leyendo cuentas: " + ex.Message, PrintTo.OutputTab1);
            }
        }

        private void Scan()
        {
            List<Account> all;
            lock (Account.All) { all = new List<Account>(Account.All); }
            bool changed = false;
            foreach (Account a in all)
            {
                lock (gate)
                {
                    if (hooked.ContainsKey(a.Name)) continue;
                }
                Hook(a);
                changed = true;
            }
            List<string> gone = new List<string>();
            lock (gate)
            {
                foreach (string name in hooked.Keys)
                {
                    bool present = false;
                    foreach (Account a in all) if (a.Name == name) { present = true; break; }
                    if (!present) gone.Add(name);
                }
            }
            foreach (string name in gone) { Unhook(name); changed = true; }

            string signature = Signature(all);
            if (changed || signature != accountsSignature)
            {
                accountsSignature = signature;
                PushAccounts();
            }
        }

        private static string Signature(List<Account> all)
        {
            System.Text.StringBuilder sb = new System.Text.StringBuilder();
            foreach (Account a in all) sb.Append(a.Name).Append('|').Append(ConnectionStatusOf(a)).Append(';');
            return sb.ToString();
        }

        private void Hook(Account a)
        {
            Hooked h = new Hooked { Account = a };
            h.OnItem = delegate (object s, AccountItemEventArgs e) { OnAccountItem(h); };
            h.OnPosition = delegate (object s, PositionEventArgs e) { PushPositions(a); OnAccountItem(h); };
            h.OnOrder = delegate (object s, OrderEventArgs e) { OnOrderEvent(a, e.Order); };
            h.OnExecution = delegate (object s, ExecutionEventArgs e) { OnExecutionEvent(a, e.Execution); };
            lock (gate) { hooked[a.Name] = h; }
            a.AccountItemUpdate += h.OnItem;
            a.PositionUpdate += h.OnPosition;
            a.OrderUpdate += h.OnOrder;
            a.ExecutionUpdate += h.OnExecution;
        }

        private void Unhook(string name)
        {
            Hooked h;
            lock (gate)
            {
                if (!hooked.TryGetValue(name, out h)) return;
                hooked.Remove(name);
            }
            try
            {
                h.Account.AccountItemUpdate -= h.OnItem;
                h.Account.PositionUpdate -= h.OnPosition;
                h.Account.OrderUpdate -= h.OnOrder;
                h.Account.ExecutionUpdate -= h.OnExecution;
            }
            catch (Exception) { }
        }

        // ------------------------------------------------------------ pushes

        private void PushAccounts()
        {
            List<HKWireAccount> list = new List<HKWireAccount>();
            List<Account> all;
            lock (Account.All) { all = new List<Account>(Account.All); }
            foreach (Account a in all)
            {
                HKWireAccount info = new HKWireAccount { Name = a.Name, Currency = "USD" };
                info.Connection = ConnectionNameOf(a);
                info.Status = ConnectionStatusOf(a);
                list.Add(info);
            }
            push(HKMsgType.Accounts, HKWireAccount.ListToBody(list));
        }

        private void OnAccountItem(Hooked h)
        {
            long now = QuoteNow();
            bool sendNow = false;
            lock (gate)
            {
                if (now - h.LastUpdateMs >= MinUpdateGapMs) sendNow = true;
                else h.Dirty = true;
            }
            if (sendNow) SendAccountUpdate(h);
        }

        private void SendAccountUpdate(Hooked h)
        {
            lock (gate)
            {
                h.LastUpdateMs = QuoteNow();
                h.Dirty = false;
            }
            Account a = h.Account;
            HKWireAccountUpdate d = new HKWireAccountUpdate
            {
                Account = a.Name,
                NetLiq = Item(a, AccountItem.NetLiquidation),
                Cash = Item(a, AccountItem.CashValue),
                RealizedPl = Item(a, AccountItem.RealizedProfitLoss),
                UnrealizedPl = Item(a, AccountItem.UnrealizedProfitLoss),
                BuyingPower = Item(a, AccountItem.BuyingPower),
                Ts = QuoteNow()
            };
            push(HKMsgType.AccountUpdate, HKJson.Serialize(d.ToJson()));
        }

        private void PushPositions(Account a)
        {
            HKWirePositions data = new HKWirePositions { Account = a.Name };
            lock (a.Positions)
            {
                foreach (Position p in a.Positions)
                {
                    if (p.MarketPosition == MarketPosition.Flat) continue;
                    HKWirePosition item = new HKWirePosition
                    {
                        Instrument = p.Instrument.FullName,
                        QtySigned = p.MarketPosition == MarketPosition.Short ? -p.Quantity : p.Quantity,
                        AvgPrice = p.AveragePrice
                    };
                    double? price = lastPrice == null ? null : lastPrice(item.Instrument);
                    if (price.HasValue)
                    {
                        try { item.OpenPl = p.GetUnrealizedProfitLoss(PerformanceUnit.Currency, price.Value); } catch (Exception) { }
                    }
                    data.Items.Add(item);
                }
            }
            push(HKMsgType.Positions, HKJson.Serialize(data.ToJson()));
        }

        private void OnOrderEvent(Account a, Order order)
        {
            if (order == null) return;
            PushOrder(a, order);
            if (orderObserver != null) orderObserver(order);
        }

        private void PushOrder(Account a, Order o)
        {
            HKWireOrder d = new HKWireOrder
            {
                Account = a.Name,
                OrderId = o.OrderId,
                ClientTag = o.Name,
                Instrument = o.Instrument.FullName,
                Side = SideOf(o.OrderAction),
                Type = TypeOf(o.OrderType),
                Qty = o.Quantity,
                Filled = o.Filled,
                AvgPrice = o.AverageFillPrice > 0 ? (double?)o.AverageFillPrice : null,
                Limit = o.LimitPrice > 0 ? (double?)o.LimitPrice : null,
                Stop = o.StopPrice > 0 ? (double?)o.StopPrice : null,
                Tif = o.TimeInForce == TimeInForce.Gtc ? "gtc" : "day",
                State = StateOf(o.OrderState)
            };
            push(HKMsgType.Order, HKJson.Serialize(d.ToJson()));
        }

        private void OnExecutionEvent(Account a, Execution ex)
        {
            if (ex == null) return;
            PushExecution(a, ex);
        }

        private void PushExecution(Account a, Execution ex)
        {
            string side = null;
            if (ex.Order != null) side = SideOf(ex.Order.OrderAction);
            HKWireExecution d = new HKWireExecution
            {
                Account = a.Name,
                ExecId = ex.ExecutionId,
                OrderId = ex.Order == null ? null : ex.Order.OrderId,
                Instrument = ex.Instrument.FullName,
                Side = side,
                Qty = ex.Quantity,
                Price = ex.Price,
                Time = HKMarket.HKQuoteFeed.ToMs(ex.Time)
            };
            push(HKMsgType.Execution, HKJson.Serialize(d.ToJson()));
        }

        // ------------------------------------------------------------ helpers

        private static double? Item(Account a, AccountItem item)
        {
            try
            {
                double v = a.Get(item, Currency.UsDollar);
                if (double.IsNaN(v) || double.IsInfinity(v) || v == double.MaxValue || v == double.MinValue) return null;
                return v;
            }
            catch (Exception)
            {
                return null;
            }
        }

        private static string ConnectionNameOf(Account a)
        {
            try { return a.Connection == null ? null : a.Connection.Options.Name; }
            catch (Exception) { return null; }
        }

        private static string ConnectionStatusOf(Account a)
        {
            try { return a.Connection == null ? "none" : a.Connection.Status.ToString(); }
            catch (Exception) { return "unknown"; }
        }

        private static string SideOf(OrderAction action)
        {
            return action == OrderAction.Buy || action == OrderAction.BuyToCover ? "buy" : "sell";
        }

        private static string TypeOf(OrderType type)
        {
            switch (type)
            {
                case OrderType.Limit: return "limit";
                case OrderType.StopMarket: return "stop";
                case OrderType.StopLimit: return "stop_limit";
                case OrderType.Market: return "market";
                default: return "limit";
            }
        }

        private static string StateOf(OrderState state)
        {
            switch (state)
            {
                case OrderState.Accepted: return "accepted";
                case OrderState.Working:
                case OrderState.ChangePending:
                case OrderState.CancelPending:
                case OrderState.CancelSubmitted:
                case OrderState.TriggerPending: return "working";
                case OrderState.PartFilled: return "partfilled";
                case OrderState.Filled: return "filled";
                case OrderState.Cancelled: return "cancelled";
                case OrderState.Rejected: return "rejected";
                default: return "submitted";
            }
        }

        private static long QuoteNow()
        {
            return HKMarket.HKQuoteFeed.NowMs();
        }

        public void Dispose()
        {
            Timer t = timer;
            timer = null;
            if (t != null) t.Dispose();
            List<string> names;
            lock (gate) { names = new List<string>(hooked.Keys); }
            foreach (string n in names) Unhook(n);
        }
    }
}
