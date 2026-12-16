import { useI18n } from "@/i18n";
import { DeskEmptyState } from "../EmptyState";
import { DeskLiveStrategies } from "./DeskLiveStrategies";
import type { TabProps } from "./types";

/** Operations: the live switch of the strategies of the desk (SPEC-046), and, until there are trades, what the tab will hold. */
export function OperationsTab({ desk }: TabProps) {
  const { t } = useI18n();
  return (
    <>
      <DeskLiveStrategies deskId={desk.id} />
      <DeskEmptyState icon="chart" title={t("desks.operations.title")} text={t("desks.operations.text")} />
    </>
  );
}
