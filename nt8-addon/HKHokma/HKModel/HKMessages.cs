using System;
using System.Collections.Generic;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel
{
    /// <summary>Message type names of the wire contract (PROTOCOL.md).</summary>
    public static class HKMsgType
    {
        public const string Hello = "hello";
        public const string Auth = "auth";
        public const string AuthOk = "auth_ok";
        public const string AuthFail = "auth_fail";
        public const string Ready = "ready";
        public const string Heartbeat = "heartbeat";
        public const string PairBegin = "pair_begin";
        public const string PairOffer = "pair_offer";
        public const string PairBusy = "pair_busy";
        public const string PairOk = "pair_ok";
        public const string PairFail = "pair_fail";
        public const string Activation = "activation";
        public const string Revoke = "revoke";
        public const string Snapshot = "snapshot";
        public const string Subscribe = "subscribe";
        public const string Unsubscribe = "unsubscribe";
        public const string Place = "place";
        public const string Modify = "modify";
        public const string Cancel = "cancel";
        public const string Flatten = "flatten";
        public const string Ack = "ack";
        public const string Reject = "reject";
        public const string Accounts = "accounts";
        public const string AccountUpdate = "account_update";
        public const string Positions = "positions";
        public const string Order = "order";
        public const string Execution = "execution";
        public const string Quote = "quote";
    }

    /// <summary>Reject codes of the wire contract.</summary>
    public static class HKRejectCode
    {
        public const string LicenseExpired = "license_expired";
        public const string UnknownAccount = "unknown_account";
        public const string UnknownInstrument = "unknown_instrument";
        public const string BadOrder = "bad_order";
        public const string RejectedByBroker = "rejected_by_broker";
        public const string NotReady = "not_ready";
        public const string ActivationRefused = "activation_refused";
    }

    /// <summary>Result of running a command: accepted (with the NinjaTrader order id when there is one) or rejected with a code.</summary>
    public sealed class HKCommandOutcome
    {
        public bool Ok;
        public string OrderId;
        public string Code;
        public string Detail;

        public static HKCommandOutcome Accepted(string orderId)
        {
            return new HKCommandOutcome { Ok = true, OrderId = orderId };
        }

        public static HKCommandOutcome Rejected(string code, string detail)
        {
            return new HKCommandOutcome { Ok = false, Code = code, Detail = detail };
        }
    }

    // ------------------------------------------------------------------ commands (Hokma -> AddOn)

    public sealed class HKPlaceCommand
    {
        public string CmdId;
        public string Account;
        public string Instrument;
        public string Side;      // buy | sell
        public string Type;      // market | limit | stop | stop_limit
        public int Qty;
        public double? Limit;
        public double? Stop;
        public string Tif;       // day | gtc
        public double? StopLoss;
        public double? TakeProfit;
        public string ClientTag;

        /// <summary>Reads and validates a place body. Returns null and a detail when the order is malformed (reject bad_order).</summary>
        public static HKPlaceCommand Parse(HKJsonObject b, out string error)
        {
            error = null;
            HKPlaceCommand c = new HKPlaceCommand();
            c.CmdId = b.GetString("cmd_id") ?? "";
            c.Account = b.GetString("account");
            c.Instrument = b.GetString("instrument");
            c.Side = b.GetString("side");
            c.Type = b.GetString("type");
            c.Tif = b.GetString("tif") ?? "day";
            c.ClientTag = b.GetString("client_tag") ?? "";
            c.Limit = b.GetDouble("limit");
            c.Stop = b.GetDouble("stop");
            c.StopLoss = b.GetDouble("stop_loss");
            c.TakeProfit = b.GetDouble("take_profit");
            double? q = b.GetDouble("qty");
            if (string.IsNullOrEmpty(c.Account)) { error = "account missing"; return null; }
            if (string.IsNullOrEmpty(c.Instrument)) { error = "instrument missing"; return null; }
            if (c.Side != "buy" && c.Side != "sell") { error = "side must be buy or sell"; return null; }
            if (c.Type != "market" && c.Type != "limit" && c.Type != "stop" && c.Type != "stop_limit") { error = "unknown type"; return null; }
            if (c.Tif != "day" && c.Tif != "gtc") { error = "tif must be day or gtc"; return null; }
            if (!q.HasValue || q.Value < 1 || q.Value != Math.Floor(q.Value) || q.Value > 1000000) { error = "qty must be a whole number >= 1"; return null; }
            c.Qty = (int)q.Value;
            if ((c.Type == "limit" || c.Type == "stop_limit") && !(c.Limit.HasValue && c.Limit.Value > 0)) { error = "limit price required"; return null; }
            if ((c.Type == "stop" || c.Type == "stop_limit") && !(c.Stop.HasValue && c.Stop.Value > 0)) { error = "stop price required"; return null; }
            if (c.StopLoss.HasValue && c.StopLoss.Value <= 0) { error = "stop_loss must be positive"; return null; }
            if (c.TakeProfit.HasValue && c.TakeProfit.Value <= 0) { error = "take_profit must be positive"; return null; }
            return c;
        }
    }

    public sealed class HKModifyCommand
    {
        public string CmdId;
        public string Account;
        public string OrderId;
        public int? Qty;
        public double? Limit;
        public double? Stop;

        public static HKModifyCommand Parse(HKJsonObject b, out string error)
        {
            error = null;
            HKModifyCommand c = new HKModifyCommand();
            c.CmdId = b.GetString("cmd_id") ?? "";
            c.Account = b.GetString("account");
            c.OrderId = b.GetString("order_id");
            c.Limit = b.GetDouble("limit");
            c.Stop = b.GetDouble("stop");
            double? q = b.GetDouble("qty");
            if (string.IsNullOrEmpty(c.Account)) { error = "account missing"; return null; }
            if (string.IsNullOrEmpty(c.OrderId)) { error = "order_id missing"; return null; }
            if (q.HasValue)
            {
                if (q.Value < 1 || q.Value != Math.Floor(q.Value) || q.Value > 1000000) { error = "qty must be a whole number >= 1"; return null; }
                c.Qty = (int)q.Value;
            }
            if (c.Limit.HasValue && c.Limit.Value <= 0) { error = "limit must be positive"; return null; }
            if (c.Stop.HasValue && c.Stop.Value <= 0) { error = "stop must be positive"; return null; }
            if (!c.Qty.HasValue && !c.Limit.HasValue && !c.Stop.HasValue) { error = "nothing to change"; return null; }
            return c;
        }
    }

    public sealed class HKCancelCommand
    {
        public string CmdId;
        public string Account;
        public string OrderId;

        public static HKCancelCommand Parse(HKJsonObject b, out string error)
        {
            error = null;
            HKCancelCommand c = new HKCancelCommand();
            c.CmdId = b.GetString("cmd_id") ?? "";
            c.Account = b.GetString("account");
            c.OrderId = b.GetString("order_id");
            if (string.IsNullOrEmpty(c.Account)) { error = "account missing"; return null; }
            if (string.IsNullOrEmpty(c.OrderId)) { error = "order_id missing"; return null; }
            return c;
        }
    }

    public sealed class HKFlattenCommand
    {
        public string CmdId;
        public string Account;
        public string Instrument;   // null = the whole account

        public static HKFlattenCommand Parse(HKJsonObject b, out string error)
        {
            error = null;
            HKFlattenCommand c = new HKFlattenCommand();
            c.CmdId = b.GetString("cmd_id") ?? "";
            c.Account = b.GetString("account");
            c.Instrument = b.GetString("instrument");
            if (string.IsNullOrEmpty(c.Account)) { error = "account missing"; return null; }
            if (c.Instrument == "") c.Instrument = null;
            return c;
        }
    }

    // ------------------------------------------------------------------ data (AddOn -> Hokma)

    public sealed class HKWireAccount
    {
        public string Name;
        public string Connection;
        public string Status;
        public string Currency;

        public HKJsonObject ToJson()
        {
            return new HKJsonObject().Set("name", Name).SetIf("connection", Connection).SetIf("status", Status).SetIf("currency", Currency);
        }

        /// <summary>Body of the accounts message: an array of accounts.</summary>
        public static string ListToBody(IEnumerable<HKWireAccount> list)
        {
            List<object> items = new List<object>();
            foreach (HKWireAccount a in list) items.Add(a.ToJson());
            return HKJson.Serialize(items);
        }
    }

    public sealed class HKWireAccountUpdate
    {
        public string Account;
        public double? NetLiq;
        public double? Cash;
        public double? RealizedPl;
        public double? UnrealizedPl;
        public double? BuyingPower;
        public long Ts;

        public HKJsonObject ToJson()
        {
            return new HKJsonObject().Set("account", Account)
                .SetIf("net_liq", NetLiq).SetIf("cash", Cash).SetIf("realized_pl", RealizedPl)
                .SetIf("unrealized_pl", UnrealizedPl).SetIf("buying_power", BuyingPower).Set("ts", Ts);
        }
    }

    public sealed class HKWirePosition
    {
        public string Instrument;
        public double QtySigned;
        public double? AvgPrice;
        public double? OpenPl;

        public HKJsonObject ToJson()
        {
            return new HKJsonObject().Set("instrument", Instrument).Set("qty_signed", QtySigned).SetIf("avg_price", AvgPrice).SetIf("open_pl", OpenPl);
        }
    }

    public sealed class HKWirePositions
    {
        public string Account;
        public List<HKWirePosition> Items = new List<HKWirePosition>();

        public HKJsonObject ToJson()
        {
            List<object> arr = new List<object>();
            foreach (HKWirePosition p in Items) arr.Add(p.ToJson());
            return new HKJsonObject().Set("account", Account).Set("items", arr);
        }
    }

    public sealed class HKWireOrder
    {
        public string Account;
        public string OrderId;
        public string ClientTag;
        public string Instrument;
        public string Side;
        public string Type;
        public double Qty;
        public double Filled;
        public double? AvgPrice;
        public double? Limit;
        public double? Stop;
        public string Tif;
        public string State;

        public HKJsonObject ToJson()
        {
            return new HKJsonObject().Set("account", Account).Set("order_id", OrderId).SetIf("client_tag", ClientTag)
                .Set("instrument", Instrument).SetIf("side", Side).SetIf("type", Type).Set("qty", Qty).Set("filled", Filled)
                .SetIf("avg_price", AvgPrice).SetIf("limit", Limit).SetIf("stop", Stop).SetIf("tif", Tif).Set("state", State);
        }
    }

    public sealed class HKWireExecution
    {
        public string Account;
        public string ExecId;
        public string OrderId;
        public string Instrument;
        public string Side;
        public double Qty;
        public double Price;
        public long Time;

        public HKJsonObject ToJson()
        {
            return new HKJsonObject().Set("account", Account).Set("exec_id", ExecId).SetIf("order_id", OrderId)
                .Set("instrument", Instrument).SetIf("side", Side).Set("qty", Qty).Set("price", Price).Set("time", Time);
        }
    }

    public sealed class HKWireQuote
    {
        public string Instrument;
        public double? Bid;
        public double? Ask;
        public double? Last;
        public double? BidSize;
        public double? AskSize;
        public long Ts;

        public HKJsonObject ToJson()
        {
            return new HKJsonObject().Set("instrument", Instrument).SetIf("bid", Bid).SetIf("ask", Ask).SetIf("last", Last)
                .SetIf("bid_size", BidSize).SetIf("ask_size", AskSize).Set("ts", Ts);
        }
    }
}
