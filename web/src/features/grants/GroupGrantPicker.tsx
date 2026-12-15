/** Explicit resource sharing: owner / selected users+groups / all users. */

import { useEffect, useMemo, useState } from "react";
import { Button, Loading } from "@/components/ui";
import {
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
  | "ticket";

type Visibility = "owner" | "groups" | "all";

const MODES: Array<[Visibility, string]> = [
  ["owner", "仅自己"],
  ["groups", "指定用户 / 分组"],
  ["all", "所有人"],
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
  const principalsQuery = usePrincipals(Boolean(resourceKey));
  const grantsQuery = useResourceGrants(resourceType, resourceKey);
  const save = useSetResourceGrants();
  const [visibility, setVisibility] = useState<Visibility>("owner");
  const [userIds, setUserIds] = useState<string[]>([]);
  const [groupIds, setGroupIds] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [error, setError] = useState<string | null>(null);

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
      const message = "选择至少一个用户或分组";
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
      },
      {
        onSuccess: () => {
          if (visibility === "owner") onNotice?.("已设为仅自己可见");
          else if (visibility === "all") onNotice?.("已共享给所有人（只读）");
          else onNotice?.("已保存分组共享（只读）");
        },
        onError: (cause) => {
          const message = cause instanceof Error ? cause.message : "共享设置失败";
          setError(message);
          onError?.(message);
        },
      },
    );
  }

  const loading = principalsQuery.isLoading || grantsQuery.isLoading;

  return (
    <section className={styles.panel} data-testid="group-grant-picker">
      <div className={styles.head}>
        <b>访问范围</b>
        <span>
          {!resourceKey
            ? "保存后可设置"
            : visibility === "owner"
              ? "仅自己"
              : visibility === "all"
                ? "所有人只读"
                : `已选 ${userIds.length} 个用户 · ${groupIds.length} 个分组`}
        </span>
      </div>

      <div className={styles.modes} role="group" aria-label="访问范围">
        {MODES.map(([mode, label]) => (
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
            {label}
          </button>
        ))}
      </div>

      {!resourceKey ? (
        <p className={styles.empty}>先保存资源，再设置访问范围。</p>
      ) : loading ? (
        <Loading label="载入共享对象…" />
      ) : principalsQuery.isError || grantsQuery.isError ? (
        <p className={styles.error}>共享信息加载失败。</p>
      ) : visibility === "owner" ? (
        <p className={styles.hint}>仅创建者可查看和使用；别人无法通过列表或直链访问。</p>
      ) : visibility === "all" ? (
        <p className={styles.hint}>
          所有已启用用户可只读使用该资源；编辑、删除、再共享仍仅创建者。
        </p>
      ) : (
        <>
          <p className={styles.hint}>
            只有勾选的用户和分组可以只读使用；未勾选的人即使在同一分组也看不到。
          </p>
          {(users.length > 0 || groups.length > 0) ? (
            <input
              className={styles.search}
              type="search"
              placeholder="搜索用户或分组"
              aria-label="搜索共享对象"
              data-testid="group-grant-search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          ) : null}
          {visibleUsers.length > 0 ? (
            <div className={styles.section}>
              <span className={styles.sectionLabel}>用户</span>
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
              <span className={styles.sectionLabel}>分组</span>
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
              {needle ? "没有匹配的用户或分组。" : "还没有可分享的用户或分组。"}
            </p>
          ) : null}
        </>
      )}

      {resourceKey ? (
        <div className={styles.footer}>
          <span className={styles.hint}>共享为只读；不能编辑、删除或再共享。</span>
          <Button
            size="sm"
            data-testid="group-grant-save"
            loading={save.isPending}
            disabled={!canEdit || loading}
            onClick={submit}
          >
            保存共享设置
          </Button>
        </div>
      ) : null}
      {error ? <p className={styles.error}>{error}</p> : null}
    </section>
  );
}
