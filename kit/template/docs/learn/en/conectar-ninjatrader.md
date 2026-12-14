# Connect NinjaTrader

Hokma connects to NinjaTrader 8 with an AddOn that runs on your NinjaTrader PC. In **Connections** it appears as **SiomTrading Futures**, "via NinjaTrader 8". Futures data and orders travel through it. Nothing trades by itself: orders are turned on separately.

## Before you start

- NinjaTrader 8 installed on your PC.
- An active SiomTrading membership.

Open **Connections**, find the **SiomTrading Futures** card, enter the **SiomTrading portal email** and the **Portal password**, and press **Sign in**. The password is not stored.

## Create the token

1. On the **SiomTrading Futures** card, press **Add NinjaTrader**.
2. Name the PC in **Name of the computer**.
3. Press **Create token**.
4. Press **Copy**.

You should see: "Token copied." The token is shown only once. If you lose it, create another.

## Download the AddOn

1. On the same card, press **Download AddOn**.

You should see: "Saved in" and the path of your Downloads folder, with the file `Hokma-NT8-AddOn.zip`. If `Newtonsoft.Json.dll` is missing, Hokma copies it to `Documents\NinjaTrader 8\bin\Custom` for you. If it cannot, it tells you where to copy it from.

## Import it in NinjaTrader

1. If you had the AddOn as loose files, close NinjaTrader and delete the folder `Documents\NinjaTrader 8\bin\Custom\AddOns\HKHokma`. Then open NinjaTrader again.
2. In NinjaTrader open **Tools**, **Import**, **NinjaScript Add-On**.
3. Choose the zip `Hokma-NT8-AddOn.zip`.

You import it only once.

## Paste the token

1. In NinjaTrader open **New**, **Hokma**.
2. Paste the token.
3. Press **Connect**.

## Allow the network

If your system asks about the firewall, allow Hokma on private networks.

The AddOn listens on `127.0.0.1`, which means only on your PC. If NinjaTrader runs on another PC, turn on **Allow other PCs** on the card, write its IPs in **Allowed IPs** and press **Apply**.

## Check it

You should see on the card: "NinjaTrader connected · N accounts" and, for your PC, "Connected from" with its IP.

## If something fails

- **"Out of date AddOn. Download the new AddOn."** Press **Download AddOn** and import it again.
- **"The port is used by another program."** Close it and restart Hokma.
- **"No active membership".** Check your SiomTrading membership.
- **"Sign in to SiomTrading".** Sign in on the card with your portal email and password.
- **"Never connected".** Check that you pasted the token in **New**, **Hokma** and pressed **Connect**.
