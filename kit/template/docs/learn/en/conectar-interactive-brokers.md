# Connect Interactive Brokers

Hokma uses live prices, candles, the option chain and your Interactive Brokers (IBKR) account through IB Gateway, which runs on your computer. It starts in **Paper**, with no real money.

## Before you start

- An Interactive Brokers account in your name.
- Market data subscriptions that cover US stocks, options and CME futures. Without them Hokma says there is no live data for that symbol. IBKR bills those subscriptions.
- IBKR Mobile with IB Key ready: the approval arrives on your phone when you sign in to IB Gateway.
- No other session with your username open (TWS, web or mobile) while Hokma uses IB Gateway.

## Install IB Gateway

1. In the menu, open **Connections** and find the **Interactive Brokers** card.
2. Press **Install IB Gateway**.
3. Follow the installer and come back to Hokma.

You should see: "IB Gateway is installed on this computer."

## Your account

1. Write your **IBKR username**.
2. Write your **Account number**. The paper account starts with DU.
3. Press **Save**.

You should see: "Account ••••1234 saved", with the last four digits of your account. It is kept in your computer's credential store.

## Paper or Live

Choose the mode: **Paper (port 4002)** or **Live (port 4001)**. Hokma starts in Paper.

Live sends real orders to your account. Orders stay on: you turn them off in Connections, on the account card, and in the desk's **Broker** tab.

## Open IB Gateway and sign in

1. Press **Open IB Gateway**.
2. Sign in with your IBKR username and password.
3. Approve the sign-in on your phone.
4. In IB Gateway open **Configure**, **Settings**, **API**, **Settings**.
5. Check **Enable ActiveX and Socket Clients**.
6. Uncheck **Read-Only API**.
7. In **Socket port** write 4002 for Paper or 4001 for Live.
8. In **Trusted IPs** add `127.0.0.1`.
9. Press **Apply** and **OK**.

## Test

1. Press **Test with SPY**.

You should see: "Live data received" with the SPY price. The card says "Connected to Interactive Brokers (Paper)" with the last four digits of your account.

## If something fails

- **"IB Gateway is not open on this computer."** Open it with **Open IB Gateway** and sign in.
- **"IB Gateway is open but Hokma cannot reach it."** Check the steps in **Configure**, **Settings**, **API**: the port must match the mode.
- **"IB Gateway is in Read-Only API mode."** Data works, but orders are refused. Uncheck **Read-Only API**.
- **"Another IBKR session with your username took the market data."** Keep only IB Gateway signed in.
- **"Your IBKR account has no live data for this symbol."** Check your market data subscriptions in IBKR.
- **"IB Gateway is signed in to another account."** Sign in with the account you saved.
