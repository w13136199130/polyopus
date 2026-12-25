import { Link } from "react-router";
import { Button, Empty, Loading } from "@/components/ui";
import type { Dispatch, SetStateAction } from "react";
import type { useMemoryEvents } from "@/features/memory/api";
import { memoryKindLabel } from "@/features/memory/api";
import type { useThreads } from "@/features/chat/api";
import { usePersonalizationMemoryT } from "@/lib/personalizationMemoryI18n";
import icons from "@/layouts/icons";
import styles from "./MemoryPanel.module.css";
import { EVENT_LABELS, formatTime } from "./MemoryPanelShared";

type MemoryEventItems = NonNullable<ReturnType<typeof useMemoryEvents>["data"]>["items"];
type ChatThreads = NonNullable<ReturnType<typeof useThreads>["data"]>["items"];

export function MemoryEventsTab({
  eventKind, setEventKind, eventsQuery, eventGroups,
}: {
  eventKind: string;
  setEventKind: Dispatch<SetStateAction<string>>;
  eventsQuery: ReturnType<typeof useMemoryEvents>;
  eventGroups: Array<[string, MemoryEventItems]>;
}) {
  const ct = usePersonalizationMemoryT();
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("整理记录")}</h3>
          <span className={styles.cardHint}>
            {ct("记忆被采纳、忽略或删除的审计时间线。")}
          </span>
          <span className={styles.spacer} />
          <select
            className={styles.select}
            aria-label={ct("整理记录类型")}
            value={eventKind}
            onChange={(event) => setEventKind(event.target.value)}
          >
            <option value="all">{ct("全部记录")}</option>
            <option value="promoted">{ct("采纳")}</option>
            <option value="deleted">{ct("忽略/删除")}</option>
          </select>
        </div>
        {eventsQuery.isLoading ? <Loading label={ct("载入整理记录…")} /> : (
          eventGroups.length === 0 ? (
            <Empty
              title={ct("暂无整理记录")}
              hint={ct("采纳、忽略或删除记忆后会出现在这里。")}
            />
          ) : (
            <div className={styles.timeline}>
              {eventGroups.map(([day, group]) => (
                <section key={day} className={styles.timelineGroup}>
                  <h4>{day}</h4>
                  <div className={styles.stack}>
                    {group.map((event) => (
                      <article
                        key={event.eventId}
                        className={styles.timelineRow}
                        data-testid="memory-event-row"
                      >
                        <span
                          className={`${styles.eventDot} ${
                            event.kind === "deleted"
                              ? styles.eventDotOff : ""
                          }`}
                        />
                        <div className={styles.timelineBody}>
                          <div className={styles.rowHead}>
                            <b>{ct(EVENT_LABELS[event.kind] ?? event.kind)}</b>
                            <span className={styles.kindTag}>
                              {memoryKindLabel(event.atomKind)}
                            </span>
                            <span className={styles.meta}>
                              {formatTime(event.createdAt)}
                            </span>
                          </div>
                          <p className={styles.rowText}>{event.text}</p>
                        </div>
                      </article>
                    ))}
                  </div>
                </section>
              ))}
            </div>
          )
        )}
      </section>
    </>
  );
}

export function MemoryThreadsTab({
  threadQuery, setThreadQuery, setThreadPage, threadsQuery, threads,
  pageThreads, threadPage, threadPageCount, setDeletingThread,
}: {
  threadQuery: string;
  setThreadQuery: Dispatch<SetStateAction<string>>;
  setThreadPage: Dispatch<SetStateAction<number>>;
  threadsQuery: ReturnType<typeof useThreads>;
  threads: ChatThreads;
  pageThreads: ChatThreads;
  threadPage: number;
  threadPageCount: number;
  setDeletingThread: Dispatch<SetStateAction<{ threadId: string; title: string } | null>>;
}) {
  const ct = usePersonalizationMemoryT();
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("对话记录")}</h3>
          <span className={styles.cardHint}>
            {ct("按会话查看你与 PolyOpus 的完整对话。")}
          </span>
          <span className={styles.spacer} />
          <input
            className={styles.search}
            type="search"
            aria-label={ct("搜索会话")}
            placeholder={ct("搜索会话标题或 ID")}
            value={threadQuery}
            onChange={(event) => {
              setThreadQuery(event.target.value);
              setThreadPage(0);
            }}
          />
          <Button
            size="sm"
            variant="outline"
            loading={threadsQuery.isFetching}
            onClick={() => void threadsQuery.refetch()}
          >
            {ct("刷新")}
          </Button>
        </div>
        {threadsQuery.isLoading ? <Loading label={ct("载入对话记录…")} /> : (
          pageThreads.length === 0 ? (
            <Empty
              title={ct("暂无对话记录")}
              hint={ct("开始一次对话后会出现在这里。")}
            />
          ) : (
            <>
              <div className={styles.tableWrap}>
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>{ct("会话 ID")}</th>
                      <th>{ct("标题")}</th>
                      <th>{ct("来源")}</th>
                      <th>{ct("最近活跃")}</th>
                      <th>{ct("创建时间")}</th>
                      <th>{ct("操作")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pageThreads.map((thread) => (
                      <tr key={thread.threadId} data-testid="memory-thread-row">
                        <td><code>{thread.threadId}</code></td>
                        <td>{thread.title}</td>
                        <td
                          data-testid="memory-thread-source"
                          title={thread.sourceLabel
                            ?? thread.source ?? ct("未知来源")}
                        >
                          {thread.sourceLabel ?? thread.source ?? "—"}
                        </td>
                        <td>{formatTime(new Date((thread.lastMessageAt || thread.createdAt) * 1000).toISOString())}</td>
                        <td>{formatTime(new Date(thread.createdAt * 1000).toISOString())}</td>
                        <td>
                          <Link
                            className={styles.threadAction}
                            to={`/chat?threadId=${thread.threadId}`}
                            title={ct("打开会话")}
                          >
                            <svg viewBox="0 0 24 24" aria-hidden="true">
                              <path d={icons.chat} />
                            </svg>
                          </Link>
                          <button
                            type="button"
                            className={`${styles.threadAction} ${styles.threadDanger}`}
                            title={ct("删除会话")}
                            data-testid="memory-thread-delete"
                            onClick={() => setDeletingThread(thread)}
                          >
                            <svg viewBox="0 0 24 24" aria-hidden="true">
                              <path d={icons.trash} />
                            </svg>
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className={styles.pager}>
                <span>
                  {ct("共 {n} 条会话", { n: threads.length })}
                </span>
                <span className={styles.spacer} />
                <Button
                  size="sm"
                  variant="outline"
                  disabled={threadPage === 0}
                  onClick={() => setThreadPage((page) => Math.max(0, page - 1))}
                >
                  {ct("上一页")}
                </Button>
                <span>{threadPage + 1} / {threadPageCount}</span>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={threadPage + 1 >= threadPageCount}
                  onClick={() => setThreadPage((page) => Math.min(threadPageCount - 1, page + 1))}
                >
                  {ct("下一页")}
                </Button>
              </div>
            </>
          )
        )}
      </section>
    </>
  );
}
