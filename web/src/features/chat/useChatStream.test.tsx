import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { threads } from "@/lib/api/endpoints";
import type { EventFrame, StreamTransport, TransportState } from "@/lib/stream/transport";
import { useChatStream } from "./useChatStream";

const fake = vi.hoisted(() => {
  type FrameCb = (frame: { seq: number; type: string; ts: number; turnId?: string; threadId?: string; payload?: Record<string, unknown> }) => void;
  type StateCb = (state: "connecting" | "open" | "reconnecting" | "closed" | "error" | "unauthorized") => void;
  type GapCb = (from: number, to: number) => void;
  const frameCbs = new Set<FrameCb>();
  const stateCbs = new Set<StateCb>();
  const gapCbs = new Set<GapCb>();
  const connects: Array<{ threadId: string; afterSeq: number; signal: AbortSignal }> = [];
  let closes = 0;
  const transport: StreamTransport = {
    connect(input) {
      connects.push(input);
    },
    close() {
      closes += 1;
    },
    onFrame(cb) {
      frameCbs.add(cb as FrameCb);
      return () => frameCbs.delete(cb as FrameCb);
    },
    onState(cb) {
      stateCbs.add(cb as StateCb);
      return () => stateCbs.delete(cb as StateCb);
    },
    onGap(cb) {
      gapCbs.add(cb as GapCb);
      return () => gapCbs.delete(cb as GapCb);
    },
    lastSeq() {
      return 0;
    },
  };
  return {
    transport,
    connects,
    frameCbs,
    stateCbs,
    gapCbs,
    get closes() {
      return closes;
    },
    reset() {
      frameCbs.clear();
      stateCbs.clear();
      gapCbs.clear();
      connects.length = 0;
      closes = 0;
    },
    emitFrame(frame: EventFrame) {
      for (const cb of frameCbs) cb(frame);
    },
    emitState(state: TransportState) {
      for (const cb of stateCbs) cb(state);
    },
  };
});

vi.mock("@/lib/stream/sseTransport", () => ({
  createSseTransport: () => fake.transport,
}));

vi.mock("@/lib/api/endpoints", () => ({
  threads: { postTurn: vi.fn() },
}));

type PostTurnResult = Awaited<ReturnType<typeof threads.postTurn>>;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
});

function wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function renderStream(initialThread: string | null) {
  const onRollback = vi.fn();
  const onSendError = vi.fn();
  return {
    onRollback,
    onSendError,
    ...renderHook(
      ({ threadId }: { threadId: string | null }) =>
        useChatStream(threadId, onRollback, onSendError),
      { initialProps: { threadId: initialThread }, wrapper },
    ),
  };
}

function delta(seq: number, text: string, turnId: string, threadId?: string): EventFrame {
  return {
    seq,
    type: "message.delta",
    ts: seq,
    turnId,
    threadId,
    payload: { text },
  };
}

beforeEach(() => {
  fake.reset();
  vi.clearAllMocks();
  window.sessionStorage.clear();
});

describe("useChatStream stream ownership", () => {
  it("uses an independent AbortController per stream and aborts on switch/unmount", () => {
    const { result, rerender, unmount } = renderStream("t1");
    expect(fake.connects).toHaveLength(1);
    const first = fake.connects[0];
    expect(first.threadId).toBe("t1");
    expect(first.signal.aborted).toBe(false);
    expect(result.current.store.getSnapshot().status).toBe("idle");

    rerender({ threadId: "t2" });
    expect(first.signal.aborted).toBe(true);
    expect(fake.connects).toHaveLength(2);
    const second = fake.connects[1];
    expect(second.threadId).toBe("t2");
    expect(second.signal).not.toBe(first.signal);
    expect(second.signal.aborted).toBe(false);

    unmount();
    expect(second.signal.aborted).toBe(true);
  });

  it("drops stale frames from the previous thread instead of painting", () => {
    const { result, rerender } = renderStream("t1");
    act(() => {
      result.current.store.beginTracking("tu_old");
      fake.emitFrame(delta(1, "旧线程", "tu_old", "t1"));
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().text).toBe("旧线程");

    rerender({ threadId: "t2" });
    act(() => {
      // A frame queued by the old stream after navigation must be dropped.
      fake.emitFrame(delta(2, "污染", "tu_old", "t1"));
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().text).toBe("");
    expect(result.current.store.getSnapshot().lastEventSeq).toBe(0);

    act(() => {
      result.current.store.beginTracking("tu_new");
      fake.emitFrame(delta(3, "新线程", "tu_new", "t2"));
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().text).toBe("新线程");
  });

  it("discards a stale turn.finished / delta from an old turn on a new turn", () => {
    const { result } = renderStream("t1");
    act(() => {
      result.current.store.beginTracking("tu_new");
      fake.emitFrame(delta(1, "旧轮", "tu_old", "t1"));
      fake.emitFrame({
        seq: 2, type: "turn.finished", ts: 2, turnId: "tu_old", threadId: "t1",
      });
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().status).toBe("streaming");
    expect(result.current.store.getSnapshot().text).toBe("");
  });

  it("ignores late acks/errors from a switched-away thread", async () => {
    const pending = deferred<PostTurnResult>();
    vi.mocked(threads.postTurn).mockImplementation(() => pending.promise);
    const { result, rerender } = renderStream("t1");
    let sendPromise: Promise<boolean> | undefined;
    act(() => {
      sendPromise = result.current.send("旧会话消息");
    });
    expect(result.current.store.getSnapshot().status).toBe("optimistic");
    const connectsBefore = fake.connects.length;

    rerender({ threadId: "t2" });
    expect(result.current.store.getSnapshot().status).toBe("idle");
    await act(async () => {
      pending.resolve({
        turnId: "tu_old", messageId: "m_old", status: "queued",
      } as PostTurnResult);
      await expect(sendPromise).resolves.toBe(true);
    });
    expect(result.current.store.getSnapshot().turnId).toBeNull();
    expect(result.current.store.getSnapshot().status).toBe("idle");
    // No reconnect to the old thread was triggered by the stale ack.
    expect(fake.connects.slice(connectsBefore)).toHaveLength(1);
    expect(fake.connects.at(-1)?.threadId).toBe("t2");
  });

  it("rapid sends keep only the newest ack/turn and ignore the older response", async () => {
    const first = deferred<PostTurnResult>();
    const second = deferred<PostTurnResult>();
    vi.mocked(threads.postTurn)
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise);
    const { result } = renderStream("t1");
    let firstSend: Promise<boolean> | undefined;
    let secondSend: Promise<boolean> | undefined;
    act(() => {
      firstSend = result.current.send("第一问");
      secondSend = result.current.send("第二问");
    });
    const secondPendingId = result.current.store.getSnapshot().pendingUser?.id;
    expect(secondPendingId).toBeTruthy();
    const connectsBefore = fake.connects.length;

    await act(async () => {
      second.resolve({
        turnId: "tu_new", messageId: "m_new", status: "queued",
      } as PostTurnResult);
      await expect(secondSend).resolves.toBe(true);
    });
    expect(result.current.store.getSnapshot().turnId).toBe("tu_new");
    expect(result.current.store.getSnapshot().status).toBe("streaming");

    await act(async () => {
      first.resolve({
        turnId: "tu_old", messageId: "m_old", status: "queued",
      } as PostTurnResult);
      await expect(firstSend).resolves.toBe(true);
    });
    expect(result.current.store.getSnapshot().turnId).toBe("tu_new");
    // The stale ack did not reconnect a second stream.
    expect(fake.connects.length).toBe(connectsBefore + 1);

    act(() => {
      fake.emitFrame(delta(1, "旧答", "tu_old", "t1"));
      fake.emitFrame(delta(2, "新答", "tu_new", "t1"));
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().text).toBe("新答");
  });

  it("stale send errors do not roll back a newer optimistic message", async () => {
    const first = deferred<PostTurnResult>();
    const second = deferred<PostTurnResult>();
    vi.mocked(threads.postTurn)
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise);
    const { result, onRollback, onSendError } = renderStream("t1");
    let firstSend: Promise<boolean> | undefined;
    let secondSend: Promise<boolean> | undefined;
    act(() => {
      firstSend = result.current.send("第一问");
      secondSend = result.current.send("第二问");
    });
    await act(async () => {
      first.reject(new Error("old failure"));
      await expect(firstSend).resolves.toBe(true);
    });
    expect(result.current.store.getSnapshot().status).toBe("optimistic");
    expect(result.current.store.getSnapshot().pendingUser?.content).toBe("第二问");
    expect(onRollback).not.toHaveBeenCalled();
    expect(onSendError).not.toHaveBeenCalled();

    await act(async () => {
      second.reject(new Error("new failure"));
      await expect(secondSend).resolves.toBe(false);
    });
    expect(result.current.store.getSnapshot().status).toBe("idle");
    expect(onRollback).toHaveBeenCalledWith("第二问");
    expect(onSendError).toHaveBeenCalledTimes(1);
  });

  it("trackTurn starts from a supplied requeue cursor and keeps painting", () => {
    const { result } = renderStream("t1");
    act(() => {
      result.current.trackTurn("tu_1", 1092);
    });
    const active = fake.connects.at(-1);
    expect(active?.afterSeq).toBe(1092);
    expect(result.current.store.getSnapshot().lastEventSeq).toBe(1092);

    act(() => {
      fake.emitFrame(delta(1091, "旧尝试", "tu_1", "t1"));
      fake.emitFrame({
        seq: 1093,
        type: "message.reasoning",
        ts: 1093,
        turnId: "tu_1",
        threadId: "t1",
        payload: { text: "先思考" },
      });
      fake.emitFrame(delta(1100, "新回答", "tu_1", "t1"));
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().text).toBe("新回答");
    expect(result.current.store.getSnapshot().reasoning).toBe("先思考");
  });

  it("retry() reopens from the last seq after a retryable error", () => {
    const { result } = renderStream("t1");
    act(() => {
      result.current.trackTurn("tu_err", 20);
      fake.emitFrame(delta(21, "半句", "tu_err", "t1"));
      fake.emitFrame({
        seq: 22, type: "error", ts: 22, turnId: "tu_err", threadId: "t1",
        payload: { code: "STREAM_ERROR", message: "中断", retryable: true },
      });
      result.current.store.flush();
    });
    expect(result.current.store.getSnapshot().status).toBe("error");
    expect(result.current.store.getSnapshot().lastEventSeq).toBe(22);
    const before = fake.connects.length;
    act(() => {
      expect(result.current.retry()).toBe(true);
    });
    expect(result.current.store.getSnapshot().status).toBe("streaming");
    expect(fake.connects.length).toBeGreaterThan(before);
    expect(fake.connects.at(-1)?.afterSeq).toBe(22);
  });

  it("transport error enters retryable error state instead of silently stopping", () => {
    const { result } = renderStream("t1");
    act(() => {
      result.current.trackTurn("tu_transport");
      fake.emitState("error");
    });
    expect(result.current.store.getSnapshot().status).toBe("error");
    expect(result.current.store.getSnapshot().error?.retryable).toBe(true);
    expect(result.current.retry()).toBe(true);
    expect(result.current.store.getSnapshot().status).toBe("streaming");
  });

  it("reconnects an active stream on transport closed with a fresh controller", async () => {
    const pending = deferred<PostTurnResult>();
    vi.mocked(threads.postTurn).mockImplementation(() => pending.promise);
    const { result } = renderStream("t1");
    let sending: Promise<boolean> | undefined;
    act(() => {
      sending = result.current.send("继续");
    });
    await act(async () => {
      pending.resolve({
        turnId: "tu_1", messageId: "m_1", status: "queued",
      } as PostTurnResult);
      await expect(sending).resolves.toBe(true);
    });
    const active = fake.connects.at(-1);
    expect(active?.signal.aborted).toBe(false);
    act(() => {
      fake.emitState("closed");
    });
    const reopened = fake.connects.at(-1);
    expect(fake.connects.length).toBeGreaterThanOrEqual(3);
    expect(reopened?.threadId).toBe("t1");
    expect(active?.signal.aborted).toBe(true);
    expect(reopened?.signal.aborted).toBe(false);
  });
});
