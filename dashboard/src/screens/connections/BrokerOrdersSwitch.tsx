import { useEffect, useState } from "react";
import { accountsApi } from "../desks/accountsApi";
import type { Broker } from "../desks/accountsApi";
import { OrdersSwitch } from "../desks/OrdersSwitch";

/** The orders switch of the real broker of a connection (1.8.9, bug 1315): "Agents can trade in this account", with its line of risk, on the card of the account
 *  in Connections. It reads the brokers the engine lists and shows the one of `kind`; with none (the broker is not connected yet, or the engine does not answer)
 *  it shows nothing. The change goes through the same endpoint as the Broker tab (PUT /api/brokers/{id}/orders-enabled). */
export function BrokerOrdersSwitch({ kind }: { kind: string }) {
  const [broker, setBroker] = useState<Broker | null>(null);

  useEffect(() => {
    let alive = true;
    accountsApi.brokers().then(
      (list) => {
        if (alive) setBroker(list.find((b) => b.kind === kind && b.capabilities?.orders !== false) ?? null);
      },
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [kind]);

  if (broker === null) return null;
  return (
    <div className="conn-orders conn-row-wide" data-testid={"conn-orders-" + kind}>
      <OrdersSwitch broker={broker} onChanged={(next) => setBroker((current) => (current ? { ...current, ...next } : next))} />
    </div>
  );
}
