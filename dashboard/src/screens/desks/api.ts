import { api } from "@/api";
import type { DeskCatalog, DeskList, DeskSummary } from "./types";

export const desksApi = {
  /** The contract does not fix the envelope of the list, so a bare array and `{ desks: [...] }` are both read. */
  list: async (): Promise<DeskSummary[]> => {
    const body = await api.get<DeskList | DeskSummary[]>("/api/desks");
    return Array.isArray(body) ? body : (body.desks ?? []);
  },
  /** What a desk can be built from (one catalog for the chat and the app): templates with members, the base plantel of a line, teams and loose agents. */
  catalog: (params: { line?: string; variant?: string; desk?: number; query?: string } = {}) => {
    const q = new URLSearchParams();
    if (params.line) q.set("line", params.line);
    if (params.variant) q.set("variant", params.variant);
    if (params.desk !== undefined) q.set("desk_id", String(params.desk));
    if (params.query) q.set("query", params.query);
    const text = q.toString();
    return api.get<DeskCatalog>(`/api/desks/catalog${text ? `?${text}` : ""}`);
  },
  /** Deletes the desk: its folder goes to the Trash and can be restored. Agents and conversations stay. */
  remove: (id: number) => api.delete<{ id: number; trash_id: number | null }>(`/api/desks/${id}`),
};
