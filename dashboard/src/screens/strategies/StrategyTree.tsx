import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent, MouseEvent, ReactElement } from "react";
import { ApiError } from "@/api";
import { strategyBankApi } from "@/api/strategyBank";
import type { StrategyTree as TreeData, TreeFolder, TreeStrategy, TreeVersion } from "@/api/strategyBank";
import { Button, Icon, Input, Menu, MenuItem, Modal, Select } from "@/design";
import { useI18n } from "@/i18n";
import { UNCLASSIFIED, descendants, folderName, folderPath, keyOfSel } from "./treeModel";
import type { NodeSel } from "./treeModel";

const OPEN_KEY = "hokma.strategies.tree.open";

function loadOpen(): Record<string, boolean> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(OPEN_KEY) ?? "{}");
    return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, boolean>) : {};
  } catch {
    return {};
  }
}

function saveOpen(open: Record<string, boolean>): void {
  try {
    localStorage.setItem(OPEN_KEY, JSON.stringify(open));
  } catch {
    // The state of the tree is a convenience: without storage it simply starts open again.
  }
}

type Target = { kind: "folder"; folder: TreeFolder } | { kind: "strategy"; strategy: TreeStrategy } | { kind: "version"; strategy: TreeStrategy; version: TreeVersion };

const targetKey = (x: Target) => (x.kind === "folder" ? `f:${x.folder.id}` : x.kind === "strategy" ? `s:${x.strategy.bank_id}` : `v:${x.strategy.bank_id}:${x.version.version}`);

interface Props {
  data: TreeData;
  sel: NodeSel;
  onSelect: (sel: NodeSel) => void;
  /** Called after any change that was saved: the module reads the tree again. */
  onChanged: () => void;
}

/**
 * The tree of strategies (SPEC-033): a folder for each type of asset, in it a folder for each strategy and in it its versions, plus the folders the owner makes.
 * Rename, move and delete are in the menu "..." of each row (or the right click, F2 and Delete); nothing is dragged.
 */
export function StrategyTree({ data, sel, onSelect, onChanged }: Props) {
  const { t } = useI18n();
  const [open, setOpen] = useState<Record<string, boolean>>(loadOpen);
  const [menu, setMenu] = useState<{ target: Target; x: number; y: number } | null>(null);
  const [renaming, setRenaming] = useState<{ target: Target; text: string } | null>(null);
  const [moving, setMoving] = useState<{ target: Target; to: string } | null>(null);
  const [deleting, setDeleting] = useState<Target | null>(null);
  const [adding, setAdding] = useState<{ text: string } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLElement | null>(null);

  const name = (f: TreeFolder) => folderName(f, t);
  const sorted = (list: TreeFolder[]) => [...list].sort((a, b) => name(a).localeCompare(name(b)));
  const unclassified = useMemo(() => data.strategies.filter((s) => s.folder_id === null), [data]);
  const forced = useMemo(() => {
    // The ancestors of what is selected are always open, so the selection is never hidden.
    const keys = new Set<string>();
    if (sel === null) return keys;
    if (sel.kind === "version") keys.add(`s:${sel.bankId}`);
    const strategy = sel.kind === "folder" ? undefined : data.strategies.find((s) => s.bank_id === sel.bankId);
    let folderId: number | null | undefined = sel.kind === "folder" ? data.folders.find((f) => f.id === sel.id)?.parent_id : strategy?.folder_id;
    if (strategy && strategy.folder_id === null) keys.add(UNCLASSIFIED);
    while (folderId !== null && folderId !== undefined) {
      keys.add(`f:${folderId}`);
      folderId = data.folders.find((f) => f.id === folderId)?.parent_id;
    }
    return keys;
  }, [sel, data]);

  const isOpen = (key: string) => forced.has(key) || (key in open ? open[key]! : !key.startsWith("s:"));
  const toggle = (key: string) =>
    setOpen((now) => {
      const next = { ...now, [key]: !isOpen(key) };
      saveOpen(next);
      return next;
    });

  const failed = (cause: unknown) => setProblem(cause instanceof ApiError && cause.message ? cause.message : t("strategies.error.write"));
  const run = async (action: () => Promise<unknown>) => {
    setProblem(null);
    try {
      await action();
      onChanged();
      return true;
    } catch (cause) {
      failed(cause);
      return false;
    }
  };

  const labelOf = (x: Target) => (x.kind === "folder" ? name(x.folder) : x.kind === "strategy" ? x.strategy.title : x.version.display_name);

  const startRename = (target: Target) => {
    setMenu(null);
    if (target.kind !== "version") setRenaming({ target, text: target.kind === "folder" ? name(target.folder) : target.strategy.title });
  };
  const finishRename = async () => {
    if (!renaming) return;
    const text = renaming.text.trim();
    const { target } = renaming;
    setRenaming(null);
    if (!text || target.kind === "version" || text === labelOf(target)) return;
    await run(() => (target.kind === "folder" ? strategyBankApi.renameFolder(target.folder.id, text) : strategyBankApi.renameStrategy(target.strategy.bank_id, text)));
  };

  const destinations = (target: Target): Array<{ value: string; label: string }> => {
    if (target.kind === "version") return [];
    const blocked = target.kind === "folder" ? descendants(data.folders, target.folder.id) : new Set<number>();
    const places = data.folders.filter((f) => !blocked.has(f.id)).map((f) => ({ value: String(f.id), label: folderPath(data.folders, f.id, name) }));
    places.sort((a, b) => a.label.localeCompare(b.label));
    return [{ value: "", label: target.kind === "folder" ? t("strategies.move.root") : t("strategies.unclassified") }, ...places];
  };
  const startMove = (target: Target) => {
    setMenu(null);
    if (target.kind === "version") return;
    const current = target.kind === "folder" ? target.folder.parent_id : target.strategy.folder_id;
    setMoving({ target, to: current === null ? "" : String(current) });
  };
  const finishMove = async () => {
    if (!moving || moving.target.kind === "version") return;
    const { target, to } = moving;
    setMoving(null);
    const parent = to === "" ? null : Number(to);
    if (target.kind === "folder") await run(() => strategyBankApi.moveFolder(target.folder.id, parent));
    else await run(() => strategyBankApi.moveStrategy(target.strategy.bank_id, parent));
  };

  const startDelete = async (target: Target) => {
    setMenu(null);
    if (target.kind === "folder") {
      const done = await run(() => strategyBankApi.deleteFolder(target.folder.id));
      if (done && sel?.kind === "folder" && sel.id === target.folder.id) onSelect(null);
    } else setDeleting(target);
  };
  const finishDelete = async () => {
    const target = deleting;
    setDeleting(null);
    if (!target || target.kind === "folder") return;
    const done = await run(() => (target.kind === "strategy" ? strategyBankApi.deleteStrategy(target.strategy.bank_id) : strategyBankApi.deleteVersion(target.strategy.bank_id, target.version.version)));
    if (done && sel && sel.kind !== "folder" && sel.bankId === target.strategy.bank_id) onSelect(null);
  };

  const addFolder = async () => {
    if (!adding) return;
    const text = adding.text.trim();
    setAdding(null);
    if (!text) return;
    const parent = sel?.kind === "folder" ? sel.id : null;
    await run(async () => {
      const made = await strategyBankApi.createFolder(text, parent);
      if (parent !== null) setOpen((now) => ({ ...now, [`f:${parent}`]: true }));
      onSelect({ kind: "folder", id: made.id });
    });
  };

  const openMenu = (event: MouseEvent, target: Target) => {
    event.preventDefault();
    event.stopPropagation();
    trigger.current = event.currentTarget as HTMLElement;
    const box = root.current?.getBoundingClientRect();
    setMenu({ target, x: event.clientX - (box?.left ?? 0), y: event.clientY - (box?.top ?? 0) });
  };

  const onKey = (event: KeyboardEvent<HTMLDivElement>, target: Target, key: string, expandable: boolean) => {
    if (event.target !== event.currentTarget) return;
    const rows = Array.from(root.current?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? []);
    const at = rows.indexOf(event.currentTarget);
    if (event.key === "ArrowDown") rows[Math.min(rows.length - 1, at + 1)]?.focus();
    else if (event.key === "ArrowUp") rows[Math.max(0, at - 1)]?.focus();
    else if (event.key === "ArrowRight" && expandable && !isOpen(key)) toggle(key);
    else if (event.key === "ArrowLeft" && expandable && isOpen(key)) toggle(key);
    else if (event.key === "Enter") (select(target), target.kind === "strategy" && !isOpen(key) && toggle(key));
    else if (event.key === "F2") startRename(target);
    else if (event.key === "Delete") void startDelete(target);
    else return;
    event.preventDefault();
  };

  const select = (target: Target) => {
    if (target.kind === "folder") onSelect({ kind: "folder", id: target.folder.id });
    else if (target.kind === "strategy") onSelect({ kind: "strategy", bankId: target.strategy.bank_id });
    else onSelect({ kind: "version", bankId: target.strategy.bank_id, version: target.version.version });
  };

  const selectedKey = keyOfSel(sel);

  const row = (target: Target, depth: number, expandable: boolean, content: string, on: TreeVersion["on_desks"] = []) => {
    const key = targetKey(target);
    const expanded = expandable ? isOpen(key) : undefined;
    const editing = renaming && targetKey(renaming.target) === key;
    return (
      <div
        key={key}
        role="treeitem"
        aria-level={depth}
        aria-selected={selectedKey === key}
        aria-expanded={expanded}
        aria-label={on.length > 0 ? `${content}, ${t("strategies.on.short")}` : content}
        data-key={key}
        className={`strt-row${selectedKey === key ? " on" : ""}`}
        style={{ paddingLeft: 8 + (depth - 1) * 16 }}
        tabIndex={0}
        onClick={() => {
          select(target);
          if (target.kind === "folder") toggle(key);
          else if (target.kind === "strategy" && !isOpen(key)) toggle(key);
        }}
        onContextMenu={(event) => openMenu(event, target)}
        onKeyDown={(event) => onKey(event, target, key, expandable)}
      >
        <span
          className="strt-chev"
          aria-hidden="true"
          onClick={(event) => {
            if (!expandable) return;
            event.stopPropagation();
            toggle(key);
          }}
        >
          {expandable ? <Icon name={expanded ? "chevronDown" : "chevronRight"} size={13} strokeWidth={2} /> : null}
        </span>
        {target.kind === "folder" ? <Icon name="folder" size={14} /> : null}
        {editing ? (
          <Input
            className="strt-edit"
            aria-label={t("strategies.menu.rename")}
            value={renaming.text}
            autoFocus
            onClick={(event) => event.stopPropagation()}
            onChange={(event) => setRenaming({ ...renaming, text: event.target.value })}
            onKeyDown={(event) => {
              event.stopPropagation();
              if (event.key === "Enter") void finishRename();
              if (event.key === "Escape") setRenaming(null);
            }}
            onBlur={() => void finishRename()}
          />
        ) : (
          <span className="strt-name">{content}</span>
        )}
        {on.length > 0 ? (
          <span className="strt-on" title={t("strategies.on", { desks: on.map((d) => d.desk_name).join(", ") })}>
            {t("strategies.on.short")}
          </span>
        ) : null}
        <button
          type="button"
          className="strt-more"
          aria-label={t("strategies.menu.of", { name: content })}
          aria-haspopup="menu"
          onClick={(event) => openMenu(event, target)}
          onKeyDown={(event) => event.stopPropagation()}
        >
          ⋯
        </button>
      </div>
    );
  };

  const strategyNode = (strategy: TreeStrategy, depth: number) => {
    const target: Target = { kind: "strategy", strategy };
    const key = targetKey(target);
    const live = strategy.versions.flatMap((v) => v.on_desks);
    const onDesks = live.filter((d, i) => live.findIndex((x) => x.desk_id === d.desk_id) === i);
    return (
      <div key={key} role="none">
        {row(target, depth, true, strategy.title, onDesks)}
        {isOpen(key) ? (
          <div role="group">
            {strategy.versions.map((v) => row({ kind: "version", strategy, version: v }, depth + 1, false, v.display_name, v.on_desks))}
          </div>
        ) : null}
      </div>
    );
  };

  const folderNode = (folder: TreeFolder, depth: number): ReactElement => {
    const target: Target = { kind: "folder", folder };
    const key = targetKey(target);
    return (
      <div key={key} role="none">
        {row(target, depth, true, name(folder))}
        {isOpen(key) ? (
          <div role="group">
            {sorted(data.folders.filter((f) => f.parent_id === folder.id)).map((f) => folderNode(f, depth + 1))}
            {data.strategies.filter((s) => s.folder_id === folder.id).sort((a, b) => a.title.localeCompare(b.title)).map((s) => strategyNode(s, depth + 1))}
          </div>
        ) : null}
      </div>
    );
  };

  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    window.addEventListener("resize", close);
    return () => window.removeEventListener("resize", close);
  }, [menu]);

  const empty = data.folders.length === 0 && data.strategies.length === 0;
  const target = deleting;
  const places = moving ? destinations(moving.target) : [];

  return (
    <div className="strt" ref={root}>
      <div className="strt-bar">
        <Button size="sm" onClick={() => setAdding({ text: "" })}>
          {t("strategies.tree.add")}
        </Button>
      </div>
      {adding ? (
        <form
          className="strt-add"
          onSubmit={(event) => {
            event.preventDefault();
            void addFolder();
          }}
        >
          <Input aria-label={t("strategies.tree.folderName")} placeholder={t("strategies.tree.folderName")} value={adding.text} autoFocus maxLength={80} onChange={(event) => setAdding({ text: event.target.value })} onKeyDown={(event) => event.key === "Escape" && setAdding(null)} />
          <Button size="sm" variant="primary" type="submit" disabled={adding.text.trim() === ""}>
            {t("strategies.tree.create")}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setAdding(null)}>
            {t("strategies.cancel")}
          </Button>
        </form>
      ) : null}
      {problem ? (
        <p className="err strt-problem" role="alert">
          {problem}
        </p>
      ) : null}
      <div
        className="strt-list"
        role="tree"
        aria-label={t("strategies.tree.label")}
        onClick={(event) => {
          if (event.target === event.currentTarget) onSelect(null);
        }}
      >
        {sorted(data.folders.filter((f) => f.parent_id === null)).map((f) => folderNode(f, 1))}
        {unclassified.length > 0 ? (
          <div role="none">
            <div
              role="treeitem"
              aria-level={1}
              aria-expanded={isOpen(UNCLASSIFIED)}
              aria-selected={false}
              tabIndex={0}
              data-key={UNCLASSIFIED}
              className="strt-row"
              style={{ paddingLeft: 8 }}
              onClick={() => toggle(UNCLASSIFIED)}
              onKeyDown={(event) => {
                if (event.target !== event.currentTarget) return;
                if (event.key === "Enter" || event.key === "ArrowRight" || event.key === "ArrowLeft") (event.preventDefault(), toggle(UNCLASSIFIED));
              }}
            >
              <span className="strt-chev" aria-hidden="true">
                <Icon name={isOpen(UNCLASSIFIED) ? "chevronDown" : "chevronRight"} size={13} strokeWidth={2} />
              </span>
              <Icon name="folder" size={14} />
              <span className="strt-name">{t("strategies.unclassified")}</span>
            </div>
            {isOpen(UNCLASSIFIED) ? <div role="group">{unclassified.sort((a, b) => a.title.localeCompare(b.title)).map((s) => strategyNode(s, 2))}</div> : null}
          </div>
        ) : null}
        {empty ? <p className="strt-empty">{t("strategies.tree.empty")}</p> : null}
      </div>

      {menu ? (
        <Menu open onClose={() => setMenu(null)} label={t("strategies.menu.of", { name: labelOf(menu.target) })} triggerRef={trigger} className="strt-menu" style={{ top: menu.y, left: Math.max(4, menu.x - 150), bottom: "auto", right: "auto" }}>
          {menu.target.kind !== "version" ? <MenuItem onClick={() => startRename(menu.target)}>{t("strategies.menu.rename")}</MenuItem> : null}
          {menu.target.kind !== "version" ? <MenuItem onClick={() => startMove(menu.target)}>{t("strategies.menu.move")}</MenuItem> : null}
          <MenuItem onClick={() => void startDelete(menu.target)}>{t("strategies.menu.delete")}</MenuItem>
        </Menu>
      ) : null}

      {moving && moving.target.kind !== "version" ? (
        <Modal label={t("strategies.move.title", { name: labelOf(moving.target) })} onClose={() => setMoving(null)}>
          <div className="strt-dialog">
            <h2 className="h2">{t("strategies.move.title", { name: labelOf(moving.target) })}</h2>
            <Select aria-label={t("strategies.move.to")} value={moving.to} onChange={(event) => setMoving({ ...moving, to: event.target.value })}>
              {places.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.label}
                </option>
              ))}
            </Select>
            <div className="strt-actions">
              <Button variant="primary" onClick={() => void finishMove()}>
                {t("strategies.move.do")}
              </Button>
              <Button variant="ghost" onClick={() => setMoving(null)}>
                {t("strategies.cancel")}
              </Button>
            </div>
          </div>
        </Modal>
      ) : null}

      {target ? (
        <Modal label={t("strategies.delete.ask", { name: labelOf(target) })} role="alertdialog" onClose={() => setDeleting(null)}>
          <div className="strt-dialog">
            <h2 className="h2">{t("strategies.delete.ask", { name: labelOf(target) })}</h2>
            <div className="strt-actions">
              <Button variant="primary" onClick={() => void finishDelete()}>
                {t("strategies.delete.yes")}
              </Button>
              <Button variant="ghost" onClick={() => setDeleting(null)}>
                {t("strategies.cancel")}
              </Button>
            </div>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
