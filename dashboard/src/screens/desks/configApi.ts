import { api, ApiError } from "@/api";
import type { ActivateResult, DeskConnection, Nt8LocalStatus, DeskDetail, DeskPatch, DeskStrategyVersion, RunAccount, RunRisk, RunSize, SizeDefaults, StrategyRun } from "./configTypes";

const base = (id: number) => `/api/desks/${id}`;

interface RawDetail extends Partial<Omit<DeskDetail, "assets">> {
  assets?: Array<string | { symbol: string }>;
  desk?: RawDetail;
}

/** Detail answers can carry the desk at the top or under `desk`, and assets as strings or as `{ symbol }`. */
function readDetail(body: RawDetail, id: number): DeskDetail {
  const src = body.desk ?? body;
  return {
    id: src.id ?? id,
    name: src.name ?? "",
    focus: src.focus ?? null,
    capital: src.capital ?? null,
    objective_pct: src.objective_pct ?? null,
    mandate: src.mandate ?? null,
    token_budget: src.token_budget ?? null,
    assets: (src.assets ?? []).map((item) => (typeof item === "string" ? item : item.symbol)),
  };
}

interface RawConnection {
  provider_id?: string;
  id?: string;
  name?: string;
  enabled?: boolean;
  asset_classes?: string[];
}

function readConnection(raw: RawConnection): DeskConnection {
  const id = raw.provider_id ?? raw.id ?? "";
  return { provider_id: id, name: raw.name ?? id, enabled: raw.enabled === true, asset_classes: raw.asset_classes ?? [] };
}

/** Settings of one desk: its fields, its assets and the connections it uses. */
export const deskConfigApi = {
  detail: async (id: number): Promise<DeskDetail> => readDetail(await api.get<RawDetail>(base(id)), id),
  update: (id: number, patch: DeskPatch) => api.patch<unknown>(base(id), patch),
  /** Replaces the whole list; the server checks each symbol against the market catalog and answers 4xx with its reason. */
  setAssets: (id: number, assets: string[]) => api.put<unknown>(`${base(id)}/assets`, { assets }),
  /** Saves the order of the assets the desk already has; the server keeps their notes and refuses a different set. */
  reorderAssets: (id: number, assets: string[]) => api.put<unknown>(`${base(id)}/assets/order`, { assets }),
  connections: async (id: number): Promise<DeskConnection[]> => {
    const body = await api.get<RawConnection[] | { connections: RawConnection[] }>(`${base(id)}/connections`);
    return (Array.isArray(body) ? body : (body.connections ?? [])).map(readConnection);
  },
  /** What the desk gets from NinjaTrader (local data) for one symbol: one call when the symbol opens or changes, never polled. */
  nt8Local: (id: number, symbol: string) => api.get<Nt8LocalStatus>(`${base(id)}/nt8-local?symbol=${encodeURIComponent(symbol)}`),
  /** "Activar mis conexiones": turns on the connected providers the desk has no row for; never overrides a choice. */
  activateMine: (id: number) => api.post<ActivateResult>(`${base(id)}/connections/activate`, {}),
  /** The versions of the Strategies module this desk uses. */
  strategyVersions: async (id: number): Promise<DeskStrategyVersion[]> => (await api.get<{ strategies: DeskStrategyVersion[] }>(`${base(id)}/strategy-versions`)).strategies ?? [],
  /** Turns one exact version on or off in this desk: only the owner, from the screen. */
  setStrategyVersion: (id: number, registryId: string, enabled: boolean) =>
    api.put<unknown>(`${base(id)}/strategy-versions/${encodeURIComponent(registryId)}`, { enabled }),
  /** The accounts of the desk (with their kind) and the live switches with their state. */
  runs: (id: number) => api.get<{ runs: StrategyRun[]; accounts: RunAccount[] }>(`${base(id)}/runs`),
  /** Turns a linked version on in live on one account. Only the owner, from the screen. Sends nothing by itself. */
  runOn: (id: number, registryId: string, accountId: number, size: RunSize = {}) =>
    api.post<StrategyRun>(`${base(id)}/strategy-versions/${encodeURIComponent(registryId)}/run`, { account_id: accountId, ...size }),
  /** The symbol and contracts a version is turned on with (SPEC-050 R9, R12). */
  versionDefaults: (registryId: string) => api.get<SizeDefaults>(`/api/verdict/strategies/${encodeURIComponent(registryId)}/defaults`),
  /** The risk of one trade for this symbol and these contracts on this account, and its cap (SPEC-050 R14). Read only. */
  runRisk: (id: number, registryId: string, accountId: number, symbol: string, contracts: number) =>
    api.get<RunRisk>(
      `${base(id)}/strategy-versions/${encodeURIComponent(registryId)}/risk?account_id=${accountId}&symbol=${encodeURIComponent(symbol)}&contracts=${contracts}`,
    ),
  /** Turns it off. The position and the working orders stay as they are unless `flatten` is true (the owner's box). */
  runOff: (id: number, registryId: string, accountId: number, flatten: boolean) =>
    api.delete<StrategyRun>(`${base(id)}/strategy-versions/${encodeURIComponent(registryId)}/run?account_id=${accountId}&flatten=${flatten ? "true" : "false"}`),
  setConnection: (id: number, providerId: string, enabled: boolean) =>
    api.put<unknown>(`${base(id)}/connections/${encodeURIComponent(providerId)}`, { enabled }),
};

/** Text a person can read for a failed call: the server's reason when it sent one, the fallback otherwise. */
export function failText(cause: unknown, fallback: string): string {
  return cause instanceof ApiError && cause.message ? cause.message : fallback;
}
