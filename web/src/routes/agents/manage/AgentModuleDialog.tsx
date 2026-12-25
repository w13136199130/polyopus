/** Octop-style large module dialog opened from an expert card's ⋯ menu. */

import * as RadixDialog from "@radix-ui/react-dialog";
import type { ReactNode } from "react";
import { useExpertT } from "@/lib/expertI18n";
import styles from "./AgentModuleDialog.module.css";

export function AgentModuleDialog({
  open, onOpenChange, title, children, footer, flush = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  children: ReactNode;
  footer?: ReactNode;
  /** Workspace-like content owns its own padding and header. */
  flush?: boolean;
}) {
  const ct = useExpertT();
  return (
    <RadixDialog.Root open={open} onOpenChange={onOpenChange}>
      <RadixDialog.Portal>
        <RadixDialog.Overlay className={styles.overlay} />
        <RadixDialog.Content
          className={styles.dialog}
          aria-describedby={undefined}
        >
          <header className={styles.head}>
            <RadixDialog.Close className={styles.close} aria-label={ct("关闭")}>
              ×
            </RadixDialog.Close>
            <RadixDialog.Title className={styles.title}>{title}</RadixDialog.Title>
          </header>
          <div className={`${styles.body} ${flush ? styles.flush : ""}`}>
            {children}
          </div>
          {footer ? <footer className={styles.footer}>{footer}</footer> : null}
        </RadixDialog.Content>
      </RadixDialog.Portal>
    </RadixDialog.Root>
  );
}
