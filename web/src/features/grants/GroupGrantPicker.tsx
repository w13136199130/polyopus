/** Read-only sharing to user groups (owner only). */

import { useEffect, useMemo, useState } from "react";
import { Loading } from "@/components/ui";
import {
  useGroupOptions,
  useResourceGrants,
  useSetResourceGrants,
} from "./api";
import styles from "./GroupGrantPicker.module.css";

export type GrantResourceType =
  | "agent"
  | "connector"
  | "skill_pack"
  | "knowledge_base";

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
  const optionsQuery = useGroupOptions(Boolean(resourceKey));
  const grantsQuery = useResourceGrants(resourceType, resourceKey);
  const save = useSetResourceGrants();
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const options = useMemo(
    () => optionsQuery.data?.items ?? [],
    [optionsQuery.data],
  );

  useEffect(() => {
    if (!grantsQuery.data) return;
    setSelected(grantsQuery.data.items.map((item) => item.groupId));
  }, [grantsQuery.data]);

  function toggle(groupId: string, checked: boolean) {
    if (!resourceKey || !canEdit) return;
    const previous = selected;
    const next = checked
      ? [...selected, groupId]
      : selected.filter((id) => id !== groupId);
    setSelected(next);
    setError(null);
    save.mutate(
      { resourceType, resourceKey, groupIds: next },
      {
        onSuccess: () => onNotice?.(
          checked ? "已共享给分组（只读）" : "已取消该分组的共享",
        ),
        onError: (cause) => {
          setSelected(previous);
          const message = cause instanceof Error ? cause.message : "共享设置失败";
          setError(message);
          onError?.(message);
        },
      },
    );
  }

  return (
    <section className={styles.panel} data-testid="group-grant-picker">
      <div className={styles.head}>
        <b>共享给分组</b>
        <span>
          {resourceKey ? `${selected.length} 个分组` : "保存后可设置"}
        </span>
      </div>
      <p className={styles.hint}>
        分组内成员可只读使用该资源；编辑、删除仍仅限创建者。
      </p>
      {!resourceKey ? (
        <p className={styles.empty}>先保存资源，再选择共享分组。</p>
      ) : optionsQuery.isLoading || grantsQuery.isLoading ? (
        <Loading label="载入分组…" />
      ) : optionsQuery.isError || grantsQuery.isError ? (
        <p className={styles.error}>分组共享信息加载失败。</p>
      ) : options.length === 0 ? (
        <p className={styles.empty}>
          还没有用户分组，请联系管理员在「用户管理 / 用户分组」创建。
        </p>
      ) : (
        <div className={styles.options}>
          {options.map((group) => (
            <label key={group.groupId} className={styles.option}>
              <input
                type="checkbox"
                data-testid={`group-grant-${group.groupId}`}
                checked={selected.includes(group.groupId)}
                disabled={!canEdit || save.isPending}
                onChange={(event) => toggle(group.groupId, event.target.checked)}
              />
              {group.name}
            </label>
          ))}
        </div>
      )}
      {error ? <p className={styles.error}>{error}</p> : null}
    </section>
  );
}
