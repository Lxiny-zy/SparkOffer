import React, { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { AlertCircle, ChevronDown, ChevronRight, Loader2, RefreshCw, Sparkles, Upload, X } from "lucide-react";
import { toast } from "sonner";
import {
  getTopics,
  getCoreKnowledge,
  updateCoreKnowledge,
  createCoreKnowledge,
  getCoreKnowledgeFile,
  deleteCoreKnowledge,
  getHighFreq,
  updateHighFreq,
  createTopic,
  deleteTopic,
  generateKnowledge,
  getKnowledgeStats,
  uploadCoreKnowledgeFiles,
  getChunkCounts,
  type KnowledgeStats,
  type ChunkCounts,
} from "../api/interview";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Card } from "@/components/ui/card";
import useDraftPersist, { readDraft } from "../hooks/useDraftPersist";
import type { TopicInfo } from "../types/api";
import {
  formatAbsoluteTime,
  formatFileSize,
  formatRelativeTime,
  hasOwnContent,
  type CoreFile,
} from "../features/knowledge/knowledgeUtils";
import { CoreFileEditor } from "../features/knowledge/CoreFileEditor";
import { KnowledgeTopicRail } from "../features/knowledge/KnowledgeTopicRail";
import {
  KnowledgeEvolutionCard,
  RebuildTasksCard,
  RebuildToolbarMenu,
} from "../features/knowledge/IndexRebuildBar";
import { useIndexRebuildPolling } from "../features/knowledge/useIndexRebuildPolling";

export default function Knowledge() {
  const [topics, setTopics] = useState<Record<string, TopicInfo>>({});
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<"core" | "high_freq">("core");
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const [coreFiles, setCoreFiles] = useState<CoreFile[]>([]);
  const [coreLoading, setCoreLoading] = useState(false);
  const [coreLoadError, setCoreLoadError] = useState<string | null>(null);
  const [topicsLoadError, setTopicsLoadError] = useState<string | null>(null);
  const [coreLoadedTopic, setCoreLoadedTopic] = useState<string | null>(null);
  const [expandedFile, setExpandedFile] = useState<string | null>(null);
  const [editContent, setEditContent] = useState<Record<string, string>>({});
  const [coreSaving, setCoreSaving] = useState<string | null>(null);
  const [coreLoadingFile, setCoreLoadingFile] = useState<string | null>(null);

  const [highFreq, setHighFreq] = useState("");
  const [highFreqDraft, setHighFreqDraft] = useState("");
  const [highFreqMtime, setHighFreqMtime] = useState(0);
  const [highFreqVersion, setHighFreqVersion] = useState<string | undefined>(undefined);
  const [highFreqLoading, setHighFreqLoading] = useState(false);
  const [highFreqLoadError, setHighFreqLoadError] = useState<string | null>(null);
  const [highFreqLoadedTopic, setHighFreqLoadedTopic] = useState<string | null>(null);
  const [hfSaving, setHfSaving] = useState(false);

  const [stats, setStats] = useState<KnowledgeStats | null>(null);
  const [chunkCounts, setChunkCounts] = useState<ChunkCounts | null>(null);

  const [newFileName, setNewFileName] = useState("");
  const [showNewFile, setShowNewFile] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [genProgress, setGenProgress] = useState("");
  const [uploading, setUploading] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const topicGenerationRef = useRef(0);
  const coreFileRequestRef = useRef(0);
  const coreListRequestRef = useRef(0);
  const highFreqRequestRef = useRef(0);
  const selectedRef = useRef<string | null>(null);

  useEffect(() => {
    selectedRef.current = selected;
  }, [selected]);

  const refreshTopics = useCallback(async () => {
    const t = await getTopics();
    setTopics(t);
    return t;
  }, []);

  const loadTopics = useCallback(async () => {
    try {
      const t = await refreshTopics();
      setTopicsLoadError(null);
      const keys = Object.keys(t);
      setSelected((current) => (current && current in t ? current : keys[0] ?? null));
    } catch (error: unknown) {
      setTopicsLoadError(error instanceof Error ? error.message : "无法加载训练领域");
    }
  }, [refreshTopics]);

  const loadChunkCounts = useCallback(async () => {
    try {
      setChunkCounts(await getChunkCounts());
    } catch {
      /* best-effort */
    }
  }, []);

  useEffect(() => {
    void loadTopics();
    void loadChunkCounts();
  }, [loadTopics, loadChunkCounts]);

  const loadCore = useCallback(async (topic: string, generation = topicGenerationRef.current) => {
    if (generation !== topicGenerationRef.current || selectedRef.current !== topic) return;
    const requestId = ++coreListRequestRef.current;
    setCoreLoading(true);
    setCoreLoadError(null);
    try {
      const payload: any = await getCoreKnowledge(topic);
      const rawFiles: CoreFile[] = Array.isArray(payload) ? payload : payload?.files || [];
      const files = rawFiles.map((file) => {
        const contentLoaded = file.content_loaded ?? file.content !== undefined;
        return {
          ...file,
          content: contentLoaded ? file.content ?? "" : undefined,
          content_loaded: contentLoaded,
        };
      });
      if (
        requestId !== coreListRequestRef.current ||
        generation !== topicGenerationRef.current ||
        selectedRef.current !== topic
      ) {
        return;
      }
      setCoreFiles(files);
      setExpandedFile(null);
      const buf: Record<string, string> = {};
      files.forEach((f) => {
        if (f.content !== undefined) buf[f.filename] = f.content;
      });
      const draft = readDraft<Record<string, string>>(`knowledge:core:${topic}`);
      if (draft) {
        Object.entries(draft).forEach(([name, content]) => {
          if (name in buf && content !== buf[name]) buf[name] = content;
        });
      }
      setEditContent(buf);
      setCoreLoadedTopic(topic);
      setCoreLoadError(null);
    } catch (error: unknown) {
      if (
        requestId === coreListRequestRef.current &&
        generation === topicGenerationRef.current &&
        selectedRef.current === topic
      ) {
        setCoreLoadError(error instanceof Error ? error.message : "无法加载知识文件");
      }
    } finally {
      if (requestId === coreListRequestRef.current) setCoreLoading(false);
    }
  }, []);

  const loadHighFreq = useCallback(async (topic: string, generation = topicGenerationRef.current) => {
    if (generation !== topicGenerationRef.current || selectedRef.current !== topic) return;
    const requestId = ++highFreqRequestRef.current;
    setHighFreqLoading(true);
    setHighFreqLoadError(null);
    try {
      const data = await getHighFreq(topic);
      if (
        requestId !== highFreqRequestRef.current ||
        generation !== topicGenerationRef.current ||
        selectedRef.current !== topic
      ) {
        return;
      }
      setHighFreq(data.content || "");
      const draft = readDraft<string>(`knowledge:hf:${topic}`);
      setHighFreqDraft(draft ?? (data.content || ""));
      setHighFreqMtime(data.mtime || 0);
      setHighFreqVersion(data.version);
      setHighFreqLoadedTopic(topic);
      setHighFreqLoadError(null);
    } catch (error: unknown) {
      if (
        requestId === highFreqRequestRef.current &&
        generation === topicGenerationRef.current &&
        selectedRef.current === topic
      ) {
        setHighFreqLoadError(error instanceof Error ? error.message : "无法加载高频题库");
      }
    } finally {
      if (requestId === highFreqRequestRef.current) setHighFreqLoading(false);
    }
  }, []);

  const loadStats = useCallback(async (topic: string, generation = topicGenerationRef.current) => {
    try {
      const s = await getKnowledgeStats(topic);
      if (generation !== topicGenerationRef.current || selectedRef.current !== topic) return;
      setStats(s);
    } catch {
      if (generation === topicGenerationRef.current && selectedRef.current === topic) setStats(null);
    }
  }, []);

  useEffect(() => {
    if (!selected) return;
    const generation = ++topicGenerationRef.current;
    coreFileRequestRef.current += 1;
    coreListRequestRef.current += 1;
    highFreqRequestRef.current += 1;
    selectedRef.current = selected;
    void loadCore(selected, generation);
    void loadHighFreq(selected, generation);
    void loadStats(selected, generation);
  }, [selected, loadCore, loadHighFreq, loadStats]);

  const loadCoreFile = useCallback(async (topic: string, filename: string, generation: number) => {
    if (generation !== topicGenerationRef.current || selectedRef.current !== topic) return false;
    const requestId = ++coreFileRequestRef.current;
    setCoreLoadingFile(filename);
    try {
      const data = await getCoreKnowledgeFile(topic, filename);
      if (
        requestId !== coreFileRequestRef.current ||
        generation !== topicGenerationRef.current ||
        selectedRef.current !== topic
      ) {
        return false;
      }

      const content = typeof data?.content === "string" ? data.content : "";
      const draft = readDraft<Record<string, string>>(`knowledge:core:${topic}`);
      setCoreFiles((prev) =>
        prev.map((file) =>
          file.filename === filename
            ? {
                ...file,
                content,
                content_loaded: true,
                mtime: data?.mtime ?? file.mtime,
                size: data?.size ?? file.size,
                version: data?.version ?? file.version,
              }
            : file
        )
      );
      setEditContent((prev) => {
        if (hasOwnContent(prev, filename)) return prev;
        const draftContent = draft?.[filename];
        return { ...prev, [filename]: typeof draftContent === "string" ? draftContent : content };
      });
      return true;
    } catch (error: unknown) {
      if (generation === topicGenerationRef.current && selectedRef.current === topic) {
        toast.error(`加载 ${filename} 失败: ${error instanceof Error ? error.message : String(error)}`);
      }
      return false;
    } finally {
      if (requestId === coreFileRequestRef.current) setCoreLoadingFile(null);
    }
  }, []);

  const handleToggleCoreFile = (file: CoreFile) => {
    if (expandedFile === file.filename) {
      setExpandedFile(null);
      return;
    }
    setExpandedFile(file.filename);
    if (file.content === undefined && selected) {
      void loadCoreFile(selected, file.filename, topicGenerationRef.current);
    }
  };

  const dirtyCoreDraft = useMemo(() => {
    if (coreLoadedTopic !== selected) return {};
    const dirty: Record<string, string> = {};
    coreFiles.forEach((f) => {
      if (f.content === undefined) return;
      const current = editContent[f.filename] ?? f.content;
      if (current !== f.content) dirty[f.filename] = current;
    });
    return dirty;
  }, [coreFiles, editContent, coreLoadedTopic, selected]);

  const hfDirty = highFreqLoadedTopic === selected && highFreqDraft !== highFreq;
  const anyDirty = Object.keys(dirtyCoreDraft).length > 0 || hfDirty;

  useDraftPersist({
    key: selected ? `knowledge:core:${selected}` : null,
    value: dirtyCoreDraft,
    isEmpty: (obj) => Object.keys(obj).length === 0,
  });

  const { clear: clearHfDraft } = useDraftPersist({
    key: selected ? `knowledge:hf:${selected}` : null,
    value: highFreqDraft,
    isEmpty: () => !hfDirty,
  });

  const handleSyncDraft = useCallback((filename: string, value: string) => {
    setEditContent((prev) => ({ ...prev, [filename]: value }));
  }, []);

  const handleSaveCore = async (filename: string, content: string) => {
    const topic = selected;
    const generation = topicGenerationRef.current;
    if (!topic) return;
    setCoreSaving(filename);
    try {
      const currentFile = coreFiles.find((file) => file.filename === filename);
      const result = await updateCoreKnowledge(topic, filename, content, currentFile?.version);
      if (selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setCoreFiles((prev) =>
        prev.map((f) =>
          f.filename === filename
            ? {
                ...f,
                content,
                content_loaded: true,
                version: result.version,
                mtime: result.mtime,
                size: result.size,
              }
            : f
        )
      );
      void loadStats(topic, generation);
      toast.success(`${filename} 已保存`);
    } catch (e: unknown) {
      toast.error("保存失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setCoreSaving(null);
    }
  };

  const handleSaveHighFreq = async () => {
    const topic = selected;
    const generation = topicGenerationRef.current;
    if (!topic || highFreqLoading || highFreqLoadError) return;
    setHfSaving(true);
    try {
      const content = highFreqDraft;
      const result = await updateHighFreq(topic, content, highFreqVersion);
      if (selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setHighFreq(content);
      setHighFreqMtime(result.mtime);
      setHighFreqVersion(result.version);
      void loadStats(topic, generation);
      clearHfDraft();
      toast.success("高频题库已保存");
    } catch (e: unknown) {
      toast.error("保存失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setHfSaving(false);
    }
  };

  const handleCreateFile = async () => {
    if (!selected) return;
    const topic = selected;
    const generation = topicGenerationRef.current;
    const name = newFileName.trim();
    if (!name) return;
    const ALLOWED_EXTS = [".md", ".txt", ".py"];
    const hasValidExt = ALLOWED_EXTS.some((ext) => name.toLowerCase().endsWith(ext));
    const fname = hasValidExt ? name : name + ".md";
    try {
      await createCoreKnowledge(topic, fname, "");
      setNewFileName("");
      setShowNewFile(false);
      void loadCore(topic, generation);
      toast.success(`已创建 ${fname}`);
    } catch (e: unknown) {
      toast.error("创建失败: " + (e instanceof Error ? e.message : String(e)));
    }
  };

  const handleUploadFiles = async (fileList: FileList | null) => {
    if (!selected || !fileList || fileList.length === 0) return;
    const topic = selected;
    const generation = topicGenerationRef.current;
    const all = Array.from(fileList);
    const validFiles = all
      .filter((f) => {
        const isMd = f.name.toLowerCase().endsWith(".md");
        if (!isMd) toast.error(`${f.name} 不是 .md 文件，已跳过`);
        return isMd;
      })
      .filter((f) => {
        const tooLarge = f.size > 200 * 1024 * 1024;
        if (tooLarge) toast.error(`${f.name} 超过 200MB，已跳过`);
        return !tooLarge;
      });
    if (validFiles.length === 0) {
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }
    setUploading(true);
    try {
      const result = await uploadCoreKnowledgeFiles(topic, validFiles);
      await loadCore(topic, generation);
      void loadStats(topic, generation);
      toast.success(`已上传 ${result.saved.length} 个文件`);
      const extras: string[] = [];
      if (result.skipped?.length) extras.push(`${result.skipped.length} 个已跳过`);
      if (result.rejected?.length) extras.push(`${result.rejected.length} 个被拒绝`);
      if (extras.length) toast.error(extras.join("，"));
    } catch (e: unknown) {
      toast.error("上传失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleDeleteFile = async (file: CoreFile) => {
    const topic = selected;
    if (!topic) return;
    if (!window.confirm(`确定删除「${file.filename}」？此操作不可撤销。`)) return;
    try {
      await deleteCoreKnowledge(topic, file.filename, file.version);
      if (selectedRef.current !== topic) return;
      setCoreFiles((prev) => prev.filter((f) => f.filename !== file.filename));
      setEditContent((prev) => {
        const next = { ...prev };
        delete next[file.filename];
        return next;
      });
      setExpandedFile((current) => (current === file.filename ? null : current));
      void loadStats(topic);
      toast.success("文件已删除");
    } catch (e: unknown) {
      toast.error("删除失败: " + (e instanceof Error ? e.message : String(e)));
    }
  };

  const handleGenerate = async () => {
    if (!selected) return;
    const topic = selected;
    setGenerating(true);
    setGenProgress("");
    const generation = topicGenerationRef.current;
    try {
      await generateKnowledge(topic, {
        onProgress: (msg) => {
          if (selectedRef.current === topic && generation === topicGenerationRef.current) setGenProgress(msg);
        },
      });
      await loadCore(topic, generation);
      if (selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setExpandedFile("README.md");
      await loadCoreFile(topic, "README.md", generation);
      toast.success("AI 已生成基础内容");
    } catch (e: unknown) {
      toast.error("生成失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setGenerating(false);
    }
  };

  const handleSelectTopic = (key: string) => {
    if (key === selected) return;
    if (anyDirty && !window.confirm("当前领域有未保存的修改，切换会丢失。是否继续？")) return;
    setCoreFiles([]);
    setEditContent({});
    setExpandedFile(null);
    setCoreLoadingFile(null);
    setCoreLoadError(null);
    setCoreLoadedTopic(null);
    setHighFreq("");
    setHighFreqDraft("");
    setHighFreqMtime(0);
    setHighFreqVersion(undefined);
    setHighFreqLoadError(null);
    setHighFreqLoadedTopic(null);
    setStats(null);
    setSelected(key);
    setSidebarOpen(false);
  };

  const handleCreateTopic = async (name: string, icon: string) => {
    try {
      const result = await createTopic(name, icon);
      await refreshTopics();
      handleSelectTopic(result.key);
      toast.success(`已添加领域：${name}`);
      return true;
    } catch (e: unknown) {
      toast.error("添加失败: " + (e instanceof Error ? e.message : String(e)));
      return false;
    }
  };

  const handleDeleteTopic = async (key: string) => {
    if (!window.confirm(`确定删除「${topics[key]?.name || key}」？`)) return;
    try {
      await deleteTopic(key);
      const t = await refreshTopics();
      const keys = Object.keys(t);
      if (selectedRef.current === key) setSelected(keys.length > 0 ? keys[0] : null);
      toast.success("领域已删除");
    } catch (e: unknown) {
      toast.error("删除失败: " + (e instanceof Error ? e.message : String(e)));
    }
  };

  const { rebuildTasks, submitting, hasActiveTask, nowSec, refreshStatus, rebuildCurrent, rebuildAll } =
    useIndexRebuildPolling({
      selected,
      onTopicCompleted: (t) => void loadStats(t),
      onAnyCompleted: () => void loadChunkCounts(),
    });

  const visibleCoreFiles = coreLoadedTopic === selected ? coreFiles : [];
  const coreIsEmpty =
    coreLoadedTopic === selected &&
    !coreLoading &&
    !coreLoadError &&
    (visibleCoreFiles.length === 0 ||
      (visibleCoreFiles.length === 1 &&
        visibleCoreFiles[0].filename === "README.md" &&
        visibleCoreFiles[0].content !== undefined &&
        visibleCoreFiles[0].content.length <= 20));

  return (
    <div className="sig-page sig-workspace flex flex-1 overflow-hidden h-full">
      <KnowledgeTopicRail
        topics={topics}
        selected={selected}
        anyDirty={anyDirty}
        sidebarOpen={sidebarOpen}
        onToggleSidebar={() => setSidebarOpen((v) => !v)}
        onCloseSidebar={() => setSidebarOpen(false)}
        onSelectTopic={handleSelectTopic}
        onCreateTopic={handleCreateTopic}
        onDeleteTopic={(k) => void handleDeleteTopic(k)}
      />

      <div className="sig-workspace-main flex-1 flex flex-col overflow-hidden">
        <div className="sig-workspace-header flex border-b border-border px-4 md:px-6 bg-card items-center">
          {(["core", "high_freq"] as const).map((t) => (
            <button
              key={t}
              data-active={tab === t}
              className={cn(
                "sig-workspace-tab px-4 py-3 md:px-5 text-sm border-b-2 transition-all cursor-pointer",
                tab === t ? "text-text border-b-primary font-medium" : "text-dim border-b-transparent hover:text-text"
              )}
              onClick={() => setTab(t)}
            >
              {t === "core" ? "核心知识库" : "高频题库"}
            </button>
          ))}
          <RebuildToolbarMenu
            topics={topics}
            selected={selected}
            rebuildTasks={rebuildTasks}
            submitting={submitting}
            hasActiveTask={hasActiveTask}
            onRebuildCurrent={() => selected && void rebuildCurrent(selected, topics[selected]?.name || selected)}
            onRebuildAll={() => void rebuildAll(Object.keys(topics).length)}
          />
        </div>

        <div className="sig-workspace-scroll flex-1 overflow-y-auto p-4 md:p-6">
          {topicsLoadError && (
            <div className="mb-4 flex items-center gap-2 border border-red/30 bg-red/10 px-3 py-2 text-sm text-red rounded-md">
              <AlertCircle size={15} className="shrink-0" />
              <span className="min-w-0 flex-1">知识领域加载失败：{topicsLoadError}</span>
              <Button variant="outline" size="sm" className="shrink-0" onClick={() => void loadTopics()}>
                <RefreshCw size={13} /> 重试
              </Button>
            </div>
          )}

          {!selected ? (
            <div className="text-center py-15 text-dim text-sm">选择一个领域</div>
          ) : (
            <>
              <RebuildTasksCard
                topics={topics}
                rebuildTasks={rebuildTasks}
                hasActiveTask={hasActiveTask}
                nowSec={nowSec}
                onRefresh={() => void refreshStatus()}
              />
              <KnowledgeEvolutionCard
                stats={stats}
                chunkCounts={chunkCounts}
                onRefresh={() => void loadStats(selected)}
              />

              {tab === "core" ? (
                <div>
                  <div className="text-[13px] text-dim mb-3">
                    AI 出题和评分的参考依据，编辑后影响该领域的题目质量。支持 .md / .txt / .py 格式。也可直接上传 .md 文件（单文件最大 200MB）。
                  </div>
                  <div className="flex gap-2 mb-4">
                    {showNewFile ? (
                      <div className="flex gap-2 flex-1">
                        <Input
                          className="flex-1"
                          placeholder="文件名 (例: 装饰器.md, notes.txt)"
                          value={newFileName}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setNewFileName(e.target.value)}
                          onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                            if (e.key === "Enter") void handleCreateFile();
                          }}
                        />
                        <Button variant="default" size="sm" onClick={() => void handleCreateFile()}>
                          创建
                        </Button>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => {
                            setShowNewFile(false);
                            setNewFileName("");
                          }}
                        >
                          取消
                        </Button>
                      </div>
                    ) : (
                      <div className="flex gap-2 flex-wrap">
                        <Button variant="outline" size="sm" onClick={() => setShowNewFile(true)}>
                          + 新增文件
                        </Button>
                        <input
                          ref={fileInputRef}
                          type="file"
                          accept=".md,text/markdown"
                          multiple
                          className="hidden"
                          onChange={(e) => void handleUploadFiles(e.target.files)}
                        />
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => fileInputRef.current?.click()}
                          disabled={uploading}
                        >
                          {uploading ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />} 上传 .md
                        </Button>
                        {coreIsEmpty && (
                          <Button
                            variant="outline"
                            size="sm"
                            className="border-primary/40 text-primary"
                            onClick={() => void handleGenerate()}
                            disabled={generating}
                          >
                            {generating ? (
                              genProgress || "正在生成..."
                            ) : (
                              <>
                                <Sparkles size={14} /> AI 生成基础内容
                              </>
                            )}
                          </Button>
                        )}
                      </div>
                    )}
                  </div>

                  {(coreLoading || coreLoadedTopic !== selected) && !coreLoadError && visibleCoreFiles.length === 0 ? (
                    <div className="text-center py-15 text-dim text-sm flex items-center justify-center gap-2">
                      <Loader2 size={16} className="animate-spin text-primary" /> 正在加载知识文件...
                    </div>
                  ) : coreLoadError && visibleCoreFiles.length === 0 ? (
                    <div className="text-center py-15 text-dim text-sm flex flex-col items-center justify-center gap-3">
                      <span>知识文件加载失败：{coreLoadError}</span>
                      <Button variant="outline" size="sm" onClick={() => void loadCore(selected)}>
                        <RefreshCw size={14} /> 重试
                      </Button>
                    </div>
                  ) : visibleCoreFiles.length === 0 ? (
                    <div className="text-center py-15 text-dim text-sm">该领域暂无知识文件</div>
                  ) : (
                    <div className="flex flex-col gap-3 stagger-children">
                      {visibleCoreFiles.map((f) => {
                        const fileDirty =
                          f.content !== undefined &&
                          hasOwnContent(editContent, f.filename) &&
                          editContent[f.filename] !== f.content;
                        const isAutoDeposit = f.filename === "自动沉淀.md";
                        const isLoading = coreLoadingFile === f.filename;
                        return (
                          <Card
                            key={f.filename}
                            className={cn(
                              "overflow-hidden transition-all duration-200",
                              fileDirty && "ring-1 ring-orange/40",
                              isAutoDeposit && "border-primary/30"
                            )}
                          >
                            <div
                              className="flex justify-between items-center px-4 py-3 cursor-pointer text-sm font-medium hover:bg-secondary/50 transition-colors"
                              onClick={() => handleToggleCoreFile(f)}
                            >
                              <div className="flex items-center gap-2 min-w-0 flex-1">
                                <span className="truncate">{f.filename}</span>
                                {isAutoDeposit && (
                                  <Badge
                                    variant="outline"
                                    className="text-[10px] bg-primary/10 border-primary/30 text-primary shrink-0"
                                  >
                                    <Sparkles size={10} className="mr-0.5" /> 自动沉淀
                                  </Badge>
                                )}
                                {fileDirty && (
                                  <Badge
                                    variant="outline"
                                    className="text-[10px] bg-orange/10 border-orange/30 text-orange shrink-0"
                                  >
                                    未保存
                                  </Badge>
                                )}
                              </div>
                              <div className="flex items-center gap-2 shrink-0">
                                {f.mtime ? (
                                  <span
                                    className="text-[11px] text-dim/70 hidden sm:inline"
                                    title={formatAbsoluteTime(f.mtime)}
                                  >
                                    {formatRelativeTime(f.mtime)}
                                  </span>
                                ) : null}
                                <span className="text-xs text-dim flex items-center gap-1">
                                  {isLoading ? (
                                    <Loader2 size={14} className="animate-spin" />
                                  ) : expandedFile === f.filename ? (
                                    <ChevronDown size={14} />
                                  ) : (
                                    <ChevronRight size={14} />
                                  )}
                                  {f.content === undefined ? formatFileSize(f.size) : `${f.content.length} 字`}
                                </span>
                                <button
                                  className="text-dim cursor-pointer p-1 rounded opacity-50 hover:text-red hover:opacity-100 transition-all"
                                  title="删除文件"
                                  onClick={(e: React.MouseEvent) => {
                                    e.stopPropagation();
                                    void handleDeleteFile(f);
                                  }}
                                >
                                  <X size={14} />
                                </button>
                              </div>
                            </div>
                            {expandedFile === f.filename && (
                              <div className="border-t border-border p-4 animate-fade-in">
                                {f.content === undefined ? (
                                  <div className="min-h-[180px] flex flex-col items-center justify-center gap-3 text-sm text-dim">
                                    {isLoading ? (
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
                                          onClick={() =>
                                            void loadCoreFile(selected, f.filename, topicGenerationRef.current)
                                          }
                                        >
                                          <RefreshCw size={14} /> 重试
                                        </Button>
                                      </>
                                    )}
                                  </div>
                                ) : (
                                  <CoreFileEditor
                                    filename={f.filename}
                                    savedContent={f.content}
                                    initialDraft={
                                      hasOwnContent(editContent, f.filename) ? editContent[f.filename] : undefined
                                    }
                                    saving={coreSaving}
                                    onSync={handleSyncDraft}
                                    onSave={(fn, c) => void handleSaveCore(fn, c)}
                                  />
                                )}
                              </div>
                            )}
                          </Card>
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : (
                <div>
                  <div className="text-[13px] text-dim mb-3 flex items-center gap-2 flex-wrap">
                    <span>标记的高频面试考点，出题时会优先覆盖。支持 Markdown 格式。</span>
                    {highFreqMtime > 0 && (
                      <span className="text-[11px] text-dim/70" title={formatAbsoluteTime(highFreqMtime)}>
                        · 最后更新 {formatRelativeTime(highFreqMtime)}
                      </span>
                    )}
                  </div>
                  {(highFreqLoading || highFreqLoadedTopic !== selected) && !highFreqLoadError ? (
                    <div className="min-h-[300px] flex items-center justify-center gap-2 text-sm text-dim">
                      <Loader2 size={16} className="animate-spin text-primary" /> 正在加载高频题库...
                    </div>
                  ) : highFreqLoadError ? (
                    <div className="min-h-[300px] flex flex-col items-center justify-center gap-3 text-sm text-dim">
                      <span>高频题库加载失败：{highFreqLoadError}</span>
                      <Button variant="outline" size="sm" onClick={() => void loadHighFreq(selected)}>
                        <RefreshCw size={14} /> 重试
                      </Button>
                    </div>
                  ) : (
                    <>
                      <textarea
                        className="w-full min-h-[300px] md:min-h-[500px] p-3 rounded-md border border-border bg-bg text-text text-[13px] font-mono leading-relaxed resize-y focus:outline-none focus:border-primary"
                        value={highFreqDraft}
                        onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setHighFreqDraft(e.target.value)}
                        placeholder={
                          "# 高频题\n\n## 1. xxx原理是什么？为什么这样设计？\n\n## 2. 实际项目中遇到xxx问题怎么解决？"
                        }
                      />
                      <div className="flex gap-2 mt-3 justify-end">
                        {hfSaving && <span className="text-xs text-dim self-center mr-3">保存中...</span>}
                        {highFreqDraft !== highFreq && (
                          <Button variant="outline" size="sm" onClick={() => setHighFreqDraft(highFreq)}>
                            撤销修改
                          </Button>
                        )}
                        <Button
                          variant="default"
                          size="sm"
                          onClick={() => void handleSaveHighFreq()}
                          disabled={highFreqDraft === highFreq || hfSaving}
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
                    </>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
