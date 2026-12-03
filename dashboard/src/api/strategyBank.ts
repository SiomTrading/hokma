import { api } from "./client";

/** One version of a strategy in the tree: what the owner sees is display_name ("Cruce VWAP v2"), never the registry id. */
export interface TreeVersion {
  /** The number the owner sees (v1, v2). It is never used again after a delete. */
  version: number;
  /** The id of the version in the registry of strategies: what the Optimizer and a desk use. Not shown. */
  strategy_id: string | null;
  spec_version: number | null;
  display_name: string;
  /** The desks where this version is on. */
  on_desks: Array<{ desk_id: number; desk_name: string }>;
}

export interface TreeStrategy {
  bank_id: number;
  title: string;
  asset_type: string | null;
  /** Null: it is in "Sin clasificar". */
  folder_id: number | null;
  status: string;
  versions: TreeVersion[];
}

export interface TreeFolder {
  id: number;
  name: string;
  parent_id: number | null;
  /** Set on the folder that Hokma makes for a type of asset. */
  asset_type: string | null;
}

export interface StrategyTree {
  folders: TreeFolder[];
  strategies: TreeStrategy[];
}

export interface TreeConversation {
  conversation_id: number | string;
  agent_slug: string | null;
  model: string | null;
  title: string;
  created: boolean;
}

/** The tree of the Strategies module (SPEC-033). Writes carry the confirmation of the owner's tab like every call that changes something (the client adds it). */
export const strategyBankApi = {
  tree: () => api.get<StrategyTree>("/api/strategy-bank/tree"),
  /** The one chat of the module: without a strategy it is the chat of "new strategy". */
  conversation: (bankId?: number) => api.post<TreeConversation>("/api/strategy-bank/conversation", bankId ? { bank_id: bankId } : {}),
  createFolder: (name: string, parentId: number | null) => api.post<TreeFolder>("/api/strategy-folders", parentId === null ? { name } : { name, parent_id: parentId }),
  renameFolder: (id: number, name: string) => api.patch<TreeFolder>(`/api/strategy-folders/${id}`, { name }),
  /** parentId null is the root. */
  moveFolder: (id: number, parentId: number | null) => api.patch<TreeFolder>(`/api/strategy-folders/${id}`, { parent_id: parentId }),
  deleteFolder: (id: number) => api.delete<{ deleted: number }>(`/api/strategy-folders/${id}`),
  renameStrategy: (bankId: number, title: string) => api.patch<{ bank_id: number; title: string }>(`/api/strategy-bank/${bankId}`, { title }),
  /** folderId null is "Sin clasificar". */
  moveStrategy: (bankId: number, folderId: number | null) => api.patch<{ bank_id: number }>(`/api/strategy-bank/${bankId}`, { folder_id: folderId }),
  deleteStrategy: (bankId: number) => api.delete<{ deleted: boolean }>(`/api/strategy-bank/${bankId}`),
  deleteVersion: (bankId: number, version: number) => api.delete<{ strategy_deleted: boolean }>(`/api/strategy-bank/${bankId}/versions/${version}`),
};
