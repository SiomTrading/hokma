#region Using declarations
using System;
using System.Collections.Generic;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using NinjaTrader.Gui.Tools;
using NinjaTrader.NinjaScript.AddOns.HKHokma.HKConnection;
#endregion

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKUI
{
    /// <summary>
    /// Hokma window: link state, license, pairing code, accounts and the last command. It is only a view:
    /// the AddOn works the same with this window closed. This file only compiles inside NinjaTrader 8.
    /// </summary>
    public class HKHokmaWindow : NTWindow
    {
        private static readonly Brush DarkBg = Freeze(new SolidColorBrush(Color.FromRgb(30, 30, 30)));
        private static readonly Brush TextFg = Brushes.Gainsboro;
        private static readonly Brush Green = Freeze(new SolidColorBrush(Color.FromRgb(76, 175, 80)));
        private static readonly Brush Red = Freeze(new SolidColorBrush(Color.FromRgb(229, 57, 53)));
        private static readonly Brush Amber = Freeze(new SolidColorBrush(Color.FromRgb(255, 191, 0)));
        private static readonly Brush Blue = Freeze(new SolidColorBrush(Color.FromRgb(100, 181, 246)));

        private readonly HKHokmaRuntime runtime;
        private readonly DispatcherTimer timer;
        private TextBlock lblState;
        private TextBlock lblLicense;
        private TextBlock lblCodeHelp;
        private TextBlock lblFingerprint;
        private TextBox txtCode;
        private Button btnPair;
        private Button btnNewCode;
        private TextBlock lblPairStatus;
        private StackPanel pairPanel;
        private TextBlock lblAccounts;
        private TextBlock lblCommand;
        private TextBlock lblVersion;

        public HKHokmaWindow()
        {
            Caption = "Hokma";
            Width = 520;
            Height = 420;
            MinWidth = 420;
            MinHeight = 340;
            runtime = HKHokmaRuntime.Current;
            if (runtime == null)
            {
                Content = new TextBlock
                {
                    Text = "El AddOn Hokma no esta activo. Compila con F5 en el editor de NinjaScript o reinicia NinjaTrader.",
                    Margin = new Thickness(12),
                    TextWrapping = TextWrapping.Wrap
                };
                return;
            }
            Content = Build();
            Refresh();
            timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            timer.Tick += delegate { Refresh(); };
            timer.Start();
            Closed += delegate { if (timer != null) timer.Stop(); };
        }

        private UIElement Build()
        {
            StackPanel root = new StackPanel { Margin = new Thickness(14) };

            lblState = MakeLabel(18, FontWeights.Bold);
            lblLicense = MakeLabel(13, FontWeights.Normal);
            root.Children.Add(lblState);
            root.Children.Add(lblLicense);

            pairPanel = new StackPanel { Margin = new Thickness(0, 14, 0, 0) };
            lblCodeHelp = MakeLabel(12, FontWeights.Normal);
            lblCodeHelp.Text = "Huella de este NinjaTrader (compara con la que muestra Hokma)";
            lblFingerprint = MakeLabel(24, FontWeights.Bold);
            lblFingerprint.Foreground = Blue;
            lblFingerprint.Margin = new Thickness(0, 2, 0, 8);
            txtCode = new TextBox { Width = 190, FontSize = 22, MaxLength = 12, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 4, 0, 0), CharacterCasing = CharacterCasing.Upper };
            StackPanel buttons = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 6, 0, 0) };
            btnPair = new Button { Content = "Emparejar", Width = 110, Margin = new Thickness(0, 0, 8, 0) };
            btnNewCode = new Button { Content = "Nuevo c\u00f3digo", Width = 110 };
            btnPair.Click += delegate { OnPairClicked(); };
            btnNewCode.Click += delegate { runtime.Link.Session.NewCode(); txtCode.Text = ""; Refresh(); };
            buttons.Children.Add(btnPair);
            buttons.Children.Add(btnNewCode);
            lblPairStatus = MakeLabel(12, FontWeights.Normal);
            lblPairStatus.Margin = new Thickness(0, 6, 0, 0);
            lblPairStatus.Foreground = Amber;
            pairPanel.Children.Add(lblCodeHelp);
            pairPanel.Children.Add(lblFingerprint);
            pairPanel.Children.Add(txtCode);
            pairPanel.Children.Add(buttons);
            pairPanel.Children.Add(lblPairStatus);
            root.Children.Add(pairPanel);

            TextBlock accountsTitle = MakeLabel(12, FontWeights.Bold);
            accountsTitle.Text = "Cuentas que Hokma ve";
            accountsTitle.Margin = new Thickness(0, 16, 0, 2);
            lblAccounts = MakeLabel(12, FontWeights.Normal);
            lblAccounts.TextWrapping = TextWrapping.Wrap;
            root.Children.Add(accountsTitle);
            root.Children.Add(lblAccounts);

            TextBlock commandTitle = MakeLabel(12, FontWeights.Bold);
            commandTitle.Text = "\u00daltimo comando";
            commandTitle.Margin = new Thickness(0, 12, 0, 2);
            lblCommand = MakeLabel(12, FontWeights.Normal);
            lblCommand.TextWrapping = TextWrapping.Wrap;
            root.Children.Add(commandTitle);
            root.Children.Add(lblCommand);

            lblVersion = MakeLabel(11, FontWeights.Normal);
            lblVersion.Margin = new Thickness(0, 14, 0, 0);
            lblVersion.Opacity = 0.7;
            root.Children.Add(lblVersion);

            return new ScrollViewer { Background = DarkBg, Content = root, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        }

        private void Refresh()
        {
            try
            {
                HKHokmaSession s = runtime.Link.Session;
                HKSessionState state = s.State;
                lblState.Text = StateText(state, s.BlockedReason);
                lblState.Foreground = StateBrush(state);
                lblLicense.Text = LicenseText(s, state);

                bool showPair = state == HKSessionState.Unpaired;
                pairPanel.Visibility = showPair ? Visibility.Visible : Visibility.Collapsed;
                if (showPair)
                {
                    HKPairingInfo info = s.GetPairingInfo();
                    lblPairStatus.Text = PairingText(info);
                    lblFingerprint.Text = info.Fingerprint ?? "----";
                    bool canType = info.OfferReceived && !info.WaitingForHokma && info.LockSeconds == 0;
                    txtCode.IsEnabled = canType;
                    btnPair.IsEnabled = canType;
                }

                IList<string> names = runtime.Accounts.AccountNames();
                lblAccounts.Text = names.Count == 0 ? "Ninguna todav\u00eda" : string.Join(", ", names);
                string last = s.LastCommand;
                lblCommand.Text = string.IsNullOrEmpty(last) ? "Ninguno" : last;
                lblVersion.Text = "AddOn Hokma " + HKAddonVersion.Current;
            }
            catch (Exception ex)
            {
                lblState.Text = "Hokma: error al mostrar el estado";
                lblLicense.Text = ex.Message;
            }
        }

        private void OnPairClicked()
        {
            try
            {
                HKPairAttempt result = runtime.Link.Session.Pair(txtCode.Text);
                switch (result)
                {
                    case HKPairAttempt.Started:
                        lblPairStatus.Text = "Esperando a Hokma...";
                        break;
                    case HKPairAttempt.BadFormat:
                        lblPairStatus.Text = "El c\u00f3digo tiene 8 letras y n\u00fameros, como lo muestra Hokma. Rev\u00edsalo.";
                        break;
                    case HKPairAttempt.NotConnected:
                        lblPairStatus.Text = "NinjaTrader no est\u00e1 conectado con Hokma. Abre Hokma en este PC.";
                        break;
                    case HKPairAttempt.WaitingForOffer:
                        lblPairStatus.Text = "Primero confirma la huella en Hokma. Luego podr\u00e1s escribir el c\u00f3digo.";
                        break;
                    case HKPairAttempt.CodeExpired:
                        lblPairStatus.Text = "C\u00f3digo vencido; pide uno nuevo en Hokma.";
                        break;
                    case HKPairAttempt.InProgress:
                        lblPairStatus.Text = "Esperando a Hokma...";
                        break;
                    case HKPairAttempt.Locked:
                        lblPairStatus.Text = PairingText(runtime.Link.Session.GetPairingInfo());
                        break;
                    default:
                        break;
                }
            }
            catch (Exception ex)
            {
                lblPairStatus.Text = ex.Message;
            }
        }

        private static string PairingText(HKPairingInfo info)
        {
            string wait = info.LockSeconds > 0 ? " Espera " + FormatWait(info.LockSeconds) + " antes de otro intento." : "";
            switch (info.Notice)
            {
                case HKPairNotice.Busy:
                    return "Hokma est\u00e1 esperando otro emparejamiento; pulsa Nuevo c\u00f3digo en Hokma." + wait;
                case HKPairNotice.BadCode:
                    return "C\u00f3digo incorrecto o vencido; pide uno nuevo en Hokma." + wait;
                case HKPairNotice.Expired:
                    return "C\u00f3digo vencido; pide uno nuevo en Hokma." + wait;
                case HKPairNotice.Unverified:
                    return "No pude verificar a Hokma; pide un c\u00f3digo nuevo en Hokma." + wait;
                case HKPairNotice.StoreFailed:
                    return "No pude guardar el emparejamiento en este PC. Cierra y abre NinjaTrader e int\u00e9ntalo de nuevo.";
                default:
                    break;
            }
            if (info.LockSeconds > 0) return "Intento fallido." + wait;
            if (!info.Connected) return "Abre Hokma en este PC para emparejar.";
            if (info.WaitingForHokma) return "Verificando con Hokma...";
            if (info.OfferReceived) return "Escribe el c\u00f3digo de 8 caracteres que muestra Hokma y pulsa Emparejar. Solo tienes un intento por c\u00f3digo.";
            return "En Hokma pulsa Emparejar, compara la huella de arriba con la que muestra Hokma y pulsa Confirmar.";
        }

        private static string FormatWait(int seconds)
        {
            if (seconds < 90) return seconds + " segundos";
            if (seconds < 5400) return ((seconds + 59) / 60) + " minutos";
            return "1 hora";
        }

        private static string StateText(HKSessionState state, string blockedReason)
        {
            if (state == HKSessionState.Blocked && blockedReason == "revoked") return "Hokma desactivado";
            switch (state)
            {
                case HKSessionState.Misconfigured: return "Hokma sin configurar";
                case HKSessionState.Unpaired: return "Sin emparejar con Hokma";
                case HKSessionState.Disconnected: return "Buscando Hokma";
                case HKSessionState.Handshaking: return "Conectando con Hokma";
                case HKSessionState.Licensed: return "Conectado a Hokma, licencia activa";
                case HKSessionState.Expired: return "Conectado a Hokma, sin licencia activa";
                default: return "AddOn Hokma desactualizado";
            }
        }

        private static string LicenseText(HKHokmaSession s, HKSessionState state)
        {
            switch (state)
            {
                case HKSessionState.Misconfigured:
                    return s.Detail == "machine_id_unavailable"
                        ? "No pude leer la identidad de este PC. Cierra y abre NinjaTrader."
                        : "Falta la llave del portal en esta versi\u00f3n del AddOn. Pide una versi\u00f3n nueva.";
                case HKSessionState.Unpaired:
                    return "Se hace una sola vez. En Hokma, Conexiones, NinjaTrader, pulsa Emparejar, compara la huella y escribe aqu\u00ed el c\u00f3digo que muestra.";
                case HKSessionState.Disconnected:
                    if (s.Detail == "overflow") return "La conexi\u00f3n se cerr\u00f3 por saturaci\u00f3n y se reconecta sola. Hokma pedir\u00e1 el estado completo al volver.";
                    return "Abre Hokma en este PC. NinjaTrader sigue funcionando normal.";
                case HKSessionState.Handshaking:
                    return "Verificando la conexi\u00f3n segura.";
                case HKSessionState.Licensed:
                    return "Las \u00f3rdenes de Hokma est\u00e1n permitidas.";
                case HKSessionState.Expired:
                    return "Abre Hokma para renovar la licencia. Mientras tanto Hokma solo puede cancelar y cerrar posiciones.";
                default:
                    return s.BlockedReason == "revoked"
                        ? "Hokma est\u00e1 desactivado para esta versi\u00f3n. Mientras tanto Hokma solo puede cancelar y cerrar posiciones."
                        : "Actualiza el AddOn Hokma desde Hokma > Conexiones. Mientras tanto Hokma solo puede cancelar y cerrar posiciones.";
            }
        }

        private static Brush StateBrush(HKSessionState state)
        {
            switch (state)
            {
                case HKSessionState.Licensed: return Green;
                case HKSessionState.Expired:
                case HKSessionState.Blocked:
                case HKSessionState.Misconfigured: return Red;
                case HKSessionState.Unpaired: return Amber;
                default: return TextFg;
            }
        }

        private static TextBlock MakeLabel(double size, FontWeight weight)
        {
            return new TextBlock { FontSize = size, FontWeight = weight, Foreground = TextFg, TextWrapping = TextWrapping.Wrap };
        }

        private static Brush Freeze(Brush b)
        {
            b.Freeze();
            return b;
        }
    }
}
