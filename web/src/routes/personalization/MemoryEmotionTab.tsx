import { Button, Empty, Loading } from "@/components/ui";
import type { Dispatch, SetStateAction } from "react";
import type {
  useCreateEmotion, useEmotionDiary,
} from "@/features/memory/api";
import styles from "./MemoryPanel.module.css";
import { EMOTION_MOODS, formatTime } from "./MemoryPanelShared";

type EmotionEntries = NonNullable<ReturnType<typeof useEmotionDiary>["data"]>["items"];

export function MemoryEmotionTab({
  agentId, emotionMood, setEmotionMood, emotionNote, setEmotionNote,
  createEmotion, emotionsQuery, emotions, setDeletingEmotion, setNotice,
  setError,
}: {
  agentId?: string;
  emotionMood: string;
  setEmotionMood: Dispatch<SetStateAction<string>>;
  emotionNote: string;
  setEmotionNote: Dispatch<SetStateAction<string>>;
  createEmotion: ReturnType<typeof useCreateEmotion>;
  emotionsQuery: ReturnType<typeof useEmotionDiary>;
  emotions: EmotionEntries;
  setDeletingEmotion: Dispatch<SetStateAction<{ entryId: string; note: string } | null>>;
  setNotice: Dispatch<SetStateAction<string | null>>;
  setError: Dispatch<SetStateAction<string | null>>;
}) {
  return (
    <>
      <section className={styles.card}>
        <div className={styles.emotionBanner}>
          <b>这里记录你与 PolyOpus 相处中的情绪和小故事。</b>
          <span>
            目前为手动记录，不会用于常规对话引用；后续可用于周/月小结。
          </span>
        </div>
        <div className={styles.emotionComposer}>
          <div className={styles.moodRow}>
            {EMOTION_MOODS.map(([key, label, emoji]) => (
              <button
                key={key}
                type="button"
                className={`${styles.moodChip} ${
                  emotionMood === key ? styles.moodChipOn : ""
                }`}
                data-testid={`memory-emotion-mood-${key}`}
                onClick={() => setEmotionMood(key)}
              >
                <span>{emoji}</span>{label}
              </button>
            ))}
          </div>
          <textarea
            className={styles.emotionInput}
            data-testid="memory-emotion-note"
            rows={3}
            value={emotionNote}
            placeholder="今天有什么想记下来的？一件小事、一个念头都可以。"
            onChange={(event) => setEmotionNote(event.target.value)}
          />
          <div className={styles.rowFoot}>
            <span className={styles.cardHint}>
              {agentId ? "记录到当前专家" : "记录到账号"}
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              data-testid="memory-emotion-save"
              loading={createEmotion.isPending}
              disabled={!emotionNote.trim()}
              onClick={() => {
                createEmotion.mutate(
                  { mood: emotionMood, note: emotionNote.trim(), agentId },
                  {
                    onSuccess: () => {
                      setEmotionNote("");
                      setNotice("已记录今天的心情");
                    },
                    onError: (err) => setError(
                      err instanceof Error ? err.message : "记录失败",
                    ),
                  },
                );
              }}
            >
              记录今天
            </Button>
          </div>
        </div>
        {emotionsQuery.isLoading ? <Loading label="载入情绪日记…" /> : (
          emotions.length === 0 ? (
            <Empty
              title="暂无数据"
              hint="还没有情绪记录；写下今天的心情试试。"
            />
          ) : (
            <div className={styles.stack}>
              {emotions.map((entry) => {
                const mood = EMOTION_MOODS.find(
                  ([key]) => key === entry.mood,
                );
                return (
                  <article
                    key={entry.entryId}
                    className={styles.emotionEntry}
                    data-testid="memory-emotion-row"
                  >
                    <div className={styles.rowHead}>
                      <span className={styles.emotionMood}>
                        {mood?.[2] ?? "🙂"} {mood?.[1] ?? entry.mood}
                      </span>
                      <span className={styles.meta}>
                        {formatTime(entry.createdAt)}
                      </span>
                      <span className={styles.spacer} />
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="memory-emotion-delete"
                        onClick={() => setDeletingEmotion(entry)}
                      >
                        删除
                      </Button>
                    </div>
                    <p className={styles.rowText}>{entry.note}</p>
                  </article>
                );
              })}
            </div>
          )
        )}
      </section>
    </>
  );
}
