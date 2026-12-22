/**
 * Chat page layout state: persisted panel open/width values, resize handles
 * and clamping to the available viewport.
 */

import {
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  type SetStateAction,
} from "react";
import type { DockTab } from "@/features/chat/components/Dock";
import {
  DOCK_KEY,
  DOCK_MIN,
  DOCK_TAB_KEY,
  DOCK_WIDTH_KEY,
  RAIL_MIN,
  RAIL_OPEN_KEY,
  RAIL_WIDTH_KEY,
  WORKSPACE_MIN,
  WORKSPACE_WIDTH_KEY,
  maxDockWidth,
  maxRailWidth,
  maxWorkspaceWidth,
  readBool,
  readDockWidth,
  readRailWidth,
  readTab,
  readWorkspaceWidth,
  writeStorage,
} from "./chatPageLayout";

export interface ChatPageLayoutState {
  rootRef: RefObject<HTMLDivElement | null>;
  dockOpen: boolean;
  setDockOpen: Dispatch<SetStateAction<boolean>>;
  dockWidth: number;
  setDockWidth: Dispatch<SetStateAction<number>>;
  dockResizing: boolean;
  railOpen: boolean;
  setRailOpen: Dispatch<SetStateAction<boolean>>;
  railWidth: number;
  setRailWidth: Dispatch<SetStateAction<number>>;
  railResizing: boolean;
  workspaceOpen: boolean;
  setWorkspaceOpen: Dispatch<SetStateAction<boolean>>;
  workspaceWidth: number;
  setWorkspaceWidth: Dispatch<SetStateAction<number>>;
  workspaceResizing: boolean;
  dockTab: DockTab;
  setDockTab: Dispatch<SetStateAction<DockTab>>;
  dockMaxWidth: number;
  railMaxWidth: number;
  workspaceMaxWidth: number;
  beginDockResize: (event: ReactPointerEvent<HTMLDivElement>) => void;
  beginRailResize: (event: ReactPointerEvent<HTMLDivElement>) => void;
  beginWorkspaceResize: (event: ReactPointerEvent<HTMLDivElement>) => void;
}

export function useChatPageLayout(): ChatPageLayoutState {
  const [dockOpen, setDockOpen] = useState(() => readBool(DOCK_KEY, false));
  const [dockWidth, setDockWidth] = useState(readDockWidth);
  const [dockResizing, setDockResizing] = useState(false);
  const [railOpen, setRailOpen] = useState(() => readBool(RAIL_OPEN_KEY, true));
  const [railWidth, setRailWidth] = useState(readRailWidth);
  const [railResizing, setRailResizing] = useState(false);
  const [workspaceWidth, setWorkspaceWidth] = useState(readWorkspaceWidth);
  const [workspaceResizing, setWorkspaceResizing] = useState(false);
  const [rootWidth, setRootWidth] = useState(0);
  const [dockTab, setDockTab] = useState<DockTab>(readTab);
  const [workspaceOpen, setWorkspaceOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const element = rootRef.current;
    if (!element) return;
    const update = () => setRootWidth(element.clientWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    writeStorage(DOCK_KEY, dockOpen ? "1" : "0");
  }, [dockOpen]);

  useEffect(() => {
    writeStorage(DOCK_TAB_KEY, dockTab);
  }, [dockTab]);

  useEffect(() => {
    writeStorage(DOCK_WIDTH_KEY, String(dockWidth));
  }, [dockWidth]);

  useEffect(() => {
    const toggle = () => setRailOpen((open) => !open);
    window.addEventListener("poly:toggle-chat-rail", toggle);
    return () => window.removeEventListener("poly:toggle-chat-rail", toggle);
  }, []);

  useEffect(() => {
    writeStorage(RAIL_OPEN_KEY, railOpen ? "1" : "0");
  }, [railOpen]);

  useEffect(() => {
    writeStorage(RAIL_WIDTH_KEY, String(railWidth));
  }, [railWidth]);

  useEffect(() => {
    writeStorage(WORKSPACE_WIDTH_KEY, String(workspaceWidth));
  }, [workspaceWidth]);

  useEffect(() => {
    if (rootWidth <= 0) return;
    function clamp() {
      setDockWidth((current) => Math.min(
        current, maxDockWidth(rootWidth, railWidth, railOpen),
      ));
      setRailWidth((current) => Math.min(
        current,
        maxRailWidth(
          rootWidth, dockOpen, dockWidth, workspaceOpen, workspaceWidth,
        ),
      ));
      setWorkspaceWidth((current) => Math.min(
        current, maxWorkspaceWidth(rootWidth, railWidth, railOpen),
      ));
    }
    clamp();
    window.addEventListener("resize", clamp);
    return () => window.removeEventListener("resize", clamp);
  }, [
    rootWidth, railWidth, railOpen, dockOpen, dockWidth, workspaceOpen,
    workspaceWidth,
  ]);

  function beginDockResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    setDockResizing(true);
    const max = maxDockWidth(rootWidth, railWidth, railOpen);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    function move(moveEvent: PointerEvent) {
      const next = Math.min(
        Math.max(DOCK_MIN, window.innerWidth - moveEvent.clientX),
        Math.max(DOCK_MIN, max),
      );
      setDockWidth(next);
    }
    function stop() {
      setDockResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }

  function beginRailResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    setRailResizing(true);
    const startX = event.clientX;
    const startWidth = railWidth;
    const max = maxRailWidth(
      rootWidth, dockOpen, dockWidth, workspaceOpen, workspaceWidth,
    );
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    function move(moveEvent: PointerEvent) {
      const next = Math.max(
        RAIL_MIN,
        Math.min(max, startWidth + moveEvent.clientX - startX),
      );
      setRailWidth(next);
    }
    function stop() {
      setRailResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }

  function beginWorkspaceResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    setWorkspaceResizing(true);
    const startX = event.clientX;
    const startWidth = workspaceWidth;
    const max = maxWorkspaceWidth(rootWidth, railWidth, railOpen);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    function move(moveEvent: PointerEvent) {
      const next = Math.max(
        WORKSPACE_MIN,
        Math.min(max, startWidth + startX - moveEvent.clientX),
      );
      setWorkspaceWidth(next);
    }
    function stop() {
      setWorkspaceResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }

  const dockMaxWidth = maxDockWidth(rootWidth, railWidth, railOpen);
  const railMaxWidth = maxRailWidth(
    rootWidth, dockOpen, dockWidth, workspaceOpen, workspaceWidth,
  );
  const workspaceMaxWidth = maxWorkspaceWidth(rootWidth, railWidth, railOpen);

  return {
    rootRef,
    dockOpen,
    setDockOpen,
    dockWidth,
    setDockWidth,
    dockResizing,
    railOpen,
    setRailOpen,
    railWidth,
    setRailWidth,
    railResizing,
    workspaceOpen,
    setWorkspaceOpen,
    workspaceWidth,
    setWorkspaceWidth,
    workspaceResizing,
    dockTab,
    setDockTab,
    dockMaxWidth,
    railMaxWidth,
    workspaceMaxWidth,
    beginDockResize,
    beginRailResize,
    beginWorkspaceResize,
  };
}
