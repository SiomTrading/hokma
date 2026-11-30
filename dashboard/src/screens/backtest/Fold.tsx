import { createContext, useContext, useState } from "react";
import type { ReactNode } from "react";

/** True inside a Fold: the block under it drops its own heading, because the summary of the fold already names it. */
export const InFold = createContext(false);
export const useInFold = () => useContext(InFold);

interface FoldProps {
  title: string;
  /** Short id used by the tests. */
  name: string;
  children: ReactNode;
  /** Controlled use: the parent decides whether it is open (the thresholds editor closes itself). */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

/** A closed drawer (SPEC-064 2.6). What is inside is not mounted until the owner opens it, so nothing is read or drawn before it is asked for. */
export function Fold({ title, name, children, open: controlled, onOpenChange }: FoldProps) {
  const [own, setOwn] = useState(false);
  const open = controlled ?? own;
  return (
    <details
      className="bt-fold"
      data-fold={name}
      open={open}
      onToggle={(event) => {
        const next = (event.currentTarget as HTMLDetailsElement).open;
        if (next === open) return;
        setOwn(next);
        onOpenChange?.(next);
      }}
    >
      <summary className="bt-fold-title">{title}</summary>
      {open ? (
        <InFold.Provider value={true}>
          <div className="bt-fold-body">{children}</div>
        </InFold.Provider>
      ) : null}
    </details>
  );
}
