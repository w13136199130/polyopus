import { afterEach, describe, expect, it, vi } from "vitest";
import { bindTransport, ChatStreamStore } from "./streamStore";
import { createSseTransport } from "@/lib/stream/sseTransport";
import type { EventFrame } from "@/lib/stream/transport";

function frame(seq: number, type: string, extra?: Partial<EventFrame>): EventFrame {
  return { seq, type, ts: seq, turnId: "tu_1", payload: {}, ...extra };
}

function delta(seq: number, text: string, turnId = "tu_1"): EventFrame {
  return frame(seq, "message.delta", {
    turnId,
    payload: { text },
  });
}

let store: ChatStreamStore;

afterEach(() => {
  vi.useRealTimers();
  store?.flush();
});

describe("ChatStreamStore", () => {
  it("optimistic -> ack -> streaming -> finished clears live text", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p1", "你好");
    expect(store.getSnapshot().status).toBe("optimistic");
    expect(store.getSnapshot().pendingUser?.content).toBe("你好");

    store.ack("tu_1");
    expect(store.getSnapshot().status).toBe("streaming");
    expect(store.getSnapshot().pendingUser).toBeNull();

    store.ingest(delta(1, "回"));
    store.ingest(delta(2, "复"));
    store.flush();
    expect(store.getSnapshot().text).toBe("回复");

    store.ingest(frame(3, "turn.finished"));
    expect(store.getSnapshot().status).toBe("finished");
    expect(store.getSnapshot().text).toBe("");
    expect(store.getSnapshot().turnId).toBe("tu_1");
  });

  it("message.completed overwrites accumulated deltas (authoritative blocks)", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "x");
    store.ack("tu_1");
    store.ingest(delta(1, "部分文"));
    store.ingest(delta(2, "本…"));
    store.ingest(
      frame(3, "message.completed", {
        payload: { blocks: [{ type: "text", text: "最终全文" }] },
      }),
    );
    store.flush();
    expect(store.getSnapshot().text).toBe("最终全文");
  });

  it("keeps finish_reason=length until the next turn starts", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "x");
    store.ack("tu_1");
    store.ingest(delta(1, "半句"));
    store.ingest(frame(2, "message.completed", {
      payload: {
        blocks: [{ type: "text", text: "半句" }],
        finish_reason: "length",
      },
    }));
    store.flush();
    expect(store.getSnapshot().finishReason).toBe("length");

    store.ingest(frame(3, "turn.finished", {
      payload: { status: "completed", finish_reason: "length" },
    }));
    expect(store.getSnapshot().status).toBe("finished");
    // The history query may still be one beat behind; keep the reason around.
    expect(store.getSnapshot().finishReason).toBe("length");

    store.beginOptimistic("p2", "继续");
    expect(store.getSnapshot().finishReason).toBe("");
  });

  it("reasoning streams separately and ends up folded into the answer turn", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "hi");
    store.ack("tu_1");
    store.ingest(frame(1, "message.reasoning", { payload: { text: "先看" } }));
    store.ingest(frame(2, "message.reasoning", { payload: { text: "再答" } }));
    expect(store.getSnapshot().reasoning).toBe("先看再答");
    store.ingest(delta(3, "答案"));
    store.ingest(
      frame(4, "message.completed", {
        payload: {
          blocks: [
            { type: "reasoning", text: "先确认" },
            { type: "text", text: "最终答案" },
          ],
        },
      }),
    );
    store.flush();
    expect(store.getSnapshot().text).toBe("最终答案");
    expect(store.getSnapshot().reasoning).toBe("先确认");
    store.ingest(frame(5, "turn.finished"));
    expect(store.getSnapshot().reasoning).toBe("");
  });

  it("approval.requested pauses; approval.resumed returns to streaming", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "写文件");
    store.ack("tu_1");
    store.ingest(frame(1, "approval.requested"));
    expect(store.getSnapshot().status).toBe("waiting_approval");
    store.ingest(frame(2, "turn.resumed"));
    expect(store.getSnapshot().status).toBe("streaming");
  });

  it("drops optimistic-race frames without advancing the cursor so ack can replay", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "第一问");
    // A frame from the new turn reaches the live connection before the POST
    // ack resolves. It must not paint yet, and the cursor must stay behind it.
    store.ingest(delta(5, "早到的字", "tu_new"));
    store.flush();
    expect(store.getSnapshot().text).toBe("");
    expect(store.getSnapshot().lastEventSeq).toBe(0);

    store.ack("tu_new");
    // The reconnect starts from the pre-send cursor: the same seq replays.
    store.ingest(delta(5, "早到的字", "tu_new"));
    store.flush();
    expect(store.getSnapshot().text).toBe("早到的字");
  });

  it("coalesces reasoning paints on the same 50ms timer as text", () => {
    vi.useFakeTimers();
    store = new ChatStreamStore();
    store.beginOptimistic("p", "x");
    store.ack("tu_1");

    const seen: string[] = [];
    store.subscribe(() => seen.push(store.getSnapshot().reasoning));

    store.ingest(frame(1, "message.reasoning", { payload: { text: "先看" } }));
    store.ingest(frame(2, "message.reasoning", { payload: { text: "再答" } }));
    expect(seen).toEqual([]);

    vi.advanceTimersByTime(50);
    expect(seen).toEqual(["先看再答"]);
  });

  it("beginTracking pins the replay cursor after the requeue event", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "旧问题");
    store.ack("tu_1");
    store.ingest(delta(11, "旧回答"));
    store.flush();
    store.ingest(frame(12, "turn.finished"));
    expect(store.getSnapshot().status).toBe("finished");

    store.beginTracking("tu_1", 50);
    expect(store.getSnapshot()).toMatchObject({
      turnId: "tu_1", status: "streaming", text: "", lastEventSeq: 50,
    });
    // Earlier attempts of the same turn_id must not replay into the bubble.
    store.ingest(delta(49, "旧尝试"));
    store.ingest(delta(51, "新回答"));
    store.flush();
    expect(store.getSnapshot().text).toBe("新回答");
  });

  it("keeps streaming while a thinking model has no text delta yet", () => {
    store = new ChatStreamStore();
    store.beginTracking("tu_1", 10);
    store.ingest(frame(11, "message.reasoning", { payload: { text: "思考" } }));
    store.flush();
    expect(store.getSnapshot().status).toBe("streaming");
    expect(store.getSnapshot().reasoning).toBe("思考");
    store.ingest(delta(12, "答案"));
    store.flush();
    expect(store.getSnapshot().text).toBe("答案");
  });

  it("ignores foreign turns (replayed history) but still tracks seq", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "hi");
    store.ack("tu_1");
    store.ingest(delta(1, "旧轮文本", "tu_OLD"));
    store.ingest(delta(2, "新文本"));
    store.flush();
    expect(store.getSnapshot().text).toBe("新文本");
    expect(store.getSnapshot().lastEventSeq).toBe(2);
  });

  it("rollback withdraws the bubble and returns the text", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p1", "没发出去的话");
    expect(store.rollback()).toBe("没发出去的话");
    expect(store.getSnapshot().status).toBe("idle");
    expect(store.getSnapshot().pendingUser).toBeNull();
  });

  it("coalesces text paints on a 50ms timer and flush() forces them", () => {
    vi.useFakeTimers();
    store = new ChatStreamStore();
    store.beginOptimistic("p", "x");
    store.ack("tu_1");

    const seen: string[] = [];
    store.subscribe(() => seen.push(store.getSnapshot().text));

    store.ingest(delta(1, "a"));
    store.ingest(delta(2, "b"));
    store.ingest(delta(3, "c"));
    // no paint yet: all three deltas coalesce
    expect(seen).toEqual([]);

    vi.advanceTimersByTime(50);
    expect(seen).toEqual(["abc"]); // exactly one paint

    store.ingest(delta(4, "d"));
    store.flush();
    expect(seen).toEqual(["abc", "abcd"]);
  });

  it("retryable stream error keeps text and retry() returns to streaming", () => {
    store = new ChatStreamStore();
    store.beginOptimistic("p", "问");
    store.ack("tu_1");
    store.ingest(delta(1, "已生成半句"));
    store.ingest(frame(2, "error", {
      payload: { code: "STREAM_ERROR", message: "连接中断", retryable: true },
    }));
    expect(store.getSnapshot().status).toBe("error");
    expect(store.getSnapshot().text).toBe("已生成半句");
    expect(store.getSnapshot().error).toMatchObject({
      code: "STREAM_ERROR", retryable: true,
    });
    expect(store.getSnapshot().lastEventSeq).toBe(2);
    expect(store.retry()).toBe(true);
    expect(store.getSnapshot().status).toBe("streaming");
    expect(store.getSnapshot().error).toBeNull();
    expect(store.getSnapshot().text).toBe("已生成半句");
  });

  it("non-retryable error and failed turn.finished become failed without rollback", () => {
    store = new ChatStreamStore();
    store.beginTracking("tu_1");
    store.ingest(delta(1, "部分输出"));
    store.ingest(frame(2, "error", {
      payload: { code: "MODEL_NOT_CONFIGURED", message: "模型未配置", retryable: false },
    }));
    expect(store.getSnapshot().status).toBe("failed");
    expect(store.getSnapshot().text).toBe("部分输出");
    expect(store.getSnapshot().error?.retryable).toBe(false);
    expect(store.retry()).toBe(false);

    store = new ChatStreamStore();
    store.beginTracking("tu_2");
    store.ingest(delta(1, "另一轮", "tu_2"));
    store.ingest(frame(2, "turn.finished", {
      turnId: "tu_2",
      payload: { status: "failed", message: "执行失败" },
    }));
    expect(store.getSnapshot().status).toBe("failed");
    expect(store.getSnapshot().error?.message).toBe("执行失败");
    expect(store.getSnapshot().text).toBe("另一轮");
  });

  it("idle store ignores frames entirely", () => {
    store = new ChatStreamStore();
    store.ingest(delta(1, "ghost"));
    expect(store.getSnapshot().text).toBe("");
    expect(store.getSnapshot().lastEventSeq).toBe(0);
  });
});

describe("bindTransport", () => {
  it("unsubscribes cleanly (no throw after off)", () => {
    const store2 = new ChatStreamStore();
    const transport = createSseTransport();
    const off = bindTransport(transport, store2);
    expect(() => off()).not.toThrow();
    transport.close();
  });
});
