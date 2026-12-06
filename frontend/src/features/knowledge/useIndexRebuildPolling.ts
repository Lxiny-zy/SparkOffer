import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  extractTopicNameMap,
  getRebuildStatus,
  rebuildAllIndices,
  rebuildTopicIndex,
  resolveTopicDisplayName,
  type RebuildTaskStatus,
} from "../../api/interview";
import type { TopicInfo } from "../../types/api";
import { translateRebuildMessage } from "./knowledgeUtils";

export function useIndexRebuildPolling({
  selected,
  topics,
  isSharedSeed = false,
  onTopicCompleted,
  onAnyCompleted,
}: {
  selected: string | null;
  topics?: Record<string, TopicInfo>;
  isSharedSeed?: boolean;
  onTopicCompleted: (topic: string) => void;
  onAnyCompleted: () => void;
}) {
  const [rebuildTasks, setRebuildTasks] = useState<RebuildTaskStatus[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const pollRef = useRef<number | null>(null);
  const lastNotifiedRef = useRef<Record<string, string>>({});
  const pendingMutationTopicsRef = useRef<Set<string>>(new Set());
  const rebuildStatusRequestRef = useRef(0);
  const selectedRef = useRef<string | null>(selected);
  const topicNamesRef = useRef<Record<string, string>>({});
  const onTopicCompletedRef = useRef(onTopicCompleted);
  const onAnyCompletedRef = useRef(onAnyCompleted);

  // Knowledge.tsx creates these callbacks inline. Keep the latest callbacks
  // without making the polling effect depend on their render-time identities.
  onTopicCompletedRef.current = onTopicCompleted;
  onAnyCompletedRef.current = onAnyCompleted;
  topicNamesRef.current = extractTopicNameMap(topics);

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
        const mutated = pendingMutationTopicsRef.current.has(t.topic);
        if (prev === undefined && !mutated) {
          lastNotifiedRef.current[t.task_id] = t.state;
          continue;
        }
        if (t.state === "pending" || t.state === "running") {
          lastNotifiedRef.current[t.task_id] = t.state;
          continue;
        }
        if (prev !== t.state && (t.state === "completed" || t.state === "failed")) {
          lastNotifiedRef.current[t.task_id] = t.state;
          pendingMutationTopicsRef.current.delete(t.topic);
          const displayName = resolveTopicDisplayName(t.topic, t.topic_name, topicNamesRef.current);
          if (t.state === "completed") {
            toast.success(`「${displayName}」索引已更新，已可检索`);
            const currentTopic = selectedRef.current;
            if (currentTopic && t.topic === currentTopic) onTopicCompletedRef.current(currentTopic);
            onAnyCompletedRef.current();
          } else {
            const errMsg = translateRebuildMessage(t.error) || t.error || "未知错误";
            toast.error(`「${displayName}」索引更新失败：${errMsg}`);
            onAnyCompletedRef.current();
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
        pendingMutationTopicsRef.current.clear();
      }
    } catch {
      // network glitch — keep timer running
    }
  }, []);

  const startPolling = useCallback(() => {
    void refreshStatus();
    if (pollRef.current) return;
    pollRef.current = window.setInterval(() => {
      void refreshStatus();
    }, 3000);
  }, [refreshStatus]);

  const notifyTopicMutation = useCallback(
    (topicKey?: string) => {
      if (topicKey) {
        pendingMutationTopicsRef.current.add(topicKey);
      }
      startPolling();
    },
    [startPolling],
  );

  useEffect(() => {
    (async () => {
      const requestId = ++rebuildStatusRequestRef.current;
      const res = await getRebuildStatus().catch(() => ({ tasks: [] as RebuildTaskStatus[] }));
      const tasks = Array.isArray(res?.tasks) ? res.tasks : [];
      if (requestId !== rebuildStatusRequestRef.current) return;
      for (const t of tasks) lastNotifiedRef.current[t.task_id] = t.state;
      setRebuildTasks(tasks);
      setNowSec(Math.floor(Date.now() / 1000));
      if (tasks.some((t) => t.state === "pending" || t.state === "running")) {
        if (!pollRef.current) {
          pollRef.current = window.setInterval(() => {
            void refreshStatus();
          }, 3000);
        }
      }
    })();
    return () => {
      rebuildStatusRequestRef.current += 1;
      if (pollRef.current) {
        window.clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [refreshStatus]);

  const activeTopics = useMemo(() => {
    const set = new Set<string>();
    for (const t of rebuildTasks) {
      if (t.state === "pending" || t.state === "running") set.add(t.topic);
    }
    return set;
  }, [rebuildTasks]);

  const hasActiveTask = activeTopics.size > 0;

  useEffect(() => {
    if (!hasActiveTask) return;
    const timer = window.setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveTask]);

  const rebuildTopic = async (
    topicKey: string,
    topicName: string,
    force: boolean = false,
    sharedSeed: boolean = isSharedSeed,
  ) => {
    if (submitting || activeTopics.has(topicKey)) return;
    const msg = sharedSeed
      ? `确定重建「${topicName}」的个人索引？\n\n只重建我的修改与新增，内置部分由系统维护。\n后台异步执行，可关闭页面，回来时仍能看到进度。`
      : force
        ? `确定全量重建「${topicName}」的向量索引？\n\n将清空该领域现有索引并重新嵌入全部文件。`
        : `确定重新向量化「${topicName}」？\n\n增量模式：只重新嵌入上次构建后有变化的文件，未变文件的向量直接复用。\n后台异步执行，可关闭页面，回来时仍能看到进度。`;
    if (!window.confirm(msg)) {
      return;
    }
    setSubmitting(true);
    try {
      const result = await rebuildTopicIndex(topicKey, force);
      const alreadyQueued = result.submitted === false || result.status === "already_queued";
      if (alreadyQueued) {
        toast.success(`「${topicName}」已在索引重建队列中`);
      } else if (sharedSeed) {
        toast.success(`已提交「${topicName}」个人改动索引重建（${result.file_count} 个文件）`);
      } else {
        toast.success(
          `已提交「${topicName}」${force ? "全量" : "增量"}重建（${result.file_count} 个文件）`,
        );
      }
      notifyTopicMutation(topicKey);
    } catch (e: unknown) {
      toast.error("提交失败：" + (e instanceof Error ? e.message : String(e)));
    } finally {
      setSubmitting(false);
    }
  };

  const rebuildCurrent = async (topicKey: string, topicName: string) =>
    rebuildTopic(topicKey, topicName, false, isSharedSeed);

  const rebuildAll = async (topicCount: number, sharedSeed: boolean = isSharedSeed) => {
    if (submitting || hasActiveTask) return;
    const msg = sharedSeed
      ? `确定重建所有领域的个人索引？\n\n共 ${topicCount} 个领域，只重建我的修改与新增，内置部分由系统维护。\n后台异步并行执行（worker 数受限会自动排队）。`
      : `确定全量重建所有领域的向量索引？\n\n共 ${topicCount} 个领域，后台异步并行执行（worker 数受限会自动排队）。`;
    if (!window.confirm(msg)) {
      return;
    }
    setSubmitting(true);
    try {
      const result = await rebuildAllIndices();
      const submittedCount =
        typeof result.submitted_count === "number" ? result.submitted_count : result.total;
      const dedupCount =
        typeof result.deduplicated_count === "number" ? result.deduplicated_count : 0;
      const summaryMsg =
        dedupCount > 0
          ? `已提交 ${submittedCount} 个领域重建任务，另有 ${dedupCount} 个已在队列中`
          : `已提交 ${submittedCount} 个领域重建任务`;
      toast.success(summaryMsg);
      startPolling();
    } catch (e: unknown) {
      toast.error("提交失败：" + (e instanceof Error ? e.message : String(e)));
    } finally {
      setSubmitting(false);
    }
  };

  return {
    rebuildTasks,
    activeTopics,
    submitting,
    hasActiveTask,
    nowSec,
    refreshStatus,
    notifyTopicMutation,
    rebuildTopic,
    rebuildCurrent,
    rebuildAll,
  };
}
