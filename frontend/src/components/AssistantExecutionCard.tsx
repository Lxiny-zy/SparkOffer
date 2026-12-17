import { AlertTriangle, CheckCircle2, Loader2 } from "lucide-react";
import type { AssistantToolStatus, AssistantTurnStatus } from "../api/assistant";

const toolLabels: Record<string, string> = {
  navigate: "打开相关页面", start_interview: "准备训练请求", check_profile: "查询学习画像",
  search_history: "查询训练历史", list_topics: "查询训练领域", list_favorites: "查询收藏题目",
  get_session_detail: "读取训练详情", get_score_trends: "分析得分趋势", get_training_stats: "查询训练概况",
  search_favorites_detail: "检索收藏内容", list_trained_topics: "查询已练领域", get_due_reviews: "查询到期复习",
  search_algorithm_cards: "检索算法题", get_full_profile: "读取能力画像", search_knowledge_memory: "检索训练记忆",
  get_session_transcript: "读取训练对话", get_weak_points_detail: "查询薄弱点依据", query_knowledge_base: "检索知识库",
  read_coach_guide: "查阅教练方法指南",
};

export interface AssistantActionState {
  status: "running" | "succeeded" | "failed" | "unknown";
  sessionId?: string;
  receiptPending?: boolean;
  error?: string;
}

export function AssistantExecutionCard({ tools, status, action, progress, onOpenSession, onOpenWorkspace }: {
  tools: AssistantToolStatus[];
  status: AssistantTurnStatus | "running" | null;
  action: AssistantActionState | null;
  progress: string | null;
  onOpenSession: (sessionId: string) => void;
  onOpenWorkspace: () => void;
}) {
  if (!tools.length && !action && !status) return null;
  const summary = status === "partial" ? "部分查询未完成" : status === "failed" ? "本轮查询未完成"
    : status === "timed_out" ? "本轮已超时" : status === "budget_exhausted" ? "本轮处理已达到上限"
    : status === "awaiting_action" ? "训练请求已发出，执行结果见下方" : status === "completed" ? "本轮回复已完成" : "正在处理你的请求";
  return (
    <section aria-label="助手执行状态" className="rounded-md border border-border p-3 space-y-2 text-xs">
      <p role="status" className="font-medium">{summary}</p>
      <ul className="space-y-2">
        {tools.map(tool => <li key={tool.call_id} className="flex items-center gap-2 text-dim">
          {tool.status === "running" ? <Loader2 size={13} className="animate-spin shrink-0" /> : tool.status === "completed" ? <CheckCircle2 size={13} className="shrink-0 text-green" /> : <AlertTriangle size={13} className="shrink-0 text-orange" />}
          <span className="min-w-0 flex-1">{toolLabels[tool.tool] || "处理查询"}</span>
          {tool.duration_ms != null && <span>{(tool.duration_ms / 1000).toFixed(1)}s</span>}
          <span>{tool.status === "running" ? "进行中" : tool.status === "completed" ? "已完成" : "未完成"}</span>
        </li>)}
      </ul>
      {action && <div role="status" className="border-t border-border pt-2 space-y-2">
        <p>
          {action.status === "running"
            ? progress || "正在创建训练…"
            : action.status === "succeeded"
              ? "训练已创建"
              : action.status === "failed"
                ? action.error || "训练创建失败，请查看运行状态或稍后重试"
                : action.error
                  ? `${action.error}（执行结果尚未确认，请查看运行状态）`
                  : "训练创建结果尚未确认，请查看运行状态"}
        </p>
        {action.receiptPending && <p className="text-dim">训练可正常进入，执行回执暂未同步。</p>}
        {action.sessionId && <button type="button" className="sig-btn text-xs" onClick={() => onOpenSession(action.sessionId!)}>打开本次训练</button>}
        {(action.status === "failed" || action.status === "unknown") && (
          <button type="button" className="sig-btn text-xs" onClick={onOpenWorkspace}>查看运行状态</button>
        )}
      </div>}
    </section>
  );
}
