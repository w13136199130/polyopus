import { afterEach, describe, expect, it, vi } from "vitest";
import { connectEvents } from "./sse";
import { createSseTransport } from "./sseTransport";
import type { EventFrame } from "./transport";

function sseResponse(frames: string[]): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) controller.enqueue(encoder.encode(frame));
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function event(seq: number, type = "message.delta") {
  return `data: ${JSON.stringify({ seq, type, ts: seq })}\n\n`;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("SSE resiliency", () => {
  it("does not fetch when the stream signal is already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetchImpl = vi.fn();
    const connection = connectEvents({
      threadId: "t1",
      afterSeq: 0,
      signal: controller.signal,
      fetchImpl: fetchImpl as unknown as typeof fetch,
      onEvent: () => undefined,
    });
    await expect(connection.done).resolves.toBe("closed");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("drops late frames from a replaced connection and tags the new thread", async () => {
    let resolveOld!: (response: Response) => void;
    const fetchMock = vi.fn()
      .mockImplementationOnce(
        () => new Promise<Response>((resolve) => {
          resolveOld = resolve;
        }),
      )
      .mockImplementationOnce(() =>
        Promise.resolve(sseResponse([event(2, "message.delta")])),
      );
    vi.stubGlobal("fetch", fetchMock);

    const transport = createSseTransport();
    const frames: EventFrame[] = [];
    let resolveFrame!: (value: EventFrame[]) => void;
    const seen = new Promise<EventFrame[]>((resolve) => {
      resolveFrame = resolve;
    });
    transport.onFrame((frame) => {
      frames.push(frame);
      if (frame.seq === 2) resolveFrame([...frames]);
    });

    const first = new AbortController();
    transport.connect({ threadId: "t1", afterSeq: 0, signal: first.signal });
    const second = new AbortController();
    transport.connect({ threadId: "t2", afterSeq: 0, signal: second.signal });

    // The old fetch resolves only after t2 replaced it; its frames must be
    // ignored even if the underlying response body is still readable.
    resolveOld(sseResponse([event(1, "message.delta")]));
    const received = await seen;
    expect(received.map((frame) => frame.seq)).toEqual([2]);
    expect(received[0].threadId).toBe("t2");

    transport.close();
    first.abort();
    second.abort();
  });
});
