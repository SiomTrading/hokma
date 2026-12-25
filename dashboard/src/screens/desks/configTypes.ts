/** Contract of `GET /api/desks/{id}` (SPEC-014, section 3), reduced to what the Settings tab edits. */
export interface DeskDetail {
  id: number;
  name: string;
  focus: string | null;
  /** Null: the desk has no capital of its own, its accounts hold the money (SPEC-027). */
  capital: number | null;
  objective_pct: number | null;
  mandate: string | null;
  token_budget: number | null;
  assets: string[];
}

/** Body of `PATCH /api/desks/{id}` for the Settings tab. */
export interface DeskPatch {
  name?: string;
  focus?: string | null;
  capital?: number;
  objective_pct?: number | null;
  mandate?: string | null;
  token_budget?: number | null;
}

/** A version of a strategy that a desk uses: the link is the registry id of the exact version (`GET /api/desks/{id}/strategy-versions`). */
export interface DeskStrategyVersion {
  registry_id: string;
  bank_id: number;
  version: number;
  display_name: string;
  usable: boolean;
}

/** An account of the desk that a strategy can run on (`GET /api/desks/{id}/runs`): `kind` is "sim" or "ninjatrader", `real` is true when it is not the Sim. */
export interface RunAccount {
  id: number;
  name: string;
  status: string;
  kind: string;
  real: boolean;
  orders_enabled: boolean;
}

/** The symbol and contracts a version is turned on with and whether its code fixes them (SPEC-050 R9): `GET /api/verdict/strategies/{id}/defaults`. */
export interface SizeDefaults {
  default_symbol: string | null;
  default_contracts: number | null;
  fixed_size_in_code: boolean;
}

/** The risk of one trade for a symbol and contracts, and the cap that applies (SPEC-050 R14). `ok` is false when the risk is over the cap: the switch does not turn on. */
export interface RunRisk {
  symbol?: string;
  contracts?: number | null;
  risk_usd: number | null;
  cap_usd: number | null;
  cap_base_usd: number | null;
  cap_source: "daily_account" | "daily_desk" | "max_risk_usd" | null;
  ok: boolean;
}

/** The size the owner chose when turning on: empty fields mean "the default of the version". */
export interface RunSize {
  symbol?: string;
  contracts?: number;
}

/** The live switch of one version on one account (SPEC-044). `state` is what runs now; the detail is kept here and shown only as a tooltip. */
export interface StrategyRun {
  desk_id: number;
  registry_id: string;
  account_id: number;
  account_name?: string | null;
  broker_kind?: string | null;
  state: "running" | "stopped" | "error";
  started_at?: string | null;
  stopped_at?: string | null;
  stopped_reason?: string | null;
  error_detail?: string | null;
  source?: string;
  run_id?: number;
  bar?: string;
  contract_id?: string;
  last_bar_at?: string | null;
  last_event?: string | null;
  orders_sent?: number;
  flatten?: { ok: boolean; closed?: unknown[]; error?: string };
}

/** One provider of `GET /api/desks/{id}/connections`': the global connection plus whether this desk uses it. */
export interface DeskConnection {
  provider_id: string;
  name: string;
  enabled: boolean;
  asset_classes: string[];
}

/** Why a desk that uses NinjaTrader (local data) has nothing to read for a symbol (`GET /api/desks/{id}/nt8-local`, SPEC-048 US-3). */
export type Nt8LocalCode = "no_store" | "no_contract" | "no_bars" | "not_a_future";

/** Answer of `GET /api/desks/{id}/nt8-local?symbol=`: `used` says whether the desk chose the source, `ok` whether the store has the contract, `live` whether an AddOn is connected. */
export interface Nt8LocalStatus {
  provider_id: string;
  symbol: string;
  available: boolean;
  used: boolean;
  ok: boolean;
  code: Nt8LocalCode | null;
  contract: string | null;
  live: boolean;
  /** The server's own text (es/en by the request language); the screen prefers its catalog and falls back to this one. */
  reason: string | null;
}

/** Answer of `POST /api/desks/{id}/connections/activate`. */
export interface ActivateResult {
  activated: string[];
  providers: string[];
  fallback_only: boolean;
}

/** Sections of the Settings tab. The last two are empty states. */
export const CONFIG_SECTIONS = ["objective", "connections", "strategies", "memory", "accounts"] as const;
export type ConfigSection = (typeof CONFIG_SECTIONS)[number];
