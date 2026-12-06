import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  getRebuildStatus,
  rebuildAllIndices,
  rebuildTopicIndex,
  type RebuildTaskStatus,
} from "../../api/interview";

export function useIndexRebuildPolling({
  selected,
  onTopicCompleted,
  onAnyCompleted,
}: {
  selected: string | null;
  onTopicCompleted: (topic: string) => void;
  onAnyCompleted: () => void;
}) {
  const [rebuildTasks, setRebuildTasks] = useState<RebuildTaskStatus[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const pollRef = useRef<number | null>(null);
  const lastNotifiedRef = useRef<Record<string, string>>({});
  const rebuildStatusRequestRef = useRef(0);
  const selectedRef = useRef<string | null>(selected);
  const onTopicCompletedRef = useRef(onTopicCompleted);
  const onAnyCompletedRef = useRef(onAnyCompleted);

  // Knowledge.tsx creates these callbacks inline. Keep the latest callbacks
  // without making the polling effect depend on their render-time identities.
  onTopicCompletedRef.current = onTopicCompleted;
  onAnyCompletedRef.current = onAnyCompleted;

  useEffect(() => {
    selectedRef.current = selected;
  }, [selected]);

  const refreshStatus = useCallback(async () => {
    const requestId = ++rebuildStatusRequestRef.current;
    try {
      const res = await getRebuildStatus();
      const tasks = Array.isArray(res?.tasks) ? res.tasks : [];
      if (requestId !== rebuildStatusRequestRef.current) return;
      setRebuildTasks(tasks);
      setNowSec(Math.floor(Date.now() / 1000));

      const liveIds = new Set<string>();
      for (const t of tasks) {
        liveIds.add(t.task_id);
        const prev = lastNotifiedRef.current[t.task_id];
        if (prev === undefined) {
          lastNotifiedRef.current[t.task_id] = t.state;
          continue;
        }
        if (prev !== t.state && (t.state === "completed" || t.state === "failed")) {
          lastNotifiedRef.current[t.task_id] = t.state;
          if (t.state === "completed") {
            toast.success(`${t.label} 完成（${t.file_count} 文件）`);
            const currentTopic = selectedRef.current;
            if (currentTopic && t.topic === currentTopic) onTopicCompletedRef.current(currentTopic);
            onAnyCompletedRef.current();
          } else {
            toast.error(`${t.label} 失败：${t.error || "未知错误"}`);
          }
        }
      }

      for (const k of Object.keys(lastNotifiedRef.current)) {
        if (!liveIds.has(k)) delete lastNotifiedRef.current[k];
      }

      const stillActive = tasks.some((t) => t.state === "pending" || t.state === "running");
      if (!stillActive && pollRef.current) {
        window.clearInterval(pollRef.current);
        pollRef.current = null;
      }
    } catch {
      // network glitch — keep timer running
    }
  }, []);

  const startPolling = useCallback(() => {
    if (pollRef.current) return;
    void refreshStatus();
    pollRef.current = window.setInterval(() => {
      void refreshStatus();
    }, 3000);
  }, [refreshStatus]);

  useEffect(() => {
    (async () => {
      const requestId = ++rebuildStatusRequestRef.current;
      const res = await getRebuildStatus().catch(() => ({ tasks: [] as RebuildTaskStatus[] }));
      const tasks = Array.isArray(res?.tasks) ? res.tasks : [];
      if (requestId !== rebuildStatusRequestRef.current) return;
      for (const t of tasks) lastNotifiedRef.current[t.task_id] = t.state;
      setRebuildTasks(tasks);
      setNowSec(Math.floor(Date.now() / 1000));
      if (tasks.some((t) => t.state === "pending" || t.state === "running")) startPolling();
    })();
    return () => {
      rebuildStatusRequestRef.current += 1;
      if (pollRef.current) {
        window.clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [startPolling]);

  const hasActiveTask = rebuildTasks.some((t) => t.state === "pending" || t.state === "running");

  useEffect(() => {
    if (!hasActiveTask) return;
    const timer = window.setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveTask]);

  const rebuildTopic = async (topicKey: string, topicName: string, force: boolean = false) => {
    if (submitting || hasActiveTask) return;
    const msg = force
      ? `确定全量重建「${topicName}」的向量索引？\n\n将清空该领域现有索引并重新嵌入全部文件。`
      : `确定重新向量化「${topicName}」？\n\n增量模式：只重新嵌入上次构建后有变化的文件，未变文件的向量直接复用。\n后台异步执行，可关闭页面，回来时仍能看到进度。`;
    if (!window.confirm(msg)) {
      return;
    }
    setSubmitting(true);
    try {
      const result = await rebuildTopicIndex(topicKey, force);
      toast.success(result.message);
      startPolling();
    } catch (e: unknown) {
      toast.error("提交失败：" + (e instanceof Error ? e.message : String(e)));
    } finally {
      setSubmitting(false);
    }
  };

  const rebuildCurrent = async (topicKey: string, topicName: string) =>
    rebuildTopic(topicKey, topicName, false);

  const rebuildAll = async (topicCount: number) => {
    if (submitting || hasActiveTask) return;
    if (
      !window.confirm(
        `确定全量重建所有领域的向量索引？\n\n共 ${topicCount} 个领域，后台异步并行执行（worker 数受限会自动排队）。`
      )
    ) {
      return;
    }
    setSubmitting(true);
    try {
      const result = await rebuildAllIndices();
      toast.success(result.message);
      startPolling();
    } catch (e: unknown) {
      toast.error("提交失败：" + (e instanceof Error ? e.message : String(e)));
    } finally {
      setSubmitting(false);
    }
  };

  return {
    rebuildTasks,
    submitting,
    hasActiveTask,
    nowSec,
    refreshStatus,
    rebuildTopic,
    rebuildCurrent,
    rebuildAll,
  };
}
