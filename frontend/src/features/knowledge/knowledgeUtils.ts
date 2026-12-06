export interface CoreFile {
  filename: string;
  content?: string;
  mtime?: number;
  size?: number;
  version?: string;
  content_loaded?: boolean;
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
