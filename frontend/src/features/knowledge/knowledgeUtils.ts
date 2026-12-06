import type { KnowledgeIndexState, UploadCoreKnowledgeResponse, UploadSavedItem } from "../../api/interview";

export type CoreFileOrigin = "builtin" | "modified" | "custom";

export interface CoreFile {
  filename: string;
  content?: string;
  mtime?: number;
  size?: number;
  version?: string;
  content_loaded?: boolean;
  origin?: CoreFileOrigin | null;
  restorable?: boolean;
}

export type TopicIndexState = KnowledgeIndexState;

export const ALLOWED_KNOWLEDGE_UPLOAD_EXTS = [".md", ".txt", ".py"] as const;

export function getIndexStateBadgeInfo(
  state: TopicIndexState,
  queuePosition?: number | null,
): {
  label: string;
  detail: string;
  variant: "success" | "default" | "warning" | "destructive";
} {
  switch (state) {
    case "ready":
      return { label: "可检索", detail: "索引已就绪，可用于出题检索", variant: "success" };
    case "building":
      return { label: "准备中", detail: "正在更新索引…", variant: "default" };
    case "queued":
      return {
        label: "排队中",
        detail:
          queuePosition != null && queuePosition > 1
            ? `排队中（前面还有 ${queuePosition - 1} 个任务）`
            : queuePosition === 1
              ? "排队中（队列第 1 位，即将开始）"
              : "排队中，等待索引构建",
        variant: "warning",
      };
    case "failed":
      return { label: "失败", detail: "索引构建失败，可重试或查看诊断号", variant: "destructive" };
  }
}

export function resolveTopicLastUpdated(
  stats?: {
    last_updated?: number;
    last_any_update_at?: number;
    last_high_freq_at?: number;
  } | null,
): number {
  if (!stats) return 0;
  const coreUpdate =
    typeof stats.last_updated === "number" ? stats.last_updated : (stats.last_any_update_at ?? 0);
  return Math.max(coreUpdate, stats.last_high_freq_at ?? 0);
}

const REBUILD_MESSAGE_MAP: Record<string, string> = {
  "Source changed; follow-up rebuild queued": "源文件已变化，已排队补建索引",
  "Follow-up enqueue cancelled": "后续重建任务已取消",
  "Follow-up enqueue failed": "后续重建任务入队失败",
};

export function translateRebuildMessage(message: string | undefined | null): string {
  const trimmed = (message ?? "").trim();
  if (!trimmed) return "";
  return REBUILD_MESSAGE_MAP[trimmed] ?? trimmed;
}

export interface NormalizedUploadItem {
  savedAs: string;
  originalName: string;
  renamed: boolean;
}

export function normalizeUploadSavedItems(
  result: Partial<UploadCoreKnowledgeResponse> | null | undefined,
  uploadedFilenames: string[],
): NormalizedUploadItem[] {
  const structuredSource = Array.isArray(result?.saved_items)
    ? result.saved_items
    : Array.isArray(result?.items)
      ? result.items
      : null;

  if (structuredSource && structuredSource.length > 0) {
    return structuredSource
      .map((item, idx) => {
        const savedAs = typeof item?.saved_as === "string" ? item.saved_as : "";
        const originalName =
          typeof item?.original_name === "string" && item.original_name
            ? item.original_name
            : uploadedFilenames[idx] ?? savedAs;
        const renamed =
          typeof item?.renamed === "boolean"
            ? item.renamed
            : Boolean(savedAs && originalName && savedAs !== originalName);
        return { savedAs, originalName, renamed };
      })
      .filter((item) => Boolean(item.savedAs));
  }

  const rawSaved = Array.isArray(result?.saved) ? result.saved : [];
  return rawSaved
    .map((entry, idx) => {
      if (entry && typeof entry === "object") {
        const obj = entry as UploadSavedItem;
        const savedAs = typeof obj.saved_as === "string" ? obj.saved_as : "";
        const originalName =
          typeof obj.original_name === "string" && obj.original_name
            ? obj.original_name
            : uploadedFilenames[idx] ?? savedAs;
        const renamed =
          typeof obj.renamed === "boolean"
            ? obj.renamed
            : Boolean(savedAs && originalName && savedAs !== originalName);
        return { savedAs, originalName, renamed };
      }
      const savedAs = typeof entry === "string" ? entry : "";
      const originalName = uploadedFilenames[idx] ?? savedAs;
      const renamed = Boolean(savedAs && originalName && savedAs !== originalName);
      return { savedAs, originalName, renamed };
    })
    .filter((item) => Boolean(item.savedAs));
}

export function formatFileSize(bytes: number | undefined): string {
  if (bytes == null || bytes < 0) return "正文未加载";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatRelativeTime(ms: number | undefined): string {
  if (!ms) return "尚未更新";
  const diff = Date.now() - ms;
  if (diff < 0) return new Date(ms).toLocaleString("zh-CN", { hour12: false });
  if (diff < 60_000) return "刚刚";
  if (diff < 3600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3600_000)} 小时前`;
  if (diff < 7 * 86_400_000) return `${Math.floor(diff / 86_400_000)} 天前`;
  return new Date(ms).toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatAbsoluteTime(ms: number | undefined): string {
  if (!ms) return "—";
  return new Date(ms).toLocaleString("zh-CN", { hour12: false });
}

export function formatCharCount(chars: number | undefined): string {
  const n = chars ?? 0;
  if (n >= 10000) return `${(n / 10000).toFixed(1)} 万字`;
  return `${n} 字`;
}
