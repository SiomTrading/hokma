#region Using declarations
using System;
using System.Collections.Generic;
using System.Windows;
using NinjaTrader.Cbi;
using NinjaTrader.Gui;
using NinjaTrader.Gui.Tools;
using NinjaTrader.NinjaScript.AddOns.HKHokma;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKBroker;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKMarket;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKSecurity;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKUI;
#endregion

namespace NinjaTrader.NinjaScript.AddOns.HKHokma
{
    /// <summary>
    /// Hokma AddOn entry point: adds New > Hokma and keeps the link to Hokma alive while NinjaTrader is open.
    /// The window is only a view; closing it does not stop the AddOn.
    /// Layers: Security, Transport, Model, Connection (no NinjaTrader types, tested on Linux) and Broker, Market, UI (NinjaTrader).
    /// </summary>
    public class HKHokmaAddOn : AddOnBase
    {
        private NTMenuItem menuItem;
        private NTMenuItem newMenu;
        private HKHokmaWindow window;

        protected override void OnStateChange()
        {
            if (State == State.SetDefaults)
            {
                Name = "Hokma";
                Description = "Hokma: cuentas, controles y \u00f3rdenes desde el chat";
            }
            else if (State == State.Active)
            {
                try
                {
                    if (HKHokmaRuntime.Current == null)
                    {
                        HKHokmaRuntime rt = new HKHokmaRuntime();
                        HKHokmaRuntime.Current = rt;
                        rt.Start();
                    }
                }
                catch (Exception ex)
                {
                    HKHokmaRuntime.Report("no pude arrancar", ex);
                }
            }
            else if (State == State.Terminated)
            {
                try
                {
                    HKHokmaRuntime rt = HKHokmaRuntime.Current;
                    HKHokmaRuntime.Current = null;
                    if (rt != null) rt.Dispose();
                }
                catch (Exception ex)
                {
                    HKHokmaRuntime.Report("error al cerrar", ex);
                }
            }
        }

        protected override void OnWindowCreated(Window win)
        {
            try
            {
                ControlCenter cc = win as ControlCenter;
                if (cc == null) return;
                newMenu = cc.FindFirst("ControlCenterMenuItemNew") as NTMenuItem;
                if (newMenu == null) return;
                menuItem = new NTMenuItem
                {
                    Header = "Hokma",
                    Style = Application.Current.TryFindResource("MainMenuItem") as Style
                };
                menuItem.Click += OnMenuClick;
                newMenu.Items.Add(menuItem);
            }
            catch (Exception ex)
            {
                HKHokmaRuntime.Report("no pude agregar el menu", ex);
            }
        }

        protected override void OnWindowDestroyed(Window win)
        {
            try
            {
                if (menuItem == null || !(win is ControlCenter)) return;
                if (newMenu != null && newMenu.Items.Contains(menuItem)) newMenu.Items.Remove(menuItem);
                menuItem.Click -= OnMenuClick;
                menuItem = null;
            }
            catch (Exception ex)
            {
                HKHokmaRuntime.Report("no pude quitar el menu", ex);
            }
        }

        private void OnMenuClick(object sender, RoutedEventArgs e)
        {
            try
            {
                NinjaTrader.Core.Globals.RandomDispatcher.BeginInvoke(new Action(OpenWindow));
            }
            catch (Exception ex)
            {
                HKHokmaRuntime.Report("no pude pedir la ventana", ex);
            }
        }

        private void OpenWindow()
        {
            if (window != null)
            {
                window.Activate();
                return;
            }
            try
            {
                window = new HKHokmaWindow();
                window.Closed += delegate { window = null; };
                window.Show();
            }
            catch (Exception ex)
            {
                window = null;
                HKHokmaRuntime.Report("no pude abrir la ventana", ex);
            }
        }
    }

    /// <summary>Holds the pieces of the AddOn while NinjaTrader is open: the link, the feeds and the order router.</summary>
    public sealed class HKHokmaRuntime : IDisposable
    {
        public static HKHokmaRuntime Current;

        public readonly HKHokmaLink Link;
        public readonly HKAccountFeed Accounts;
        public readonly HKQuoteFeed Quotes;
        public readonly HKOrderRouter Router;

        public HKHokmaRuntime()
        {
            string machineId = null;
            try { machineId = HKMachineId.Current(); }
            catch (Exception ex) { Report("no pude leer la identidad del PC", ex); }

            HKSessionOptions options = new HKSessionOptions
            {
                MachineId = machineId,
                SecretStore = new HKDpapiFileStore(HKDpapiFileStore.DefaultPath())
            };
            HKIPeerVerifier peerVerifier = new HKWindowsPeerVerifier(HKHokmaLocator.DataDir(), SafeUserSid());
            Action<string, string> push = delegate (string type, string body) { if (Link != null) Link.Session.Push(type, body); };
            Quotes = new HKQuoteFeed(push);
            Router = new HKOrderRouter();
            Accounts = new HKAccountFeed(push, Router.OnOrderUpdate, Quotes.LastPrice);
            Link = new HKHokmaLink(options, new HKNtExecutor(Accounts, Quotes, Router), new HKSystemClock(),
                delegate { return HKHokmaLocator.VerifiedPorts(HKHokmaLocator.DataDir(), peerVerifier); },
                peerVerifier, delegate (int port) { return HKHokmaLocator.LockPidFor(HKHokmaLocator.DataDir(), port); }, Log);
        }

        private static string SafeUserSid()
        {
            try { return HKMachineId.ReadUserSid(); }
            catch (Exception) { return null; }
        }

        public void Start()
        {
            Accounts.Start();
            Link.Start();
        }

        public void Dispose()
        {
            try { Link.Dispose(); } catch (Exception) { }
            try { Accounts.Dispose(); } catch (Exception) { }
            try { Quotes.Dispose(); } catch (Exception) { }
        }

        private static void Log(string text)
        {
            try { NinjaTrader.Code.Output.Process(text, PrintTo.OutputTab1); } catch (Exception) { }
        }

        /// <summary>An AddOn error goes to the NinjaTrader Output window and never out to NinjaTrader itself.</summary>
        public static void Report(string what, Exception ex)
        {
            Log("Hokma: " + what + ": " + ex.Message);
        }
    }

    /// <summary>Connects the session to NinjaTrader: orders go to the router, quotes to the quote feed, snapshots to the account feed.</summary>
    internal sealed class HKNtExecutor : HKICommandExecutor
    {
        private readonly HKAccountFeed accounts;
        private readonly HKQuoteFeed quotes;
        private readonly HKOrderRouter router;

        public HKNtExecutor(HKAccountFeed accounts, HKQuoteFeed quotes, HKOrderRouter router)
        {
            this.accounts = accounts;
            this.quotes = quotes;
            this.router = router;
        }

        public HKCommandOutcome Place(HKPlaceCommand command) { return router.Place(command); }
        public HKCommandOutcome Modify(HKModifyCommand command) { return router.Modify(command); }
        public HKCommandOutcome Cancel(HKCancelCommand command) { return router.Cancel(command); }
        public HKCommandOutcome Flatten(HKFlattenCommand command) { return router.Flatten(command); }
        public void Subscribe(IList<string> instruments) { quotes.Subscribe(instruments); }
        public void Unsubscribe(IList<string> instruments) { quotes.Unsubscribe(instruments); }

        public void SendSnapshot()
        {
            accounts.SendSnapshot();
            quotes.SendAll();
        }
    }
}
