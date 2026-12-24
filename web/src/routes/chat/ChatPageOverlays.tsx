/**
 * Chat page overlays: mobile session drawer, share drawer, rename and
 * delete dialogs.
 */

import { Button, Drawer, Dialog, useToast } from "@/components/ui";
import { ThreadRail } from "@/features/chat/components/ThreadRail";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import type { AgentRow, TeamRow, Thread } from "@/lib/api/wire";
import styles from "./ChatPage.module.css";

interface SessionsDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  threadId: string | null;
  threads: Thread[] | undefined;
  threadsLoading: boolean;
  threadsError: boolean;
  agents: AgentRow[];
  teams: TeamRow[];
  teamsLoading: boolean;
  draftAgent: string;
  onSelectAgent: (agentId: string) => void;
  onSelectThread: (threadId: string) => void;
  onCreate: (agentId: string | null) => void;
  onOpenTeam: () => void;
  onManage?: () => void;
  onRetry: () => void;
  onRename: (thread: Thread) => void;
  onPin: (thread: Thread) => void;
  onBranch: (thread: Thread) => void;
  onDelete: (thread: Thread) => void;
  onUpgrade?: (thread: Thread) => void;
}

export function SessionsDrawer({
  open,
  onOpenChange,
  threadId,
  threads,
  threadsLoading,
  threadsError,
  agents,
  teams,
  teamsLoading,
  draftAgent,
  onSelectAgent,
  onSelectThread,
  onCreate,
  onOpenTeam,
  onManage,
  onRetry,
  onRename,
  onPin,
  onBranch,
  onDelete,
  onUpgrade,
}: SessionsDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title="会话"
      description="选择或新建一个对话"
      width={340}
    >
      <ThreadRail
        embedded
        threads={threads}
        loading={threadsLoading}
        activeId={threadId}
        error={threadsError}
        agents={agents}
        teams={teams}
        teamsLoading={teamsLoading}
        selectedAgentId={draftAgent}
        onSelectAgent={onSelectAgent}
        onSelect={(id) => {
          onSelectThread(id);
          onOpenChange(false);
        }}
        onCreate={(agentId) => {
          onCreate(agentId);
          onOpenChange(false);
        }}
        onOpenTeam={() => {
          onOpenChange(false);
          onOpenTeam();
        }}
        onManage={onManage}
        onRetry={onRetry}
        onRename={onRename}
        onPin={onPin}
        onBranch={onBranch}
        onDelete={onDelete}
        onUpgrade={onUpgrade}
      />
    </Drawer>
  );
}

interface ShareThreadDrawerProps {
  target: Thread | null;
  onClose: () => void;
}

export function ShareThreadDrawer({ target, onClose }: ShareThreadDrawerProps) {
  const toast = useToast();

  function copyShareLink(thread: Thread) {
    const url = `${window.location.origin}/chat?threadId=${encodeURIComponent(thread.threadId)}`;
    if (!navigator.clipboard) {
      toast.info(url);
      return;
    }
    void navigator.clipboard
      .writeText(url)
      .then(() => toast.success("会话链接已复制（需登录且已授权后访问）。"))
      .catch(() => toast.error(url));
  }

  return (
    <Drawer
      open={target !== null}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title="共享会话"
      description="仅创建者可设置访问范围；共享后其他成员只读查看。"
      width={420}
    >
      {target ? (
        <>
          <GroupGrantPicker
            resourceType="thread"
            resourceKey={target.threadId}
            canEdit={!target.readOnly}
            onNotice={(message) => toast.success(message)}
            onError={(message) => toast.error(message)}
          />
          <div className={styles.dialogSpacer} />
          <Button
            size="sm"
            variant="outline"
            data-testid="thread-copy-link"
            onClick={() => copyShareLink(target)}
          >
            复制会话链接
          </Button>
        </>
      ) : null}
    </Drawer>
  );
}

interface RenameThreadDialogProps {
  open: boolean;
  value: string;
  onValueChange: (value: string) => void;
  onClose: () => void;
  onSave: () => void;
  pending: boolean;
}

export function RenameThreadDialog({
  open,
  value,
  onValueChange,
  onClose,
  onSave,
  pending,
}: RenameThreadDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
      title="重命名会话"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button
            loading={pending}
            onClick={onSave}
            disabled={!value.trim()}
          >
            保存
          </Button>
        </>
      }
    >
      <label className={styles.dialogLabel}>
        会话名称
        <input
          autoFocus
          value={value}
          maxLength={200}
          onChange={(event) => onValueChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") onSave();
          }}
        />
      </label>
    </Dialog>
  );
}

interface DeleteThreadDialogProps {
  open: boolean;
  onClose: () => void;
  onConfirm: (compact: boolean) => void;
  pending: boolean;
}

export function DeleteThreadDialog({
  open,
  onClose,
  onConfirm,
  pending,
}: DeleteThreadDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
      title="删除这段会话？"
      width={400}
      align="top"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            取消
          </Button>
          <span className={styles.dialogSpacer} />
          <Button
            variant="outline"
            loading={pending}
            onClick={() => onConfirm(false)}
          >
            只删除
          </Button>
          <Button
            variant="danger"
            data-testid="thread-delete-compact"
            loading={pending}
            onClick={() => onConfirm(true)}
          >
            删除并整理
          </Button>
        </>
      }
    >
      <p className={styles.dialogParagraph}>
        删除后无法恢复。会话会马上从列表里消失。
      </p>
      <p className={styles.dialogParagraph}>
        <b>删除并整理：</b>立即清理该会话的消息与事件并压缩数据库，期间实例会有短暂写入停顿。
      </p>
      <p className={styles.dialogParagraph}>
        <b>只删除：</b>先把会话从列表隐藏，审计记录保留；后续维护再回收空间。
      </p>
    </Dialog>
  );
}
