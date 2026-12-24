import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { NAV_GROUPS, NAV_ITEMS, navHref } from "@/app/nav";
import { useSession } from "@/lib/auth/session";
import { hasPermission } from "@/lib/auth/permissions";
import {
  t,
  useLocale,
  type Locale,
  type MessageKey,
} from "@/lib/i18n";
import styles from "./CommandPalette.module.css";

interface Command {
  id: string;
  label?: string;
  labelKey?: MessageKey;
  hint?: string;
  hintKey?: MessageKey;
  path?: string;
  action?: "new-chat";
  permission?: string;
}

const EXTRA_COMMANDS: Command[] = [
  {
    id: "new-chat", labelKey: "shell.newChat", hintKey: "shell.newChatHint",
    action: "new-chat", permission: "chat:write",
  },
  {
    id: "notifications", labelKey: "shell.notifications",
    hintKey: "shell.notificationsHint", path: "/notifications",
  },
  {
    id: "settings", labelKey: "account.settings",
    hintKey: "shell.settingsHint", path: "/settings", permission: "settings:read",
  },
];

function commandsFor(locale: Locale): Command[] {
  const groupLabel = Object.fromEntries(NAV_GROUPS.map((group) => [
    group.key, group.i18nKey ? t(group.i18nKey, locale) : group.label,
  ]));
  const resolvedExtra = EXTRA_COMMANDS.map((command) => ({
    ...command,
    label: command.labelKey ? t(command.labelKey, locale) : command.label,
    hint: command.hintKey ? t(command.hintKey, locale) : command.hint,
  }));
  const navCommands: Command[] = NAV_ITEMS.map((item) => ({
    id: `${item.path}${item.search ?? ""}`,
    label: t(item.i18nKey, locale),
    hint: `${groupLabel[item.group] || t("nav.main", locale)}${
      item.soon ? ` · ${t("nav.planned", locale)}` : ""
    }`,
    path: navHref(item),
    permission: item.permission,
  }));
  return [
    resolvedExtra[0]!,
    ...navCommands,
    ...resolvedExtra.slice(1),
  ];
}

/** Global ⌘K / Ctrl+K palette (prototype command panel). */
export function CommandPalette() {
  const navigate = useNavigate();
  const { user } = useSession();
  const locale = useLocale();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const commands = useMemo(
    () => commandsFor(locale).filter(
      (cmd) => !cmd.permission || hasPermission(user, cmd.permission),
    ),
    [locale, user],
  );
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return commands;
    return commands.filter((cmd) =>
      `${cmd.label ?? ""} ${cmd.hint ?? ""}`.toLowerCase().includes(needle),
    );
  }, [commands, query]);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOpen((value) => !value);
        setQuery("");
        setIndex(0);
      }
      if (event.key === "Escape") setOpen(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (open) {
      const timer = window.setTimeout(() => inputRef.current?.focus(), 0);
      return () => window.clearTimeout(timer);
    }
  }, [open]);

  if (!open) return null;

  function run(command: Command | undefined) {
    if (!command) return;
    setOpen(false);
    if (command.action === "new-chat") navigate("/chat?new=1");
    else if (command.path) navigate(command.path);
  }

  return (
    <div className={styles.overlay} onMouseDown={() => setOpen(false)}>
      <div
        className={styles.panel}
        role="dialog"
        aria-label={t("shell.paletteLabel", locale)}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <input
          ref={inputRef}
          className={styles.input}
          placeholder={t("shell.paletteSearch", locale)}
          value={query}
          onChange={(event) => { setQuery(event.target.value); setIndex(0); }}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              setIndex((value) => Math.min(filtered.length - 1, value + 1));
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              setIndex((value) => Math.max(0, value - 1));
            } else if (event.key === "Enter") {
              event.preventDefault();
              run(filtered[index]);
            }
          }}
        />
        <div className={styles.list}>
          {filtered.length === 0 ? (
            <p className={styles.empty}>{t("shell.paletteEmpty", locale)}</p>
          ) : filtered.map((command, position) => (
            <button
              key={command.id}
              type="button"
              className={`${styles.row} ${position === index ? styles.rowOn : ""}`}
              onMouseEnter={() => setIndex(position)}
              onClick={() => run(command)}
            >
              <span className={styles.label}>{command.label}</span>
              <span className={styles.hint}>{command.hint}</span>
            </button>
          ))}
        </div>
        <div className={styles.footer}>
          <kbd>↑↓</kbd> {t("common.choose", locale)} <kbd>Enter</kbd>{" "}
          {t("common.open", locale)} <kbd>Esc</kbd>{" "}
          {t("common.close", locale)}
        </div>
      </div>
    </div>
  );
}
