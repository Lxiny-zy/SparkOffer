import { useEffect, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { formatQuestionLabel } from "@/lib/question";
import { getTrainingReplay, type TrainingReplay, type TrainingRun } from "../api/trainingRuns";
import { Button } from "./ui/button";
import { PipelineTimeline, applyStageEvent, type PipelineStages } from "./PipelineTimeline";
import { QuestionQualityNotice } from "./QuestionQualityNotice";

interface LoadedReplayState {
  key: string;
  replay: TrainingReplay | null;
  error: string;
}

/** Reads a saved business snapshot. Expanding this card never starts generation. */
export default function TrainingRunReplay({ run }: { run: TrainingRun }) {
  const [open, setOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [loaded, setLoaded] = useState<LoadedReplayState | null>(null);

  const requestKey = `${run.run_id}:${run.status}:${run.attempt ?? 0}:${refresh}`;
  const isCurrent = loaded?.key === requestKey;
  const loading = open && !isCurrent;
  const replay = isCurrent ? loaded.replay : null;
  const error = isCurrent ? loaded.error : "";

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    getTrainingReplay(run.run_id, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) {
          setLoaded({ key: requestKey, replay: value, error: "" });
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setLoaded({
            key: requestKey,
            replay: null,
            error: err instanceof Error ? err.message : "暂时无法读取准备记录",
          });
        }
      });
    return () => controller.abort();
  }, [open, run.run_id, requestKey]);

  const isActiveRun = run.status === "queued" || run.status === "running";
  const replayStillActive =
    !replay || replay.run.status === "queued" || replay.run.status === "running";

  useEffect(() => {
    if (!open || !isActiveRun || !replayStillActive) return;
    let pollController: AbortController | null = null;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "hidden") return;
      pollController?.abort();
      const current = new AbortController();
      pollController = current;
      getTrainingReplay(run.run_id, current.signal)
        .then((value) => {
          if (!current.signal.aborted) {
            setLoaded({ key: requestKey, replay: value, error: "" });
          }
        })
        .catch(() => {
          // Keep existing snapshot during transient background poll errors
        });
    }, 4000);
    return () => {
      window.clearInterval(timer);
      pollController?.abort();
    };
  }, [open, isActiveRun, replayStillActive, run.run_id, requestKey]);

  const stages = Object.values(replay?.snapshot.stages || {}).reduce(applyStageEvent, {} as PipelineStages);
  const succeeded = replay?.run.status === "succeeded";

  return (
    <div>
      <Button
        variant="ghost"
        size="sm"
        className="min-h-9 md:min-h-8"
        aria-expanded={open}
        aria-controls={`replay-${run.run_id}`}
        onClick={() => setOpen((value) => !value)}
      >
        {open ? "收起准备过程" : "查看准备过程"}
      </Button>
      {open && (
        <section
          id={`replay-${run.run_id}`}
          aria-label="准备过程回放"
          className="mt-3 space-y-4 rounded-md border p-3 md:p-4"
          style={{ borderColor: "var(--sig-line)" }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-dim">已保存的准备记录 · 查看不会重新出题</p>
            <Button size="sm" variant="ghost" className="min-h-9 md:min-h-8" disabled={loading} onClick={() => setRefresh((value) => value + 1)}>
              <RefreshCw size={13} />刷新记录
            </Button>
          </div>
          {loading && (
            <p role="status" className="text-xs flex gap-2 items-center">
              <Loader2 size={14} className="animate-spin" />正在读取记录
            </p>
          )}
          {error && <p role="alert" className="text-sm text-dim">{error}</p>}
          {replay && (
            <>
              {replay.run.status === "deleted" ? (
                <p className="text-sm">该训练记录已删除</p>
              ) : (
                <>
                  <p className="text-xs text-dim">
                    第 {replay.attempt} 次准备{succeeded ? " · 已完成并保存" : " · 当前预览，尚未完成"}
                  </p>
                  {Object.keys(stages).length > 0 ? (
                    <PipelineTimeline stages={stages} historical totalHighlight={false} />
                  ) : (
                    <p className="text-xs text-dim">这次准备没有已保存的分阶段记录。</p>
                  )}
                  {replay.run.error && <p className="text-sm text-dim">{replay.run.error}</p>}
                  {succeeded && <QuestionQualityNotice quality={replay.snapshot.quality} />}
                  {!!replay.snapshot.questions?.length && (
                    <div className="space-y-2">
                      <h3 className="text-sm font-medium">{succeeded ? "最终题组" : "已生成的预览题目"}</h3>
                      {replay.snapshot.questions.map((question) => (
                        <article key={String(question.id)} className="rounded bg-secondary/50 p-3 text-sm break-words">
                          <p className="text-xs text-dim mb-1">
                            {formatQuestionLabel(question.id)}
                            {question.difficulty != null ? ` · 难度 ${question.difficulty}/5` : ""}
                          </p>
                          <p className="whitespace-pre-wrap">{question.question}</p>
                        </article>
                      ))}
                    </div>
                  )}
                  {succeeded && !replay.snapshot.questions?.length && (
                    <p className="text-sm text-dim">会话已准备好，可以打开训练记录继续。</p>
                  )}
                  {replay.run.result?.artifact_digest && (
                    <details className="text-xs text-dim">
                      <summary className="cursor-pointer">记录校验信息</summary>
                      <p className="mt-2">用于核对保存的题组版本；不代表内容质量评分。</p>
                      <code className="block break-all mt-1">SHA-256: {replay.run.result.artifact_digest}</code>
                    </details>
                  )}
                </>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}
