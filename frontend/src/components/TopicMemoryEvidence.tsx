import { useState } from "react";
import { Link } from "react-router-dom";
import { Check, ExternalLink, Flag, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { reviewTopicMemory } from "../api/interview";
import type { TopicMemoryItem } from "../types/api";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card, CardContent } from "./ui/card";

const categoryLabels: Record<TopicMemoryItem["category"], string> = {
  recurring_gap: "反复出现的缺口",
  effective_strategy: "有效作答策略",
  progress_pattern: "跨次训练变化",
};

export function TopicMemoryEvidence({
  topic,
  topicName,
  item,
  onChanged,
}: {
  topic: string;
  topicName: string;
  item: TopicMemoryItem;
  onChanged: () => void;
}) {
  const [note, setNote] = useState(item.user_note ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const status = item.review_status ?? "candidate";

  async function saveReview(nextStatus: "accepted" | "disputed") {
    setBusy(true);
    setError("");
    try {
      await reviewTopicMemory(topic, item.id, {
        status: nextStatus,
        note,
        expected_claim: item.claim,
      });
      toast.success(nextStatus === "disputed" ? "已从后续训练记忆中排除" : "已确认这条历史观察");
      onChanged();
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "记忆审核保存失败";
      setError(message);
      toast.error(message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      interactive={false}
      className={
        status === "disputed"
          ? "mb-2.5 border-l-[3px] border-l-orange/70"
          : status === "accepted"
            ? "mb-2.5 border-l-[3px] border-l-green"
            : "mb-2.5 border-l-[3px] border-l-primary/70"
      }
    >
      <CardContent className="p-4">
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <Badge variant="default">{topicName}</Badge>
          <Badge variant={status === "accepted" ? "success" : status === "disputed" ? "destructive" : "warning"}>
            {status === "accepted" ? "已核对" : status === "disputed" ? "已排除" : "待核对"}
          </Badge>
          <span className="text-xs text-dim">{categoryLabels[item.category]}</span>
        </div>
        <p className="text-sm leading-relaxed">{item.claim}</p>

        <details className="mt-3 text-xs">
          <summary className="cursor-pointer text-primary font-medium hover:underline">查看作答依据 · {item.evidence.length} 条</summary>
          <ul className="space-y-3 mt-3">
            {item.evidence.map((evidence, index) => (
              <li key={`${evidence.session_id}-${evidence.question_id}-${index}`} className="border-l-2 border-border pl-3">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-dim">
                  <span>训练 {evidence.session_id.slice(0, 8)} · 题目 {evidence.question_id}</span>
                  {typeof evidence.score === "number" && <span className="font-mono tabular-nums">{evidence.score}/10</span>}
                  <Link className="inline-flex items-center gap-1 text-primary underline" to={`/review/${encodeURIComponent(evidence.session_id)}`}>
                    打开训练 <ExternalLink size={12} />
                  </Link>
                </div>
                <blockquote className="mt-1.5 text-text">“{evidence.quote}”</blockquote>
              </li>
            ))}
          </ul>
        </details>

        <label className="block mt-3 text-xs text-dim">
          审核备注
          <textarea
            rows={1}
            aria-label={`审核备注：${item.claim}`}
            className="sig-textarea w-full mt-1 min-h-[34px] py-1.5 px-2.5 text-xs leading-normal"
            maxLength={2000}
            value={note}
            onInput={event => {
              const el = event.currentTarget;
              el.style.height = "auto";
              el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
            }}
            onChange={event => setNote(event.target.value)}
          />
        </label>
        {error && <p role="alert" className="text-xs text-red mt-2">{error}</p>}
        <div className="flex flex-wrap gap-2 mt-3">
          {status !== "accepted" && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => void saveReview("accepted")}>
              {status === "disputed" ? <RotateCcw size={14} /> : <Check size={14} />}
              {status === "disputed" ? "恢复并确认" : "确认可参考"}
            </Button>
          )}
          {status !== "disputed" && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void saveReview("disputed")}>
              <Flag size={14} />标记不准确
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
