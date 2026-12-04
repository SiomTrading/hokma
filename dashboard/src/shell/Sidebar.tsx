import { Fragment, useEffect, useRef, useState } from "react";
import { isFirefox, useSessionInfo } from "@/api";
import { IconButton, Input, Isotype, NavItem, NavLink } from "@/design";
import { useI18n } from "@/i18n";
import { ShutdownDialog } from "@/screens/system/ShutdownDialog";
import { SIDEBAR_SCREENS, BUILTIN_SCREENS } from "./screens";
import { Slot } from "./Slot";
import { formatShortcut, formatShortcutCompact, getShortcut, isMac } from "./shortcuts";
import { useSidebarDensity } from "./sidebarDensity";
import { isPlainClick } from "./links";
import { useShell } from "./store";

export function Sidebar() {
  const { t } = useI18n();
  const shell = useShell();
  const [confirmingShutdown, setConfirmingShutdown] = useState(false);
  const session = useSessionInfo();
  // A new browser tab enters by itself only where Hokma remembers the session (not Firefox, not private mode).
  const canOpenInTab = !isFirefox() && !session.storageUnavailable;
  const activeScreen = shell.tabs.find((tab) => tab.key === shell.activeKey)?.screen;
  const sideRef = useRef<HTMLElement>(null);
  const density = useSidebarDensity(sideRef);
  const compact = shell.layout.sidebar === 1;
  // Narrow window: the menu is a column of icons, so Search opens the full menu on top of the screen (Esc or a pick closes it).
  const [peek, setPeek] = useState(false);
  useEffect(() => {
    if (!peek) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !sideRef.current?.contains(event.target as Node)) setPeek(false);
    };
    document.addEventListener("keydown", close);
    document.addEventListener("pointerdown", close);
    return () => {
      document.removeEventListener("keydown", close);
      document.removeEventListener("pointerdown", close);
    };
  }, [peek]);
  const openSearch = () => {
    if (window.matchMedia("(max-width: 899px)").matches) {
      setPeek(true);
      requestAnimationFrame(() => document.getElementById("sidebar-search")?.focus());
    } else shell.focusSearch();
  };

  return (
    <aside
      ref={sideRef}
      className={peek ? "side peek" : "side"}
      data-density={density}
      aria-label={t("nav.menu")}
      onClick={(event) => {
        if (peek && (event.target as Element).closest(".nav:not(.side-search-btn), .conv, .chat-conv a")) setPeek(false);
      }}
    >
      <div className="brand">
        <Isotype size={30} className="brand-mark" />
        <div className="hide-c" style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
          <span className="brand-name">HOKMA</span>
          <span className="brand-sub">
            <Slot name="brand.subtitle" />
          </span>
        </div>
        <IconButton
          icon={compact ? "chevronRight" : "chevronLeft"}
          className="brand-toggle"
          label={t(compact ? "sidebar.expand" : "sidebar.compress")}
          title={`${t(compact ? "sidebar.expand" : "sidebar.compress")} (${formatShortcutCompact(getShortcut("sidebar"))})`}
          aria-expanded={!compact}
          onClick={shell.toggleCompact}
        />
      </div>
      <NavLink
        icon="plus"
        label={t("nav.newChat")}
        href="#/chat/new"
        title={t(canOpenInTab ? "nav.newChatTitle" : "nav.newChatTitlePlain", { mod: isMac() ? "Cmd" : "Ctrl" })}
        kbd={formatShortcut(getShortcut("newChat"))}
        onClick={(event) => {
          if (!isPlainClick(event)) return; // wheel, Ctrl, Cmd or Shift: the browser opens it in another tab
          event.preventDefault();
          shell.newConversation();
        }}
      />
      <NavItem icon="search" className="side-search-btn" label={t("sidebar.search")} title={t("sidebar.search")} onClick={openSearch} />
      <div className="sep" />
      {SIDEBAR_SCREENS.map((id) => {
        const meta = BUILTIN_SCREENS[id]!;
        return (
          <Fragment key={id}>
            <NavItem
              icon={meta.icon}
              label={t(meta.navKey)}
              active={activeScreen === id}
              title={t(meta.navKey)}
              onClick={() => shell.openScreen(id)}
            />
            {id === "desks" ? <Slot name="sidebar.desks" /> : null}
          </Fragment>
        );
      })}
      <div className="sep side-recents-sep" />
      <div className="hide-c side-scroll">
        <label htmlFor="sidebar-search" className="sr-only">
          {t("sidebar.search")}
        </label>
        <Input
          id="sidebar-search"
          type="search"
          className="side-search"
          style={{ minHeight: 34, fontSize: 12 }}
          placeholder={t("sidebar.search")}
          value={shell.sidebarQuery}
          onChange={(event) => shell.setSidebarQuery(event.target.value)}
        />
        <div className="side-list">
          <Slot name="sidebar.conversations" query={shell.sidebarQuery} />
        </div>
      </div>
      <div className="sep" />
      <NavItem icon="learn" iconSize={16} label={t("nav.learn")} title={t("nav.learn")} active={activeScreen === "learn"} onClick={() => shell.openScreen("learn")} />
      <NavItem icon="settings" iconSize={16} label={t("nav.settings")} title={t("nav.settings")} onClick={() => shell.openSettings()} />
      <NavItem icon="power" iconSize={16} label={t("nav.shutdown")} title={t("nav.shutdown")} onClick={() => setConfirmingShutdown(true)} />
      {confirmingShutdown ? (
        <ShutdownDialog
          withSession
          onClose={() => setConfirmingShutdown(false)}
          onError={(text) => shell.toast({ tone: "bad", text })}
        />
      ) : null}
    </aside>
  );
}
