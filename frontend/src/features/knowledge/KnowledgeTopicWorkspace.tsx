import React, { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  Download,
  Eye,
  FileCode,
  FileText,
  Layers,
  Loader2,
  PauseCircle,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import { toast } from "sonner";
import {
  DEFAULT_CORE_PREVIEW_LIMIT,
  MAX_INLINE_CORE_FILE_BYTES,
  downloadCoreKnowledgeRaw,
  getCoreKnowledgeFile,
  type ChunkCounts,
  type HiddenBuiltinFile,
  type KnowledgeStats,
  type KnowledgeTopicOverview,
  type RebuildTaskStatus,
} from "../../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { getTopicIcon } from "../../utils/topicIcons";
import type { TopicInfo } from "../../types/api";
import {
  formatAbsoluteTime,
  formatCharCount,
  formatFileSize,
  formatRelativeTime,
  getIndexStateBadgeInfo,
  resolveTopicLastUpdated,
  type CoreFile,
  type TopicIndexState,
} from "./knowledgeUtils";
import { CoreFileEditor } from "./CoreFileEditor";
import { RebuildTasksCard, RebuildToolbarMenu } from "./IndexRebuildBar";
import { TopicToggleSwitch } from "./TopicToggleSwitch";

const Markdown = lazy(() => import("../../components/ChatBubble").then((m) => ({ default: m.Markdown })));

export interface KnowledgeDraft {
  content: string;
  baseVersion: string | null;
}

export interface KnowledgeTopicWorkspaceProps {
  topics: Record<string, TopicInfo>;
  selected: string;
  tab: "core" | "high_freq";
  onTabChange: (tab: "core" | "high_freq") => void;
  onBackToOverview: () => void;
  onSelectTopic: (key: string) => void;
  onEditTopic: (topic: { key: string; name: string; icon: string }) => void;
  onToggleTopic: (key: string, enabled: boolean) => void;
  togglingTopic: boolean;
  anyDirty: boolean;

  stats: KnowledgeStats | null;
  overviewTopic?: KnowledgeTopicOverview | null;
  chunkCounts: ChunkCounts | null;
  onRefreshStats: () => void;

  rebuildTasks: RebuildTaskStatus[];
  submitting: boolean;
  hasActiveTask: boolean;
  isSharedSeed?: boolean;
  nowSec: number;
  onRebuildCurrent: (force?: boolean) => void;
  onRebuildAll: () => void;
  onRefreshRebuildStatus: () => void;

  coreFiles: CoreFile[];
  coreLoading: boolean;
  coreLoadError: string | null;
  coreLoadedTopic: string | null;
  activeFilename: string | null;
  coreDrafts: Record<string, KnowledgeDraft>;
  coreSaving: string | null;
  coreLoadingFile: string | null;
  coreIsEmpty: boolean;
  conflictNotice: string;
  onSelectCoreFile: (file: CoreFile) => void;
  onRetryLoadCore: () => void;
  onRetryLoadCoreFile: (filename: string) => void;
  onSyncCoreDraft: (filename: string, value: string) => void;
  onSaveCoreFile: (filename: string, content: string) => void;
  onDeleteCoreFile: (file: CoreFile) => void;
  deletingFile: string | null;
  hiddenBuiltins?: HiddenBuiltinFile[];
  restoringFile?: string | null;
  restoreNonce?: number;
  onRestoreModifiedFile?: (filename: string) => void;
  onRestoreHiddenBuiltin?: (filename: string) => void;

  showNewFile: boolean;
  newFileName: string;
  creatingFile: boolean;
  onToggleNewFile: (show: boolean) => void;
  onNewFileNameChange: (val: string) => void;
  onCreateFile: () => void;

  fileInputRef: React.RefObject<HTMLInputElement | null>;
  uploading: boolean;
  onUploadFiles: (files: FileList | null) => void;

  generating: boolean;
  genProgress: string;
  onGenerateCore: () => void;

  highFreq: string;
  highFreqDraft: string;
  highFreqMtime: number;
  highFreqLoading: boolean;
  highFreqLoadError: string | null;
  highFreqLoadedTopic: string | null;
  hfConflict: boolean;
  hfSaving: boolean;
  onRetryLoadHighFreq: () => void;
  onHighFreqChange: (content: string) => void;
  onResetHighFreq: () => void;
  onSaveHighFreq: () => void;
}

export function KnowledgeTopicWorkspace({
  topics,
  selected,
  tab,
  onTabChange,
  onBackToOverview,
  onSelectTopic,
  onEditTopic,
  onToggleTopic,
  togglingTopic,
  anyDirty,
  stats,
  overviewTopic = null,
  chunkCounts,
  onRefreshStats,
  rebuildTasks,
  submitting,
  hasActiveTask,
  isSharedSeed = false,
  nowSec,
  onRebuildCurrent,
  onRebuildAll,
  onRefreshRebuildStatus,
  coreFiles,
  coreLoading,
  coreLoadError,
  coreLoadedTopic,
  activeFilename,
  coreDrafts,
  coreSaving,
  coreLoadingFile,
  coreIsEmpty,
  conflictNotice,
  onSelectCoreFile,
  onRetryLoadCore,
  onRetryLoadCoreFile,
  onSyncCoreDraft,
  onSaveCoreFile,
  onDeleteCoreFile,
  deletingFile,
  hiddenBuiltins = [],
  restoringFile = null,
  restoreNonce = 0,
  onRestoreModifiedFile,
  onRestoreHiddenBuiltin,
  showNewFile,
  newFileName,
  creatingFile,
  onToggleNewFile,
  onNewFileNameChange,
  onCreateFile,
  fileInputRef,
  uploading,
  onUploadFiles,
  generating,
  genProgress,
  onGenerateCore,
  highFreq,
  highFreqDraft,
  highFreqMtime,
  highFreqLoading,
  highFreqLoadError,
  highFreqLoadedTopic,
  hfConflict,
  hfSaving,
  onRetryLoadHighFreq,
  onHighFreqChange,
  onResetHighFreq,
  onSaveHighFreq,
}: KnowledgeTopicWorkspaceProps) {
  const [dragOver, setDragOver] = useState(false);
  const [hfMode, setHfMode] = useState<"edit" | "preview">("edit");
  const [fileQuery, setFileQuery] = useState("");
  const [hiddenOpen, setHiddenOpen] = useState(false);
  const [mobileFilesCollapsed, setMobileFilesCollapsed] = useState(false);
  const [largePreviewMode, setLargePreviewMode] = useState<"raw" | "markdown">("markdown");
  const [downloadingRaw, setDownloadingRaw] = useState(false);
  const editorSectionRef = useRef<HTMLDivElement | null>(null);
  const [windowPreview, setWindowPreview] = useState<{
    key: string;
    offset: number;
    content: string;
    hasMore: boolean;
    loading: boolean;
    error: string | null;
  } | null>(null);

  const topicInfo = topics[selected];
  const topicName = topicInfo?.name || selected;
  const isEnabled = topicInfo?.enabled !== false;
  const topicKeys = Object.keys(topics);

  const visibleCoreFiles = useMemo(
    () => (coreLoadedTopic === selected ? coreFiles : []),
    [coreLoadedTopic, selected, coreFiles],
  );
  const filteredCoreFiles = useMemo(() => {
    const q = fileQuery.trim().toLowerCase();
    if (!q) return visibleCoreFiles;
    return visibleCoreFiles.filter((f) => f.filename.toLowerCase().includes(q));
  }, [visibleCoreFiles, fileQuery]);
  const activeFile = activeFilename
    ? visibleCoreFiles.find((f) => f.filename === activeFilename) ?? null
    : null;
  const activeFileKey = activeFile ? `${selected}:${activeFile.filename}` : "";
  const activeLoadedBytes = useMemo(
    () => (activeFile?.content !== undefined ? new TextEncoder().encode(activeFile.content).length : 0),
    [activeFile?.content],
  );
  const isLargeReadOnlyFile = Boolean(
    activeFile &&
      (activeFile.size ?? 0) > MAX_INLINE_CORE_FILE_BYTES &&
      (activeFile.content === undefined || activeLoadedBytes < (activeFile.size ?? 0)),
  );

  const windowAbortRef = useRef<AbortController | null>(null);
  const windowGenRef = useRef(0);

  const loadWindowSlice = useCallback(
    async (topicKey: string, filename: string, nextOffset: number) => {
      const sliceKey = `${topicKey}:${filename}`;
      windowAbortRef.current?.abort();
      const controller = new AbortController();
      windowAbortRef.current = controller;
      const gen = ++windowGenRef.current;
      setWindowPreview((prev) => ({
        key: sliceKey,
        offset: nextOffset,
        content: prev?.key === sliceKey ? prev.content : "",
        hasMore: prev?.key === sliceKey ? prev.hasMore : false,
        loading: true,
        error: null,
      }));
      try {
        const data = await getCoreKnowledgeFile(
          topicKey,
          filename,
          {
            offset: nextOffset,
            limit: DEFAULT_CORE_PREVIEW_LIMIT,
          },
          controller.signal,
        );
        if (windowGenRef.current !== gen || controller.signal.aborted) return;
        const text = typeof data?.content === "string" ? data.content : "";
        const hasMore =
          typeof data?.total_chars === "number"
            ? (data.offset ?? nextOffset) + text.length < data.total_chars
            : Boolean(data?.truncated);
        setWindowPreview({
          key: sliceKey,
          offset: nextOffset,
          content: text,
          hasMore,
          loading: false,
          error: null,
        });
      } catch (err: unknown) {
        if (
          windowGenRef.current !== gen ||
          controller.signal.aborted ||
          (err as { name?: string })?.name === "AbortError"
        ) {
          return;
        }
        setWindowPreview((prev) => ({
          key: sliceKey,
          offset: nextOffset,
          content: prev?.key === sliceKey ? prev.content : "",
          hasMore: false,
          loading: false,
          error: err instanceof Error ? err.message : "加载预览片段失败",
        }));
      } finally {
        if (windowAbortRef.current === controller) windowAbortRef.current = null;
      }
    },
    [],
  );

  useEffect(() => {
    return () => {
      windowGenRef.current += 1;
      windowAbortRef.current?.abort();
      windowAbortRef.current = null;
    };
  }, [activeFileKey]);

  useEffect(() => {
    if (!activeFile || !isLargeReadOnlyFile) return;
    if (windowPreview?.key === activeFileKey) return;
    if (activeFile.content !== undefined) {
      setWindowPreview({
        key: activeFileKey,
        offset: 0,
        content: activeFile.content,
        hasMore: activeFile.content.length >= DEFAULT_CORE_PREVIEW_LIMIT || activeLoadedBytes < (activeFile.size ?? 0),
        loading: false,
        error: null,
      });
      return;
    }
    if (coreLoadingFile !== activeFile.filename) {
      void loadWindowSlice(selected, activeFile.filename, 0);
    }
  }, [activeFile, activeFileKey, activeLoadedBytes, coreLoadingFile, isLargeReadOnlyFile, loadWindowSlice, selected, windowPreview?.key]);

  const handleDownloadRaw = async (filename: string) => {
    if (downloadingRaw) return;
    setDownloadingRaw(true);
    try {
      await downloadCoreKnowledgeRaw(selected, filename);
    } catch (err: unknown) {
      toast.error(`下载失败: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setDownloadingRaw(false);
    }
  };
  const hfDirty = highFreqDraft !== highFreq;
  const hfLineCount = highFreqDraft === "" ? 0 : highFreqDraft.split("\n").length;
  const latestUpdate = resolveTopicLastUpdated(stats ?? overviewTopic);
  const builtinUpdatedAt = stats?.builtin_updated_at ?? overviewTopic?.builtin_updated_at ?? 0;
  const topicTask = rebuildTasks.find((t) => t.topic === selected);
  const effectiveIndexState: TopicIndexState | undefined =
    topicTask?.state === "running"
      ? "building"
      : topicTask?.state === "pending"
        ? "queued"
        : (stats?.index_state ?? overviewTopic?.index_state) ??
          (topicTask?.state === "failed" ? "failed" : undefined);
  const effectiveQueuePos =
    topicTask?.state === "pending"
      ? (topicTask.queue_position ?? stats?.queue_position ?? overviewTopic?.queue_position)
      : (stats?.queue_position ?? overviewTopic?.queue_position);
  const indexBadgeInfo =
    effectiveIndexState !== undefined
      ? getIndexStateBadgeInfo(effectiveIndexState, effectiveQueuePos)
      : null;

  const [prevSelected, setPrevSelected] = useState(selected);
  if (prevSelected !== selected) {
    setPrevSelected(selected);
    setFileQuery("");
    setHiddenOpen(false);
    setMobileFilesCollapsed(false);
    setHfMode("edit");
  }

  const handleSelectCoreFileRow = useCallback(
    (file: CoreFile) => {
      onSelectCoreFile(file);
      if (typeof window !== "undefined" && window.innerWidth < 1024) {
        window.requestAnimationFrame(() => {
          editorSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        });
      }
    },
    [onSelectCoreFile],
  );

  useEffect(() => {
    if (
      tab !== "high_freq" ||
      !hfDirty ||
      hfSaving ||
      hfConflict ||
      highFreqLoading ||
      Boolean(highFreqLoadError)
    ) {
      return;
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        onSaveHighFreq();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [tab, hfDirty, hfSaving, hfConflict, highFreqLoading, highFreqLoadError, onSaveHighFreq]);

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOver(false);
    if (!uploading) onUploadFiles(e.dataTransfer.files);
  };

  return (
    <div className="sig-page flex flex-1 min-h-0 flex-col overflow-y-auto md:overflow-hidden h-full">
      {/* Top Workspace Header */}
      <header className="border-b border-border bg-card shrink-0">
        <div className="px-3 md:px-6 py-2.5 md:py-3 flex flex-wrap items-center justify-between gap-2.5 md:gap-3 border-b border-border/60">
          <div className="flex items-center gap-2 md:gap-2.5 min-w-0 flex-1 md:flex-initial">
            <Button
              variant="ghost"
              size="sm"
              className="h-8 px-2 md:px-2.5 text-xs text-dim hover:text-text gap-1.5 shrink-0"
              onClick={onBackToOverview}
            >
              <ArrowLeft size={14} /> 全部知识库
            </Button>
            <span className="h-4 w-px bg-border shrink-0" aria-hidden="true" />
            <div
              className={cn(
                "w-7 h-7 rounded-[4px] border flex items-center justify-center shrink-0",
                isEnabled
                  ? "bg-primary/10 border-primary/25 text-primary"
                  : "bg-secondary border-border text-dim",
              )}
            >
              {getTopicIcon(topicInfo?.icon, 15)}
            </div>
            <h1 className="text-sm md:text-base font-semibold text-text truncate min-w-[72px] flex-1 md:flex-initial">
              {topicName}
            </h1>
            {indexBadgeInfo && (
              <Badge
                variant={indexBadgeInfo.variant}
                title={indexBadgeInfo.detail}
                className="text-[10px] gap-1 shrink-0"
              >
                {effectiveIndexState === "building" && <Loader2 size={10} className="animate-spin" />}
                {indexBadgeInfo.label}
              </Badge>
            )}
            <button
              type="button"
              onClick={() =>
                onEditTopic({
                  key: selected,
                  name: topicName,
                  icon: topicInfo?.icon || "FileText",
                })
              }
              title={`编辑「${topicName}」名称与图标`}
              aria-label={`编辑「${topicName}」`}
              className="p-1.5 min-w-8 min-h-8 md:p-1 md:min-w-0 md:min-h-0 inline-flex items-center justify-center rounded text-dim hover:text-primary hover:bg-secondary/80 transition-colors cursor-pointer shrink-0"
            >
              <Pencil size={13} />
            </button>
            {anyDirty && (
              <span
                title="有未保存的修改"
                className="w-2 h-2 rounded-full bg-orange shrink-0 animate-pulse-dot"
              />
            )}
          </div>

          <div className="flex flex-wrap items-center justify-between w-full md:w-auto gap-2 md:gap-3 shrink-0">
            {topicKeys.length > 1 && (
              <select
                aria-label="切换知识领域"
                value={selected}
                onChange={(e) => onSelectTopic(e.target.value)}
                className="inline-block h-8 md:h-7 max-w-[128px] sm:max-w-[160px] rounded-[4px] border border-border bg-bg px-2 text-xs text-dim focus:outline-none focus:border-primary"
              >
                {topicKeys.map((k) => (
                  <option key={k} value={k}>
                    {topics[k]?.name || k}
                    {topics[k]?.enabled === false ? "（已停用）" : ""}
                  </option>
                ))}
              </select>
            )}

            <div className="flex items-center gap-2 rounded-[4px] border border-border bg-bg px-2.5 py-1">
              <span className={cn("text-xs font-medium", isEnabled ? "text-text" : "text-dim")}>
                {isEnabled ? "参与训练" : "已停用训练"}
              </span>
              <TopicToggleSwitch
                checked={isEnabled}
                loading={togglingTopic}
                ariaLabel={`切换「${topicName}」参与训练状态`}
                onChange={(next) => onToggleTopic(selected, next)}
              />
            </div>

            <RebuildToolbarMenu
              topics={topics}
              selected={selected}
              rebuildTasks={rebuildTasks}
              submitting={submitting}
              hasActiveTask={hasActiveTask}
              isSharedSeed={isSharedSeed}
              onRebuildCurrent={() => onRebuildCurrent(false)}
              onForceRebuildCurrent={() => onRebuildCurrent(true)}
              onRebuildAll={onRebuildAll}
            />
          </div>
        </div>

        {/* Tabs & Compact Stats Strip */}
        <div className="px-3 md:px-6 flex flex-wrap items-center justify-between gap-2 sm:gap-3">
          <div className="flex items-center">
            {(["core", "high_freq"] as const).map((t) => (
              <button
                key={t}
                type="button"
                data-active={tab === t}
                className={cn(
                  "sig-workspace-tab px-4 py-2.5 md:px-5 text-sm transition-colors cursor-pointer",
                  tab === t
                    ? "text-text font-medium"
                    : "text-dim hover:text-text",
                )}
                onClick={() => onTabChange(t)}
              >
                {t === "core" ? "核心知识库" : "高频题库"}
              </button>
            ))}
          </div>

          {stats && (
            <div className="flex items-center gap-3 sm:gap-4 text-[11px] text-dim py-1.5 sm:py-2 font-mono tabular-nums flex-nowrap overflow-x-auto w-full sm:w-auto max-w-full">
              <span className="flex items-center gap-1 whitespace-nowrap shrink-0" title="核心知识文件总数">
                <FileText size={12} className="text-info/80" />
                {stats.file_count} 文档 · {formatCharCount(stats.total_chars)}
              </span>
              <span className="flex items-center gap-1 whitespace-nowrap shrink-0" title="向量化切片数">
                <Layers size={12} className="text-primary/80" />
                {stats.chunk_count ?? 0} 向量块
                {chunkCounts ? ` / 全库 ${chunkCounts.total}` : ""}
              </span>
              <span className="flex items-center gap-1 whitespace-nowrap shrink-0" title={formatAbsoluteTime(stats.last_evolved_at)}>
                <Sparkles size={12} className="text-green/80" />
                {stats.evolution_count} 次沉淀
              </span>
              <span
                className="flex items-center gap-1 whitespace-nowrap shrink-0"
                title={
                  latestUpdate
                    ? `${formatAbsoluteTime(latestUpdate)}${builtinUpdatedAt ? ` · 内置更新于 ${formatAbsoluteTime(builtinUpdatedAt)}` : ""}`
                    : builtinUpdatedAt
                      ? `内置更新于 ${formatAbsoluteTime(builtinUpdatedAt)}`
                      : "尚未更新"
                }
              >
                <Clock size={12} />
                {latestUpdate ? formatRelativeTime(latestUpdate) : "尚未更新"}
              </span>
              <button
                type="button"
                onClick={onRefreshStats}
                className="text-dim hover:text-text transition-colors cursor-pointer shrink-0"
                title="刷新统计"
                aria-label="刷新统计"
              >
                <RefreshCw size={12} />
              </button>
            </div>
          )}
        </div>
      </header>

      {/* Scrollable Workspace Content */}
      <div className="sig-workspace-scroll flex-none md:flex-1 md:min-h-0 md:overflow-y-auto p-3 pb-24 md:p-6">
        <div className="max-w-6xl mx-auto space-y-4">
          {!isEnabled && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-border bg-secondary/40 px-4 py-2.5 text-xs text-dim"
            >
              <div className="flex items-center gap-2">
                <PauseCircle size={14} className="text-orange shrink-0" />
                <span>
                  该领域当前未启用训练，不会进入出题、检索、推荐与自动写回；你仍可在此正常编辑文档和重建索引。
                </span>
              </div>
              <Button
                size="sm"
                variant="outline"
                className="h-7 text-xs shrink-0"
                disabled={togglingTopic}
                onClick={() => onToggleTopic(selected, true)}
              >
                开启参与训练
              </Button>
            </div>
          )}

          <RebuildTasksCard
            topics={topics}
            rebuildTasks={rebuildTasks}
            hasActiveTask={hasActiveTask}
            nowSec={nowSec}
            onRefresh={onRefreshRebuildStatus}
          />

          {tab === "core" ? (
            <div key="tab-core" className="animate-fade-in flex flex-col lg:flex-row gap-4 items-start">
              {/* Left Column: File Directory + Upload Dropzone */}
              <Card interactive={false} className="w-full lg:w-[320px] shrink-0 overflow-hidden">
                <CardContent className="p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="text-xs font-semibold text-text whitespace-nowrap">知识文档</span>
                      {visibleCoreFiles.length > 0 && (
                        <Badge variant="outline" className="sig-num text-[10px] px-1.5 py-0 shrink-0">
                          {visibleCoreFiles.length}
                        </Badge>
                      )}
                      {mobileFilesCollapsed && activeFilename && (
                        <Badge variant="secondary" className="lg:hidden text-[10px] px-1.5 py-0 max-w-[120px] truncate">
                          {activeFilename}
                        </Badge>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      {visibleCoreFiles.length > 0 && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          aria-expanded={!mobileFilesCollapsed}
                          className="lg:hidden h-7 px-2 text-xs text-dim hover:text-text"
                          onClick={() => setMobileFilesCollapsed((v) => !v)}
                        >
                          {mobileFilesCollapsed ? `展开目录 (${visibleCoreFiles.length})` : "收起目录"}
                        </Button>
                      )}
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-7 px-2.5 text-xs"
                        onClick={() => {
                          if (mobileFilesCollapsed) setMobileFilesCollapsed(false);
                          onToggleNewFile(!showNewFile);
                        }}
                      >
                        <Plus size={12} /> 新增
                      </Button>
                      <input
                        ref={fileInputRef}
                        type="file"
                        accept=".md,.txt,.py,text/markdown,text/plain,text/x-python"
                        multiple
                        className="hidden"
                        onChange={(e) => onUploadFiles(e.target.files)}
                      />
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-7 px-2.5 text-xs"
                        onClick={() => fileInputRef.current?.click()}
                        disabled={uploading}
                      >
                        {uploading ? <Loader2 size={12} className="animate-spin" /> : <Upload size={12} />} 上传文档
                      </Button>
                    </div>
                  </div>

                  <div className={cn("space-y-3", mobileFilesCollapsed && "hidden lg:block")}>
                  {showNewFile && (
                    <div className="flex gap-1.5">
                      <Input
                        className="py-0 h-9 sm:h-7 text-base sm:text-xs flex-1"
                        placeholder="文件名 (例: 装饰器.md / demo.py)"
                        value={newFileName}
                        disabled={creatingFile}
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => onNewFileNameChange(e.target.value)}
                        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                          if (e.key === "Enter" && !e.nativeEvent.isComposing) onCreateFile();
                        }}
                        autoFocus
                      />
                      <Button
                        variant="default"
                        size="sm"
                        className="h-9 sm:h-7 text-xs px-2.5"
                        disabled={creatingFile || !newFileName.trim()}
                        onClick={onCreateFile}
                      >
                        {creatingFile ? "..." : "创建"}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-9 sm:h-7 text-xs px-2"
                        disabled={creatingFile}
                        onClick={() => {
                          onToggleNewFile(false);
                          onNewFileNameChange("");
                        }}
                      >
                        取消
                      </Button>
                    </div>
                  )}

                  {/* Clickable Drag & Drop Upload Zone */}
                  <div
                    role="button"
                    tabIndex={0}
                    aria-label="点击或拖拽上传知识文档（.md / .txt / .py）"
                    onClick={() => {
                      if (!uploading) fileInputRef.current?.click();
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        if (!uploading) fileInputRef.current?.click();
                      }
                    }}
                    onDragOver={(e) => {
                      e.preventDefault();
                      setDragOver(true);
                    }}
                    onDragLeave={() => setDragOver(false)}
                    onDrop={handleDrop}
                    className={cn(
                      "rounded-[4px] border border-dashed px-3 py-2 text-[11px] text-dim transition-colors flex items-center justify-between gap-2 cursor-pointer",
                      dragOver
                        ? "border-primary bg-primary/8 text-primary"
                        : "border-border/80 bg-secondary/20 hover:border-primary/60 hover:bg-primary/[0.03]",
                    )}
                  >
                    <div className="space-y-0.5">
                      <div>点击或拖拽 .md / .txt / .py 文件到此处上传（单次 ≤ 50 个，单文件 ≤ 32MB）</div>
                      <div className="text-[10px] text-dim/80">新建与上传均支持 .md / .txt / .py</div>
                    </div>
                  </div>

                  {coreIsEmpty && (
                    <Button
                      variant="outline"
                      size="sm"
                      className="w-full border-primary/40 text-primary"
                      onClick={onGenerateCore}
                      disabled={generating}
                    >
                      {generating ? (
                        <>
                          <Loader2 size={13} className="animate-spin" />
                          {genProgress || "正在生成..."}
                        </>
                      ) : (
                        <>
                          <Sparkles size={13} /> AI 生成基础内容
                        </>
                      )}
                    </Button>
                  )}

                  {(visibleCoreFiles.length > 4 || Boolean(fileQuery)) && (
                    <div className="relative">
                      <Search
                        size={12}
                        className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-dim"
                      />
                      <Input
                        value={fileQuery}
                        onChange={(e) => setFileQuery(e.target.value)}
                        placeholder="筛选文档..."
                        aria-label="筛选知识文档"
                        className={cn("py-0 h-9 sm:h-7 pl-7 text-base sm:text-xs", fileQuery && "pr-8 sm:pr-7")}
                      />
                      {fileQuery && (
                        <button
                          type="button"
                          onClick={() => setFileQuery("")}
                          aria-label="清空文档筛选"
                          className="absolute right-1.5 top-1/2 -translate-y-1/2 p-1.5 sm:p-0.5 rounded text-dim hover:text-text cursor-pointer"
                        >
                          <X size={11} />
                        </button>
                      )}
                    </div>
                  )}

                  {/* File List */}
                  {(coreLoading || coreLoadedTopic !== selected) && !coreLoadError && visibleCoreFiles.length === 0 ? (
                    <div className="py-10 text-dim text-xs flex items-center justify-center gap-2">
                      <Loader2 size={14} className="animate-spin text-primary" /> 正在加载知识文件...
                    </div>
                  ) : coreLoadError && visibleCoreFiles.length === 0 ? (
                    <div className="py-8 text-center space-y-2 text-xs text-dim">
                      <div className="flex items-center justify-center gap-1.5 text-red">
                        <AlertCircle size={13} /> 加载失败：{coreLoadError}
                      </div>
                      <Button variant="outline" size="sm" onClick={onRetryLoadCore}>
                        <RefreshCw size={12} /> 重试
                      </Button>
                    </div>
                  ) : visibleCoreFiles.length === 0 ? (
                    <div className="py-8 text-center text-xs text-dim">该领域暂无知识文件</div>
                  ) : filteredCoreFiles.length === 0 ? (
                    <div className="py-6 text-center space-y-2 text-xs text-dim">
                      <div>没有匹配「{fileQuery}」的文档</div>
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-7 text-xs"
                        onClick={() => setFileQuery("")}
                      >
                        清空筛选
                      </Button>
                    </div>
                  ) : (
                    <div
                      className={cn(
                        "flex flex-col gap-1.5",
                        filteredCoreFiles.length > 4 &&
                          "max-h-[220px] overflow-y-auto overscroll-contain lg:max-h-none lg:overflow-visible",
                      )}
                    >
                      {filteredCoreFiles.map((f) => {
                        const draft = coreDrafts[f.filename];
                        const fileDirty = Boolean(draft && draft.content !== f.content);
                        const isAutoDeposit = f.filename === "自动沉淀.md";
                        const isSelected = activeFilename === f.filename;
                        const isLoading = coreLoadingFile === f.filename;
                        const isPython = f.filename.toLowerCase().endsWith(".py");

                        return (
                          <div
                            key={f.filename}
                            onClick={(e) => {
                              if ((e.target as HTMLElement).closest("button")) return;
                              handleSelectCoreFileRow(f);
                            }}
                            className={cn(
                              "group relative flex items-center justify-between gap-2 rounded-[4px] border px-3 py-2 text-left transition-colors cursor-pointer",
                              isSelected
                                ? "border-primary/50 border-l-2 border-l-primary bg-primary/[0.06] text-text"
                                : "border-border/70 bg-bg/60 hover:bg-secondary/50 text-text",
                              fileDirty && "ring-1 ring-orange/40",
                            )}
                          >
                            <button
                              type="button"
                              aria-current={isSelected ? "true" : undefined}
                              onClick={() => handleSelectCoreFileRow(f)}
                              className="min-w-0 flex-1 text-left rounded-[2px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 cursor-pointer"
                            >
                              <div className="flex items-center gap-1.5 min-w-0">
                                {isPython ? (
                                  <FileCode size={12} className="shrink-0 text-dim" />
                                ) : (
                                  <FileText size={12} className="shrink-0 text-dim" />
                                )}
                                <span className="text-xs font-medium truncate">{f.filename}</span>
                                {f.origin === "builtin" && (
                                  <Badge
                                    variant="secondary"
                                    className="text-[9px] px-1 py-0 shrink-0"
                                  >
                                    内置
                                  </Badge>
                                )}
                                {f.origin === "modified" && (
                                  <Badge
                                    variant="warning"
                                    title="你修改过这份内置文档，之后内置版本的更新不会覆盖你的修改"
                                    className="text-[9px] px-1 py-0 shrink-0"
                                  >
                                    已修改
                                  </Badge>
                                )}
                                {isAutoDeposit && (
                                  <Badge
                                    variant="outline"
                                    className="text-[9px] px-1 py-0 bg-primary/10 border-primary/30 text-primary shrink-0"
                                  >
                                    自动沉淀
                                  </Badge>
                                )}
                                {fileDirty && (
                                  <Badge
                                    variant="outline"
                                    className="text-[9px] px-1 py-0 bg-orange/10 border-orange/30 text-orange shrink-0"
                                  >
                                    未保存
                                  </Badge>
                                )}
                              </div>
                              <div className="mt-1 flex items-center gap-2 text-[10px] text-dim font-mono tabular-nums pl-[18px]">
                                <span>
                                  {f.content === undefined ? formatFileSize(f.size) : `${f.content.length} 字`}
                                </span>
                                {f.origin !== "builtin" && f.mtime ? (
                                  <span>· {formatRelativeTime(f.mtime)}</span>
                                ) : null}
                              </div>
                            </button>

                            <div className="flex items-center gap-1 shrink-0">
                              {isLoading && <Loader2 size={12} className="animate-spin text-primary" />}
                              <button
                                type="button"
                                disabled={deletingFile === f.filename || coreSaving === f.filename}
                                className="text-dim cursor-pointer p-2 -mr-1 min-w-8 min-h-8 inline-flex items-center justify-center lg:p-1 lg:mr-0 lg:min-w-0 lg:min-h-0 rounded opacity-60 hover:text-red hover:opacity-100 transition-all disabled:opacity-30 disabled:pointer-events-none"
                                title={f.origin === "builtin" ? "隐藏内置文档" : "删除文件"}
                                aria-label={`删除 ${f.filename}`}
                                onClick={(e: React.MouseEvent) => {
                                  e.stopPropagation();
                                  onDeleteCoreFile(f);
                                }}
                              >
                                <X size={13} />
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {hiddenBuiltins.length > 0 && (
                    <div className="pt-2 border-t border-border/70">
                      <button
                        type="button"
                        aria-expanded={hiddenOpen}
                        onClick={() => setHiddenOpen((v) => !v)}
                        className="w-full flex items-center justify-between gap-2 py-1 text-xs text-dim hover:text-text transition-colors cursor-pointer"
                      >
                        <span className="flex items-center gap-1.5 font-medium">
                          {hiddenOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                          已隐藏的内置文档（{hiddenBuiltins.length}）
                        </span>
                      </button>
                      {hiddenOpen && (
                        <div className="mt-2 flex flex-col gap-1.5">
                          {hiddenBuiltins.map((item) => (
                            <div
                              key={item.filename}
                              className="flex items-center justify-between gap-2 rounded-[4px] border border-border/60 bg-secondary/20 px-2.5 py-1.5 text-xs"
                            >
                              <div className="min-w-0 flex-1">
                                <div className="truncate text-text/80">{item.filename}</div>
                                <div className="text-[10px] text-dim font-mono">
                                  {formatFileSize(item.size)}
                                </div>
                              </div>
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                className="h-8 px-2.5 lg:h-6 lg:px-2 text-[11px] gap-1 shrink-0"
                                disabled={restoringFile === item.filename || !onRestoreHiddenBuiltin}
                                onClick={() => onRestoreHiddenBuiltin?.(item.filename)}
                              >
                                {restoringFile === item.filename ? (
                                  <Loader2 size={11} className="animate-spin" />
                                ) : (
                                  <RotateCcw size={11} />
                                )}
                                恢复
                              </Button>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                  </div>
                </CardContent>
              </Card>

              {/* Right Column: Wide File Editor */}
              <div ref={editorSectionRef} className="flex-1 min-w-0 w-full">
                {!activeFile ? (
                  <Card interactive={false} className="border-dashed">
                    <CardContent className="min-h-[260px] sm:min-h-[360px] lg:min-h-[420px] flex flex-col items-center justify-center p-8 text-center gap-3">
                      <FileText size={28} className="text-dim/60" />
                      <div>
                        <div className="text-sm font-medium text-text">
                          {visibleCoreFiles.length > 0 ? "选择左侧文档开始查看或编辑" : "该领域还没有核心文档"}
                        </div>
                        <p className="text-xs text-dim mt-1">
                          AI 出题与评分会优先检索这里的知识点内容
                        </p>
                      </div>
                      {visibleCoreFiles.length > 0 && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => onSelectCoreFile(visibleCoreFiles[0])}
                        >
                          打开 {visibleCoreFiles[0].filename}
                        </Button>
                      )}
                    </CardContent>
                  </Card>
                ) : (
                  <Card key={`${selected}:${activeFile.filename}`} interactive={false} className="animate-fade-in">
                    <CardContent className="p-4 md:p-5">
                      <div className="flex flex-wrap items-center justify-between gap-2 pb-3 mb-3 border-b border-border">
                        <div className="flex items-center gap-2 min-w-0">
                          {activeFile.filename.toLowerCase().endsWith(".py") ? (
                            <FileCode size={15} className="text-primary shrink-0" />
                          ) : (
                            <FileText size={15} className="text-primary shrink-0" />
                          )}
                          <span className="text-sm font-semibold truncate">{activeFile.filename}</span>
                          {activeFile.origin === "builtin" && (
                            <Badge variant="secondary" className="text-[10px] shrink-0">
                              内置
                            </Badge>
                          )}
                          {activeFile.origin === "modified" && (
                            <Badge
                              variant="warning"
                              title="你修改过这份内置文档，之后内置版本的更新不会覆盖你的修改"
                              className="text-[10px] shrink-0"
                            >
                              已修改
                            </Badge>
                          )}
                          {activeFile.filename === "自动沉淀.md" && (
                            <Badge
                              variant="outline"
                              className="text-[10px] bg-primary/10 border-primary/30 text-primary"
                            >
                              <Sparkles size={10} className="mr-0.5" /> 自动沉淀
                            </Badge>
                          )}
                        </div>
                        <div className="text-[11px] text-dim font-mono tabular-nums flex items-center gap-3">
                          {isLargeReadOnlyFile ? (
                            <span>{formatFileSize(activeFile.size)}</span>
                          ) : (
                            activeFile.content !== undefined && <span>{activeFile.content.length} 字</span>
                          )}
                          {activeFile.origin !== "builtin" && activeFile.mtime ? (
                            <span title={formatAbsoluteTime(activeFile.mtime)}>
                              更新于 {formatRelativeTime(activeFile.mtime)}
                            </span>
                          ) : null}
                          {isLargeReadOnlyFile && (
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              className="h-7 px-2.5 text-xs gap-1"
                              disabled={downloadingRaw}
                              onClick={() => void handleDownloadRaw(activeFile.filename)}
                            >
                              {downloadingRaw ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />}
                              下载原文件
                            </Button>
                          )}
                        </div>
                      </div>

                      {isLargeReadOnlyFile ? (
                        (() => {
                          const currentSlice = windowPreview?.key === activeFileKey ? windowPreview : null;
                          const sliceText = currentSlice?.content ?? activeFile.content ?? "";
                          const sliceOffset = currentSlice?.offset ?? 0;
                          const sliceLoading = Boolean(currentSlice?.loading || coreLoadingFile === activeFile.filename);
                          const isMd = activeFile.filename.toLowerCase().endsWith(".md");
                          return (
                            <div className="space-y-3 animate-fade-in">
                              <div
                                role="status"
                                className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-primary/30 bg-primary/5 px-3.5 py-2.5 text-xs text-text"
                              >
                                <div className="space-y-0.5 min-w-0 flex-1">
                                  <div className="font-medium">
                                    大文档分段只读预览（总大小 {formatFileSize(activeFile.size)}，超过 768 KB 在线直编阈值）
                                  </div>
                                  <div className="text-dim">
                                    当前显示第 {sliceOffset.toLocaleString()} – {(sliceOffset + sliceText.length).toLocaleString()} 字；完整查看或离线编辑请点击「下载原文件」。
                                  </div>
                                </div>
                                <div className="flex items-center gap-1.5 shrink-0">
                                  <Button
                                    type="button"
                                    variant="outline"
                                    size="sm"
                                    className="h-7 px-2 text-xs"
                                    disabled={sliceLoading || sliceOffset <= 0}
                                    onClick={() =>
                                      void loadWindowSlice(
                                        selected,
                                        activeFile.filename,
                                        Math.max(0, sliceOffset - DEFAULT_CORE_PREVIEW_LIMIT),
                                      )
                                    }
                                  >
                                    <ChevronLeft size={12} /> 上一段
                                  </Button>
                                  <Button
                                    type="button"
                                    variant="outline"
                                    size="sm"
                                    className="h-7 px-2 text-xs"
                                    disabled={sliceLoading || !(currentSlice?.hasMore ?? true)}
                                    onClick={() =>
                                      void loadWindowSlice(
                                        selected,
                                        activeFile.filename,
                                        sliceOffset + DEFAULT_CORE_PREVIEW_LIMIT,
                                      )
                                    }
                                  >
                                    下一段 <ChevronRight size={12} />
                                  </Button>
                                </div>
                              </div>

                              {isMd && (
                                <div className="flex items-center gap-1">
                                  <button
                                    type="button"
                                    onClick={() => setLargePreviewMode("markdown")}
                                    className={cn(
                                      "inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors cursor-pointer",
                                      largePreviewMode === "markdown"
                                        ? "bg-surface text-primary border-primary/50 shadow-xs"
                                        : "text-dim border-transparent hover:text-text hover:bg-secondary/60",
                                    )}
                                  >
                                    <Eye size={12} /> 排版预览
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setLargePreviewMode("raw")}
                                    className={cn(
                                      "inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors cursor-pointer",
                                      largePreviewMode === "raw"
                                        ? "bg-surface text-primary border-primary/50 shadow-xs"
                                        : "text-dim border-transparent hover:text-text hover:bg-secondary/60",
                                    )}
                                  >
                                    <FileText size={12} /> 源码预览
                                  </button>
                                </div>
                              )}

                              {sliceLoading && !sliceText ? (
                                <div className="min-h-[320px] flex items-center justify-center gap-2 text-sm text-dim">
                                  <Loader2 size={18} className="animate-spin text-primary" />
                                  <span>正在加载文档预览片段...</span>
                                </div>
                              ) : currentSlice?.error && !sliceText ? (
                                <div className="min-h-[280px] flex flex-col items-center justify-center gap-3 text-sm text-dim">
                                  <span className="text-red">预览加载失败：{currentSlice.error}</span>
                                  <div className="flex items-center gap-2">
                                    <Button
                                      variant="outline"
                                      size="sm"
                                      onClick={() => void loadWindowSlice(selected, activeFile.filename, sliceOffset)}
                                    >
                                      <RefreshCw size={13} /> 重试预览
                                    </Button>
                                    <Button
                                      variant="default"
                                      size="sm"
                                      disabled={downloadingRaw}
                                      onClick={() => void handleDownloadRaw(activeFile.filename)}
                                    >
                                      <Download size={13} /> 下载原文件
                                    </Button>
                                  </div>
                                </div>
                              ) : isMd && largePreviewMode === "markdown" ? (
                                <div className="w-full min-h-[260px] sm:min-h-[360px] lg:min-h-[420px] p-4 rounded-md border border-border bg-bg text-text text-sm leading-relaxed md-content">
                                  <Suspense fallback={<div className="text-xs text-dim">正在渲染预览…</div>}>
                                    <Markdown>{sliceText || "*（空白片段）*"}</Markdown>
                                  </Suspense>
                                </div>
                              ) : (
                                <pre className="w-full min-h-[260px] sm:min-h-[360px] lg:min-h-[420px] p-3.5 rounded-md border border-border bg-bg text-text text-[12px] font-mono leading-relaxed whitespace-pre-wrap break-words overflow-x-auto">
                                  {sliceText}
                                </pre>
                              )}
                            </div>
                          );
                        })()
                      ) : activeFile.content === undefined ? (
                        <div className="min-h-[360px] flex flex-col items-center justify-center gap-3 text-sm text-dim">
                          {coreLoadingFile === activeFile.filename ? (
                            <>
                              <Loader2 size={20} className="animate-spin text-primary" />
                              <span>正在加载正文...</span>
                            </>
                          ) : (
                            <>
                              <span>正文未加载</span>
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={() => onRetryLoadCoreFile(activeFile.filename)}
                              >
                                <RefreshCw size={14} /> 重试
                              </Button>
                            </>
                          )}
                        </div>
                      ) : (
                        (() => {
                          const draft = coreDrafts[activeFile.filename];
                          const fileDirty = Boolean(draft && draft.content !== activeFile.content);
                          const conflict =
                            fileDirty && (!draft.baseVersion || draft.baseVersion !== activeFile.version);
                          return (
                            <>
                              {conflict && (
                                <div
                                  role="alert"
                                  className="flex items-start gap-2 rounded-[6px] border border-orange/40 bg-orange/10 px-3.5 py-2.5 text-xs text-text mb-3"
                                >
                                  <AlertCircle size={15} className="text-orange shrink-0 mt-0.5" />
                                  <span>{conflictNotice}</span>
                                </div>
                              )}
                              <CoreFileEditor
                                key={`${selected}:${activeFile.filename}:${restoreNonce}`}
                                filename={activeFile.filename}
                                savedContent={activeFile.content}
                                initialDraft={draft?.content}
                                conflict={conflict}
                                saving={coreSaving}
                                canRestore={
                                  activeFile.origin === "modified" || activeFile.restorable === true
                                }
                                restoring={restoringFile === activeFile.filename}
                                onRestore={onRestoreModifiedFile}
                                onSync={onSyncCoreDraft}
                                onSave={onSaveCoreFile}
                              />
                            </>
                          );
                        })()
                      )}
                    </CardContent>
                  </Card>
                )}
              </div>
            </div>
          ) : (
            /* High-Frequency Bank Tab with Edit / Preview Toggle */
            <Card key="tab-high-freq" interactive={false} className="animate-fade-in">
              <CardContent className="p-4 md:p-5">
                <div className="flex flex-wrap items-center justify-between gap-3 pb-3 mb-3 border-b border-border">
                  <div className="text-[13px] text-dim flex items-center gap-2 flex-wrap">
                    <span>标记的高频面试考点，出题时会优先覆盖。支持 Markdown 格式。</span>
                    {highFreqMtime > 0 && (
                      <span className="text-[11px] text-dim/70" title={formatAbsoluteTime(highFreqMtime)}>
                        · 最后更新 {formatRelativeTime(highFreqMtime)}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => setHfMode("edit")}
                      className={cn(
                        "inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors cursor-pointer",
                        hfMode === "edit"
                          ? "bg-primary/10 text-primary border-primary/35"
                          : "text-dim border-transparent hover:text-text hover:bg-secondary/60",
                      )}
                    >
                      <Pencil size={12} /> 编辑源码
                    </button>
                    <button
                      type="button"
                      onClick={() => setHfMode("preview")}
                      className={cn(
                        "inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium border transition-colors cursor-pointer",
                        hfMode === "preview"
                          ? "bg-primary/10 text-primary border-primary/35"
                          : "text-dim border-transparent hover:text-text hover:bg-secondary/60",
                      )}
                    >
                      <Eye size={12} /> 预览排版
                    </button>
                  </div>
                </div>

                {(highFreqLoading || highFreqLoadedTopic !== selected) && !highFreqLoadError ? (
                  <div className="min-h-[360px] flex items-center justify-center gap-2 text-sm text-dim">
                    <Loader2 size={16} className="animate-spin text-primary" /> 正在加载高频题库...
                  </div>
                ) : highFreqLoadError ? (
                  <div className="min-h-[360px] flex flex-col items-center justify-center gap-3 text-sm text-dim">
                    <span>高频题库加载失败：{highFreqLoadError}</span>
                    <Button variant="outline" size="sm" onClick={onRetryLoadHighFreq}>
                      <RefreshCw size={14} /> 重试
                    </Button>
                  </div>
                ) : (
                  <div>
                    {hfConflict && (
                      <div
                        role="alert"
                        className="flex items-start gap-2 rounded-[6px] border border-orange/40 bg-orange/10 px-3.5 py-2.5 text-xs text-text mb-3"
                      >
                        <AlertCircle size={15} className="text-orange shrink-0 mt-0.5" />
                        <span>{conflictNotice}</span>
                      </div>
                    )}
                    {hfMode === "preview" ? (
                      <div
                        key="hf-preview"
                        className="animate-fade-in w-full min-h-[260px] sm:min-h-[360px] lg:min-h-[420px] p-4 rounded-md border border-border bg-bg text-text text-sm leading-relaxed md-content"
                      >
                        <Suspense fallback={<div className="text-xs text-dim">正在渲染预览…</div>}>
                          <Markdown>{highFreqDraft || "*（高频题库暂无内容）*"}</Markdown>
                        </Suspense>
                      </div>
                    ) : (
                      <textarea
                        key="hf-edit"
                        className="animate-fade-in w-full min-h-[260px] sm:min-h-[360px] lg:min-h-[420px] p-3.5 rounded-md border border-border bg-bg text-text text-[13px] font-mono leading-relaxed resize-y focus:outline-none focus:border-primary"
                        value={highFreqDraft}
                        onChange={(e) => onHighFreqChange(e.target.value)}
                        placeholder={
                          "# 高频题\n\n## 1. xxx原理是什么？为什么这样设计？\n\n## 2. 实际项目中遇到xxx问题怎么解决？"
                        }
                      />
                    )}
                    <div className="flex flex-wrap gap-2 mt-3 justify-between items-center">
                      <div className="text-[11px] text-dim font-mono tabular-nums flex items-center gap-2">
                        <span>{highFreqDraft.length} 字 · {hfLineCount} 行</span>
                        {hfDirty && !hfConflict && (
                          <span className="hidden sm:inline text-dim/70">· Ctrl/Cmd+S 保存</span>
                        )}
                      </div>
                      <div className="flex flex-wrap justify-end gap-2 items-center ml-auto">
                        {hfSaving && <span className="text-xs text-dim mr-2">保存中...</span>}
                        {hfDirty && (
                          <Button variant="outline" size="sm" className="min-h-9 sm:min-h-8" onClick={onResetHighFreq}>
                            撤销修改
                          </Button>
                        )}
                        <Button
                          variant="default"
                          size="sm"
                          className="min-h-9 sm:min-h-8"
                          onClick={onSaveHighFreq}
                          disabled={!hfDirty || hfSaving || hfConflict}
                        >
                          {hfSaving ? (
                            <>
                              <Loader2 size={14} className="animate-spin" /> 保存中
                            </>
                          ) : (
                            "保存"
                          )}
                        </Button>
                      </div>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
