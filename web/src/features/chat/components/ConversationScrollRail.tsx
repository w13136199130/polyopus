import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
} from "react";
import { useChatT } from "@/lib/chatI18n";
import styles from "./ConversationScrollRail.module.css";

const TICKS = Array.from({ length: 21 }, (_, index) => index);
const THUMB_HEIGHT = 3;

/**
 * DSH-style conversation scroll indicator: a quiet column of ticks on the
 * left edge of the transcript, with one dark thumb showing the scroll
 * position. The native scrollbar is hidden by the message scroller; wheel,
 * touch, keyboard and programmatic scrolling all keep working.
 */
export function ConversationScrollRail({
  scrollRef,
}: {
  scrollRef: RefObject<HTMLDivElement | null>;
}) {
  const ct = useChatT();
  const railRef = useRef<HTMLDivElement | null>(null);
  const dragging = useRef(false);
  const [progress, setProgress] = useState(0);
  const [scrollable, setScrollable] = useState(false);
  const [hoverTick, setHoverTick] = useState<number | null>(null);

  const update = useCallback(() => {
    const node = scrollRef.current;
    if (!node) return;
    const max = node.scrollHeight - node.clientHeight;
    setScrollable(max > 1);
    setProgress(max > 0 ? Math.min(1, Math.max(0, node.scrollTop / max)) : 0);
  }, [scrollRef]);

  useEffect(() => {
    const node = scrollRef.current;
    if (!node) return;
    update();
    node.addEventListener("scroll", update, { passive: true });
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(update);
      observer.observe(node);
      if (node.firstElementChild) observer.observe(node.firstElementChild);
    }
    return () => {
      node.removeEventListener("scroll", update);
      observer?.disconnect();
    };
  }, [scrollRef, update]);

  function scrollToPointer(clientY: number) {
    const rail = railRef.current;
    const node = scrollRef.current;
    if (!rail || !node) return;
    const rect = rail.getBoundingClientRect();
    if (rect.height <= 0) return;
    const ratio = Math.min(1, Math.max(0, (clientY - rect.top) / rect.height));
    node.scrollTop = ratio * Math.max(0, node.scrollHeight - node.clientHeight);
  }

  function tickAt(clientY: number): number | null {
    const rail = railRef.current;
    if (!rail) return null;
    const rect = rail.getBoundingClientRect();
    if (rect.height <= 0) return null;
    const ratio = Math.min(1, Math.max(0, (clientY - rect.top) / rect.height));
    return Math.round(ratio * (TICKS.length - 1));
  }

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    dragging.current = true;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setHoverTick(tickAt(event.clientY));
    scrollToPointer(event.clientY);
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    setHoverTick(tickAt(event.clientY));
    if (dragging.current) scrollToPointer(event.clientY);
  }

  function stopDragging(event: PointerEvent<HTMLDivElement>) {
    dragging.current = false;
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
      event.currentTarget.releasePointerCapture?.(event.pointerId);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const node = scrollRef.current;
    if (!node) return;
    const page = Math.max(40, node.clientHeight * 0.9);
    let next: number | null = null;
    if (event.key === "ArrowUp") next = node.scrollTop - 40;
    else if (event.key === "ArrowDown") next = node.scrollTop + 40;
    else if (event.key === "PageUp") next = node.scrollTop - page;
    else if (event.key === "PageDown") next = node.scrollTop + page;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = node.scrollHeight;
    if (next === null) return;
    event.preventDefault();
    node.scrollTop = next;
  }

  if (!scrollable) return null;

  return (
    <div
      ref={railRef}
      className={styles.rail}
      role="scrollbar"
      aria-label={ct("对话滚动位置")}
      aria-orientation="vertical"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(progress * 100)}
      tabIndex={0}
      data-testid="conversation-scroll-rail"
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stopDragging}
      onPointerCancel={stopDragging}
      onPointerLeave={() => {
        if (!dragging.current) setHoverTick(null);
      }}
      onKeyDown={onKeyDown}
    >
      <div className={styles.track} aria-hidden="true">
        {TICKS.map((tick) => (
          <span
            key={tick}
            className={`${styles.tick} ${hoverTick === tick ? styles.tickHover : ""}`}
            data-testid="scroll-rail-tick"
          />
        ))}
        <span
          className={styles.thumb}
          style={{ top: `calc(${progress * 100}% - ${progress * THUMB_HEIGHT}px)` }}
        />
      </div>
    </div>
  );
}
