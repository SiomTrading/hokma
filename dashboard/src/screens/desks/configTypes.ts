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

/** One provider of `GET /api/desks/{id}/connections`: the global connection plus whether this desk uses it. */
export interface DeskConnection {
  provider_id: string;
  name: string;
  enabled: boolean;
  asset_classes: string[];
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
