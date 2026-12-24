import {
  Component,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  createToolRendererHost,
  getToolRenderer,
  type ToolRendererHost,
  type ToolRendererInstance,
  type ToolUiSpec,
} from "./renderer";

interface BoundaryProps {
  fallback: ReactNode;
  resetKey: string;
  children: ReactNode;
}

class ToolRendererErrorBoundary extends Component<BoundaryProps, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  componentDidUpdate(previous: BoundaryProps) {
    if (previous.resetKey !== this.props.resetKey && this.state.failed) {
      this.setState({ failed: false });
    }
  }

  render() {
    if (this.state.failed) return <>{this.props.fallback}</>;
    return this.props.children;
  }
}

interface MountProps {
  spec: ToolUiSpec;
  callId: string;
  toolName: string;
  fallback: ReactNode;
  className?: string;
  onPatch?: (callId: string, data: unknown) => void;
  onOpenPanel?: (kind: string, props?: Record<string, unknown>) => void;
}

function mergePatch(
  current: Record<string, unknown> | null,
  data: unknown,
): Record<string, unknown> | null {
  if (data && typeof data === "object" && !Array.isArray(data)) {
    return { ...(current ?? {}), ...(data as Record<string, unknown>) };
  }
  return current;
}

function RendererMount({
  spec, callId, toolName, fallback, className, onPatch, onOpenPanel,
}: MountProps) {
  const module = getToolRenderer(spec.renderer);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const instanceRef = useRef<ToolRendererInstance | undefined>(undefined);
  const [patched, setPatched] = useState<Record<string, unknown> | null>(null);
  const [failed, setFailed] = useState(false);
  const patchRef = useRef(onPatch);
  const panelRef = useRef(onOpenPanel);
  patchRef.current = onPatch;
  panelRef.current = onOpenPanel;

  const props = useMemo(
    () => (patched ? { ...spec.props, ...patched } : spec.props),
    [spec.props, patched],
  );
  const propsRef = useRef(props);
  propsRef.current = props;

  const host = useMemo<ToolRendererHost>(() => {
    const base = createToolRendererHost({
      callId,
      toolName,
      props,
      patchResult: (targetCallId, data) => {
        if (targetCallId !== callId) return;
        setPatched((current) => mergePatch(current, data));
        patchRef.current?.(targetCallId, data);
      },
      openPanel: (kind, panelProps) => panelRef.current?.(kind, panelProps),
    });
    return {
      ...base,
      get props() {
        return propsRef.current;
      },
    };
  }, [callId, toolName, props]);

  useEffect(() => {
    setPatched(null);
    setFailed(false);
  }, [callId, spec.renderer]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !module) return;
    instanceRef.current = undefined;
    try {
      const instance = module.mount(el, host);
      instanceRef.current = instance ?? undefined;
    } catch (error) {
      console.error("[tool-renderer] mount failed", spec.renderer, error);
      setFailed(true);
    }
    return () => {
      try {
        instanceRef.current?.unmount?.();
      } catch (error) {
        console.error("[tool-renderer] unmount failed", spec.renderer, error);
      }
      instanceRef.current = undefined;
      el.replaceChildren();
    };
    // The host methods are stable for a call; props changes go through update.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [module, callId, spec.renderer]);

  useEffect(() => {
    if (!instanceRef.current?.update) return;
    try {
      instanceRef.current.update(props);
    } catch (error) {
      console.error("[tool-renderer] update failed", spec.renderer, error);
      setFailed(true);
    }
  }, [props, spec.renderer]);

  if (!module || failed) return <>{fallback}</>;
  return (
    <div
      ref={containerRef}
      className={className}
      data-testid="tool-renderer"
      data-renderer={spec.renderer}
    />
  );
}

export interface ToolResultRendererProps {
  spec: ToolUiSpec | null | undefined;
  callId: string;
  toolName: string;
  fallback: ReactNode;
  className?: string;
  onPatch?: (callId: string, data: unknown) => void;
  onOpenPanel?: (kind: string, props?: Record<string, unknown>) => void;
}

/**
 * Render a custom tool UI when its renderer is registered and compatible;
 * otherwise (or if mounting/rendering throws) show the default JSON card.
 */
export function ToolResultRenderer({
  spec, callId, toolName, fallback, className, onPatch, onOpenPanel,
}: ToolResultRendererProps) {
  if (!spec) return <>{fallback}</>;
  const key = `${callId}:${spec.renderer}:${spec.apiVersion}`;
  return (
    <ToolRendererErrorBoundary fallback={fallback} resetKey={key}>
      <RendererMount
        key={key}
        spec={spec}
        callId={callId}
        toolName={toolName}
        fallback={fallback}
        className={className}
        onPatch={onPatch}
        onOpenPanel={onOpenPanel}
      />
    </ToolRendererErrorBoundary>
  );
}
