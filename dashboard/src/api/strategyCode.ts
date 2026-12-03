import { ApiError } from "./client";

/** A strategy written as code, as the list of the Optimizer reads it (SPEC-031 A2). */
export interface CodeRow {
  rule_version_id: number;
  rule_id: number;
  bank_id: number;
  slug: string;
  title: string;
  version: number;
  registry_id: string;
  stage: "draft" | "failed" | "generated" | "owner_reviewed" | "rejected" | "retired";
  origin: { kind: "hokma" } | { kind: "desk"; desk_id: number; desk_name: string | null };
  summary: string | null;
  /** Checks the version passed; null when the report does not say (the pandas flow keeps its checks in another shape). */
  tests: number | null;
  reviewer: string | null;
  needs_review?: boolean;
}

/** The reason the server gave for a refusal (its detail), or the generic text when there is none. */
export function reasonOf(error: unknown, fallback: string): string {
  return error instanceof ApiError && error.message ? error.message : fallback;
}
