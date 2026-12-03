import { registerScreen } from "@/shell/registry";
import type { ScreenProps } from "@/shell/registry";
import { StrategiesScreen } from "../strategies/StrategiesScreen";

// Since 1.5.0 the Backtest is the tab Optimizador of the module Estrategias. The id `backtest` stays only to restore a tab that an older Hokma saved (with or without
// {strategy, version}): it opens the module on the Optimizador with that version. It has no entry in the side menu.
function BacktestTab(props: ScreenProps) {
  return <StrategiesScreen {...props} initialTab="optimizer" />;
}

registerScreen({
  id: "backtest",
  component: BacktestTab,
  title: (_params, t) => t("screen.strategies"),
});
