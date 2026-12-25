/** Explicit resource sharing: owner / selected users+groups / all users. */

import { useEffect, useMemo, useState } from "react";
import { Button, Loading } from "@/components/ui";
import { getLocale, t, useT, type MessageKey } from "@/lib/i18n";
import {
  useGrantAccessDiagnostics,
  usePrincipals,
  useResourceGrants,
  useSetResourceGrants,
} from "./api";
import styles from "./GroupGrantPicker.module.css";

export type GrantResourceType =
  | "agent"
  | "connector"
  | "skill_pack"
  | "knowledge_base"
  | "channel"
  | "thread"
  | "ticket"
  | "source"
  | "cron_job";

type Visibility = "owner" | "groups" | "all";

function toLocalInput(ts: number | null | undefined): string {
  if (!ts) return "";
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromLocalInput(value: string): number | null {
  if (!value) return null;
  const ms = new Date(value).getTime();
  if (Number.isNaN(ms)) return null;
  return Math.floor(ms / 1000);
}

function accessLabel(level: string): string {
  const locale = getLocale();
  return level === "owner"
    ? t("grant.access.owner", locale)
    : level === "write"
      ? t("grant.access.write", locale)
      : t("grant.access.read", locale);
}

function reasonLabel(reason: {
  kind: string;
  groupName?: string;
}): string {
  const locale = getLocale();
  if (reason.kind === "owner") return t("grant.reason.owner", locale);
  if (reason.kind === "all") return t("grant.reason.all", locale);
  if (reason.kind === "user_grant") return t("grant.reason.user", locale);
  if (reason.kind === "group_grant") {
    return t("grant.reason.group", locale, { name: reason.groupName ?? "" });
  }
  if (reason.kind === "assignee") return t("grant.reason.assignee", locale);
  return reason.kind;
}

const MODES: Array<[Visibility, MessageKey]> = [
  ["owner", "grant.mode.owner"],
  ["groups", "grant.mode.groups"],
  ["all", "grant.mode.all"],
];

export function GroupGrantPicker({
  resourceType,
  resourceKey,
  canEdit,
  onNotice,
  onError,
}: {
  resourceType: GrantResourceType;
  resourceKey: string | null;
  canEdit: boolean;
  onNotice?: (message: string) => void;
  onError?: (message: string) => void;
}) {
  const tr = useT();
  const principalsQuery = usePrincipals(Boolean(resourceKey));
  const grantsQuery = useResourceGrants(resourceType, resourceKey);
  const save = useSetResourceGrants();
  const [visibility, setVisibility] = useState<Visibility>("owner");
  const [userIds, setUserIds] = useState<string[]>([]);
  const [groupIds, setGroupIds] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [expiresInput, setExpiresInput] = useState("");
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const diagnosticsQuery = useGrantAccessDiagnostics(
    resourceType,
    resourceKey,
    Boolean(resourceKey) && canEdit && showDiagnostics,
  );

  const users = useMemo(
    () => principalsQuery.data?.users ?? [],
    [principalsQuery.data],
  );
  const groups = useMemo(
    () => principalsQuery.data?.groups ?? [],
    [principalsQuery.data],
  );

  useEffect(() => {
    const data = grantsQuery.data;
    if (!data) return;
    setVisibility(data.visibility);
    setUserIds(data.items
      .filter((item) => item.principalType === "user")
      .map((item) => item.principalId));
    setGroupIds(data.items
      .filter((item) => item.principalType === "group")
      .map((item) => item.principalId));
    const expiry = data.items.find((item) => item.expiresAt)?.expiresAt ?? null;
    setExpiresInput(toLocalInput(expiry));
  }, [grantsQuery.data]);

  const needle = search.trim().toLowerCase();
  const visibleUsers = useMemo(() => {
    if (!needle) return users;
    return users.filter((user) => (
      `${user.username} ${user.displayName}`.toLowerCase().includes(needle)
    ));
  }, [needle, users]);
  const visibleGroups = useMemo(() => {
    if (!needle) return groups;
    return groups.filter((group) => group.name.toLowerCase().includes(needle));
  }, [needle, groups]);

  function toggleUser(userId: string, checked: boolean) {
    setUserIds((current) => (
      checked
        ? [...new Set([...current, userId])]
        : current.filter((id) => id !== userId)
    ));
    setError(null);
  }

  function toggleGroup(groupId: string, checked: boolean) {
    setGroupIds((current) => (
      checked
        ? [...new Set([...current, groupId])]
        : current.filter((id) => id !== groupId)
    ));
    setError(null);
  }

  function submit() {
    if (!resourceKey || !canEdit) return;
    if (visibility === "groups" && userIds.length === 0 && groupIds.length === 0) {
      const message = tr("grant.selectRequired");
      setError(message);
      onError?.(message);
      return;
    }
    setError(null);
    save.mutate(
      {
        resourceType,
        resourceKey,
        visibility,
        userIds: visibility === "groups" ? userIds : [],
        groupIds: visibility === "groups" ? groupIds : [],
        expiresAt: visibility === "groups" ? fromLocalInput(expiresInput) : null,
      },
      {
        onSuccess: () => {
          if (visibility === "owner") onNotice?.(tr("grant.savedOwner"));
          else if (visibility === "all") onNotice?.(tr("grant.savedAll"));
          else onNotice?.(tr("grant.savedGroups"));
        },
        onError: (cause) => {
          const message = cause instanceof Error
            ? cause.message
            : tr("grant.saveFailed");
          setError(message);
          onError?.(message);
        },
      },
    );
  }

  const loading = principalsQuery.isLoading || grantsQuery.isLoading;
  const expiredCount = (grantsQuery.data?.items ?? []).filter(
    (item) => item.expired,
  ).length;

  return (
    <section className={styles.panel} data-testid="group-grant-picker">
      <div className={styles.head}>
        <b>{tr("grant.accessScope")}</b>
        <span>
          {!resourceKey
            ? tr("grant.afterSave")
            : visibility === "owner"
              ? tr("grant.mode.owner")
              : visibility === "all"
                ? tr("grant.access.read")
                : tr("grant.selected", {
                  users: userIds.length,
                  groups: groupIds.length,
                })}
        </span>
      </div>

      <div className={styles.modes} role="group" aria-label={tr("grant.accessScope")}>
        {MODES.map(([mode, labelKey]) => (
          <button
            key={mode}
            type="button"
            className={`${styles.mode} ${visibility === mode ? styles.modeOn : ""}`}
            data-testid={`group-grant-mode-${mode}`}
            aria-pressed={visibility === mode}
            disabled={!canEdit || !resourceKey || loading}
            onClick={() => {
              setVisibility(mode);
              setError(null);
              if (mode !== "groups") {
                setUserIds([]);
                setGroupIds([]);
              }
            }}
          >
            {tr(labelKey)}
          </button>
        ))}
      </div>

      {!resourceKey ? (
        <p className={styles.empty}>{tr("grant.saveFirst")}</p>
      ) : loading ? (
        <Loading label={tr("grant.loading")} />
      ) : principalsQuery.isError || grantsQuery.isError ? (
        <p className={styles.error}>{tr("grant.loadError")}</p>
      ) : visibility === "owner" ? (
        <p className={styles.hint}>{tr("grant.ownerHint")}</p>
      ) : visibility === "all" ? (
        <p className={styles.hint}>{tr("grant.allHint")}</p>
      ) : (
        <>
          <p className={styles.hint}>{tr("grant.groupsHint")}</p>
          <div className={styles.expiryRow}>
            <label htmlFor={`expires-${resourceType}-${resourceKey}`}>
              {tr("grant.expiry")}
              <input
                id={`expires-${resourceType}-${resourceKey}`}
                type="datetime-local"
                data-testid="group-grant-expires"
                value={expiresInput}
                disabled={!canEdit || save.isPending}
                onChange={(event) => setExpiresInput(event.target.value)}
              />
            </label>
            {expiresInput ? (
              <button
                type="button"
                className={styles.clearExpiry}
                disabled={!canEdit || save.isPending}
                onClick={() => setExpiresInput("")}
              >
                {tr("grant.clear")}
              </button>
            ) : null}
          </div>
          <p className={styles.hint}>{tr("grant.expiryHint")}</p>
          {expiredCount > 0 ? (
            <p className={styles.warn} data-testid="group-grant-expired-note">
              {tr("grant.expiredNote", { n: expiredCount })}
            </p>
          ) : null}
          {(users.length > 0 || groups.length > 0) ? (
            <input
              className={styles.search}
              type="search"
              placeholder={tr("grant.searchPlaceholder")}
              aria-label={tr("grant.searchAria")}
              data-testid="group-grant-search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          ) : null}
          {visibleUsers.length > 0 ? (
            <div className={styles.section}>
              <span className={styles.sectionLabel}>{tr("grant.users")}</span>
              <div className={styles.options}>
                {visibleUsers.map((user) => (
                  <label key={user.userId} className={styles.option}>
                    <input
                      type="checkbox"
                      data-testid={`group-grant-user-${user.userId}`}
                      checked={userIds.includes(user.userId)}
                      disabled={!canEdit || save.isPending}
                      onChange={(event) => toggleUser(user.userId, event.target.checked)}
                    />
                    <span>{user.displayName}</span>
                    <small>@{user.username}</small>
                  </label>
                ))}
              </div>
            </div>
          ) : null}
          {visibleGroups.length > 0 ? (
            <div className={styles.section}>
              <span className={styles.sectionLabel}>{tr("grant.groups")}</span>
              <div className={styles.options}>
                {visibleGroups.map((group) => (
                  <label key={group.groupId} className={styles.option}>
                    <input
                      type="checkbox"
                      data-testid={`group-grant-${group.groupId}`}
                      checked={groupIds.includes(group.groupId)}
                      disabled={!canEdit || save.isPending}
                      onChange={(event) => toggleGroup(group.groupId, event.target.checked)}
                    />
                    {group.name}
                  </label>
                ))}
              </div>
            </div>
          ) : null}
          {visibleUsers.length === 0 && visibleGroups.length === 0 ? (
            <p className={styles.empty}>
              {needle ? tr("grant.noMatch") : tr("grant.noOptions")}
            </p>
          ) : null}
        </>
      )}

      {resourceKey && canEdit ? (
        <div className={styles.diagnostics}>
          <button
            type="button"
            className={styles.diagnoseBtn}
            data-testid="group-grant-diagnostics"
            onClick={() => setShowDiagnostics((value) => !value)}
          >
            {showDiagnostics
              ? tr("grant.hideDiagnostics")
              : tr("grant.showDiagnostics")}
          </button>
          {showDiagnostics ? (
            diagnosticsQuery.isLoading ? (
              <Loading label={tr("grant.diagnosticsLoading")} />
            ) : diagnosticsQuery.isError ? (
              <p className={styles.error}>{tr("grant.diagnosticsError")}</p>
            ) : (
              <ul className={styles.accessList} data-testid="grant-diagnostics-list">
                {(diagnosticsQuery.data?.users ?? []).map((item) => (
                  <li key={item.userId} className={styles.accessItem}>
                    <span className={styles.accessHead}>
                      <b>{item.displayName}</b>
                      <small>@{item.username}</small>
                      <em>{accessLabel(item.access)}</em>
                    </span>
                    <span className={styles.accessReasons}>
                      {item.reasons.map((reason, index) => (
                        <span key={`${reason.kind}-${reason.grantId ?? index}`}>
                          {reasonLabel(reason)}
                        </span>
                      ))}
                    </span>
                  </li>
                ))}
                {(diagnosticsQuery.data?.users ?? []).length === 0 ? (
                  <li className={styles.empty}>{tr("grant.noAccessUsers")}</li>
                ) : null}
              </ul>
            )
          ) : null}
        </div>
      ) : null}

      {resourceKey ? (
        <div className={styles.footer}>
          <span className={styles.hint}>{tr("grant.readOnlyHint")}</span>
          <Button
            size="sm"
            data-testid="group-grant-save"
            loading={save.isPending}
            disabled={!canEdit || loading}
            onClick={submit}
          >
            {tr("grant.save")}
          </Button>
        </div>
      ) : null}
      {error ? <p className={styles.error}>{error}</p> : null}
    </section>
  );
}
