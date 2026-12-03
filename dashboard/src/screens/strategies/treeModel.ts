import type { StrategyTree, TreeFolder, TreeStrategy, TreeVersion } from "@/api/strategyBank";

/** What is selected in the tree: nothing, a folder, a strategy or one of its versions. The selection is one for the two tabs of the module. */
export type NodeSel = { kind: "folder"; id: number } | { kind: "strategy"; bankId: number } | { kind: "version"; bankId: number; version: number } | null;

export const UNCLASSIFIED = "u";

export const keyOfSel = (sel: NodeSel): string | null =>
  sel === null ? null : sel.kind === "folder" ? `f:${sel.id}` : sel.kind === "strategy" ? `s:${sel.bankId}` : `v:${sel.bankId}:${sel.version}`;

export function sameSel(a: NodeSel, b: NodeSel): boolean {
  return keyOfSel(a) === keyOfSel(b);
}

export function findStrategy(tree: StrategyTree | null, bankId: number): TreeStrategy | undefined {
  return tree?.strategies.find((s) => s.bank_id === bankId);
}

export function findVersion(tree: StrategyTree | null, bankId: number, version: number): TreeVersion | undefined {
  return findStrategy(tree, bankId)?.versions.find((v) => v.version === version);
}

/** The version that a selection stands for: the chosen one, or the last of the chosen strategy. Null for nothing or a folder. */
export function versionOf(tree: StrategyTree | null, sel: NodeSel): { strategy: TreeStrategy; version: TreeVersion } | null {
  if (sel === null || sel.kind === "folder") return null;
  const strategy = findStrategy(tree, sel.bankId);
  if (!strategy) return null;
  const version = sel.kind === "version" ? strategy.versions.find((v) => v.version === sel.version) : strategy.versions[strategy.versions.length - 1];
  return version ? { strategy, version } : null;
}

/** The version of the tree that has this id in the registry of strategies (what the selector of the Optimizer holds), if the tree has it. */
export function selOfRegistry(tree: StrategyTree | null, strategyId: string): NodeSel {
  for (const strategy of tree?.strategies ?? []) {
    const hit = strategy.versions.find((v) => v.strategy_id === strategyId);
    if (hit) return { kind: "version", bankId: strategy.bank_id, version: hit.version };
  }
  return null;
}

/** What the Optimizer opens for a selection: the registry id of the version and the version of its spec. */
export function optimizerOf(tree: StrategyTree | null, sel: NodeSel): { strategy: string; version: number } | null {
  const hit = versionOf(tree, sel);
  return hit?.version.strategy_id ? { strategy: hit.version.strategy_id, version: hit.version.spec_version ?? 1 } : null;
}

/** registry id -> "Name vN" for the selector, the title and the chat of the Optimizer. */
export function namesOf(tree: StrategyTree | null): Record<string, string> {
  const out: Record<string, string> = {};
  for (const strategy of tree?.strategies ?? []) for (const v of strategy.versions) if (v.strategy_id) out[v.strategy_id] = v.display_name;
  return out;
}

export const ASSET_TYPES = ["futures", "options", "stocks", "etf", "forex", "crypto", "other"] as const;

/** The names the server gives a folder of a type when it makes it, in each language. */
const TYPE_NAMES: Record<string, string[]> = {
  futures: ["Futuros", "Futures"],
  options: ["Opciones", "Options"],
  stocks: ["Acciones", "Stocks"],
  etf: ["ETF"],
  forex: ["Forex"],
  crypto: ["Cripto", "Crypto"],
  other: ["Otros", "Other"],
};

/** The name of a folder as the owner sees it. The folder of a type is stored with the name of the language it was made in: it is shown in the language of the screen until the owner renames it. */
export function folderName(folder: TreeFolder, t: (key: string) => string): string {
  if (folder.asset_type && (TYPE_NAMES[folder.asset_type] ?? []).includes(folder.name)) return t(`strategies.type.${folder.asset_type}`);
  return folder.name;
}

/** The path of a folder ("Futuros / Mis pruebas"), for the list of places to move to. */
export function folderPath(folders: TreeFolder[], id: number, name: (f: TreeFolder) => string): string {
  const parts: string[] = [];
  let cursor: TreeFolder | undefined = folders.find((f) => f.id === id);
  while (cursor) {
    parts.unshift(name(cursor));
    cursor = cursor.parent_id === null ? undefined : folders.find((f) => f.id === cursor!.parent_id);
  }
  return parts.join(" / ");
}

export function descendants(folders: TreeFolder[], id: number): Set<number> {
  const out = new Set<number>([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const f of folders) if (f.parent_id !== null && out.has(f.parent_id) && !out.has(f.id)) (out.add(f.id), (grew = true));
  }
  return out;
}
