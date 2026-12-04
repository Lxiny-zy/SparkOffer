import React, { useState, useEffect, useCallback, useRef } from "react";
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
import { userDraftKey } from "../lib/userDrafts";
import { useAuth } from "../contexts/AuthContext";
import type { TopicInfo } from "../types/api";
import {
  formatAbsoluteTime,
  formatFileSize,
  formatRelativeTime,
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

type KnowledgeDraft = { content: string; baseVersion: string | null };
const conflictNotice = "服务器内容已更新，不能用旧草稿覆盖。请先复制需要保留的修改，再撤销草稿、以最新内容为基础合并。";

export default function Knowledge() {
  const { user } = useAuth();
  const userId = user?.id;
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
  const [coreDrafts, setCoreDrafts] = useState<Record<string, KnowledgeDraft>>({});
  const [coreSaving, setCoreSaving] = useState<string | null>(null);
  const [coreLoadingFile, setCoreLoadingFile] = useState<string | null>(null);

  const [highFreq, setHighFreq] = useState("");
  const [hfEdit, setHfEdit] = useState<KnowledgeDraft | null>(null);
  const highFreqDraft = hfEdit?.content ?? highFreq;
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
  const [creatingFile, setCreatingFile] = useState(false);
  const [deletingFile, setDeletingFile] = useState<string | null>(null);
  const [deletingTopic, setDeletingTopic] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [genProgress, setGenProgress] = useState("");
  const [uploading, setUploading] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const creatingFileRef = useRef(false);
  const deletingFileRef = useRef<Set<string>>(new Set());
  const deletingTopicRef = useRef<Set<string>>(new Set());
  const generateAbortRef = useRef<AbortController | null>(null);
  const topicGenerationRef = useRef(0);
  const coreFileRequestRef = useRef(0);
  const coreListRequestRef = useRef(0);
  const highFreqRequestRef = useRef(0);
  const selectedRef = useRef<string | null>(null);
  const hydratedCoreTopic = useRef<string | null>(null);

  useEffect(() => () => {
    generateAbortRef.current?.abort();
  }, []);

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
      // Keep entries for lazily opened files as well. Listing their metadata
      // is not an acknowledgement of a local editor's version or contents.
      if (hydratedCoreTopic.current !== topic) {
        const stored = readDraft<Record<string, KnowledgeDraft>>(userDraftKey(userId, `knowledge:core:${topic}`));
        setCoreDrafts(stored || {});
        hydratedCoreTopic.current = topic;
      }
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
  }, [userId]);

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
      const draft = readDraft<KnowledgeDraft>(userDraftKey(userId, `knowledge:hf:${topic}`));
      setHfEdit(draft && typeof draft.content === "string" ? draft : null);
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
  }, [userId]);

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

  const hfDirty = highFreqLoadedTopic === selected && highFreqDraft !== highFreq;
  const hfConflict = hfDirty && (!hfEdit?.baseVersion || hfEdit.baseVersion !== highFreqVersion);
  const anyDirty = Object.keys(coreDrafts).length > 0 || hfDirty;

  useDraftPersist({
    key: selected && selected === coreLoadedTopic ? userDraftKey(userId, `knowledge:core:${selected}`) : null,
    value: coreDrafts,
    isEmpty: (obj) => Object.keys(obj).length === 0,
  });

  useDraftPersist({
    key: selected && selected === highFreqLoadedTopic ? userDraftKey(userId, `knowledge:hf:${selected}`) : null,
    value: hfEdit,
    isEmpty: (draft) => !draft,
  });

  const handleSyncDraft = useCallback((filename: string, value: string) => {
    if (selected !== selectedRef.current) return;
    const file = coreFiles.find(f => f.filename === filename);
    if (!file || file.content === undefined) return;
    setCoreDrafts(prev => {
      const next = { ...prev };
      if (value === file.content) delete next[filename];
      else next[filename] = { content: value, baseVersion: prev[filename] ? prev[filename].baseVersion : file.version ?? null };
      return next;
    });
  }, [coreFiles, selected]);

  const handleSaveCore = async (filename: string, content: string) => {
    const topic = selected;
    const generation = topicGenerationRef.current;
    if (!topic) return;
    setCoreSaving(filename);
    try {
      const currentFile = coreFiles.find((file) => file.filename === filename);
      const baseVersion = coreDrafts[filename] ? coreDrafts[filename].baseVersion : currentFile?.version;
      if (!baseVersion || baseVersion !== currentFile?.version) { toast.error(conflictNotice); return; }
      const result = await updateCoreKnowledge(topic, filename, content, baseVersion);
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
      setCoreDrafts(prev => {
        const next = { ...prev };
        if (next[filename]?.content === content) delete next[filename];
        else if (next[filename]) next[filename] = { ...next[filename], baseVersion: result.version };
        return next;
      });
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
    if (!topic || highFreqLoading || highFreqLoadError || !hfEdit) return;
    if (hfConflict || !hfEdit.baseVersion) { toast.error(conflictNotice); return; }
    setHfSaving(true);
    try {
      const content = highFreqDraft;
      const result = await updateHighFreq(topic, content, hfEdit.baseVersion);
      if (selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setHighFreq(content);
      setHighFreqMtime(result.mtime);
      setHighFreqVersion(result.version);
      setHfEdit(prev => prev && prev.content !== content ? { ...prev, baseVersion: result.version } : null);
      void loadStats(topic, generation);
      toast.success("高频题库已保存");
    } catch (e: unknown) {
      toast.error("保存失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setHfSaving(false);
    }
  };

  const handleCreateFile = async () => {
    if (!selected || creatingFile || creatingFileRef.current) return;
    const topic = selected;
    const generation = topicGenerationRef.current;
    const name = newFileName.trim();
    if (!name) return;
    const ALLOWED_EXTS = [".md", ".txt", ".py"];
    const hasValidExt = ALLOWED_EXTS.some((ext) => name.toLowerCase().endsWith(ext));
    const fname = hasValidExt ? name : name + ".md";
    creatingFileRef.current = true;
    setCreatingFile(true);
    try {
      await createCoreKnowledge(topic, fname, "");
      setNewFileName("");
      setShowNewFile(false);
      void loadCore(topic, generation);
      toast.success(`已创建 ${fname}`);
    } catch (e: unknown) {
      toast.error("创建失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      creatingFileRef.current = false;
      setCreatingFile(false);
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
        const tooLarge = f.size > 32 * 1024 * 1024;
        if (tooLarge) toast.error(`${f.name} 超过 32MB，已跳过`);
        return !tooLarge;
      });
    if (validFiles.length === 0) {
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }
    if (validFiles.length > 20) {
      toast.error("单次最多上传 20 个文件");
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }
    if (validFiles.reduce((total, file) => total + file.size, 0) > 45 * 1024 * 1024) {
      toast.error("单次上传总大小不能超过 45 MiB（公网入口限制）");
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
    const lockKey = `${topic}:${file.filename}`;
    if (deletingFileRef.current.has(lockKey)) return;
    if (!window.confirm(`确定删除「${file.filename}」？此操作不可撤销。`)) return;
    deletingFileRef.current.add(lockKey);
    setDeletingFile(file.filename);
    try {
      await deleteCoreKnowledge(topic, file.filename, file.version);
      if (selectedRef.current !== topic) return;
      setCoreFiles((prev) => prev.filter((f) => f.filename !== file.filename));
      setCoreDrafts((prev) => {
        const next = { ...prev };
        delete next[file.filename];
        return next;
      });
      setExpandedFile((current) => (current === file.filename ? null : current));
      void loadStats(topic);
      toast.success("文件已删除");
    } catch (e: unknown) {
      toast.error("删除失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      deletingFileRef.current.delete(lockKey);
      setDeletingFile((cur) => (cur === file.filename ? null : cur));
    }
  };

  const handleGenerate = async () => {
    if (!selected || generating || generateAbortRef.current) return;
    const topic = selected;
    const generation = topicGenerationRef.current;
    const controller = new AbortController();
    generateAbortRef.current = controller;
    setGenerating(true);
    setGenProgress("");
    try {
      await generateKnowledge(topic, {
        onProgress: (msg) => {
          if (!controller.signal.aborted && selectedRef.current === topic && generation === topicGenerationRef.current) {
            setGenProgress(msg);
          }
        },
      }, controller.signal);
      if (controller.signal.aborted || selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      await loadCore(topic, generation);
      if (controller.signal.aborted || selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setExpandedFile("README.md");
      await loadCoreFile(topic, "README.md", generation);
      toast.success("AI 已生成基础内容");
    } catch (e: unknown) {
      if (controller.signal.aborted || (e as { name?: string })?.name === "AbortError") return;
      if (selectedRef.current === topic && generation === topicGenerationRef.current) {
        toast.error("生成失败: " + (e instanceof Error ? e.message : String(e)));
      }
    } finally {
      if (generateAbortRef.current === controller) {
        generateAbortRef.current = null;
        setGenerating(false);
        setGenProgress("");
      }
    }
  };

  const handleSelectTopic = (key: string) => {
    if (key === selected) return;
    if (anyDirty && !window.confirm("当前领域有未保存的修改，切换会丢失。是否继续？")) return;
    generateAbortRef.current?.abort();
    generateAbortRef.current = null;
    setGenerating(false);
    setGenProgress("");
    setCoreFiles([]);
    selectedRef.current = key;
    hydratedCoreTopic.current = null;
    setCoreDrafts({});
    setExpandedFile(null);
    setCoreLoadingFile(null);
    setCoreLoadError(null);
    setCoreLoadedTopic(null);
    setHighFreq("");
    setHfEdit(null);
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
    if (deletingTopicRef.current.has(key)) return;
    if (!window.confirm(`确定删除「${topics[key]?.name || key}」？`)) return;
    deletingTopicRef.current.add(key);
    setDeletingTopic(key);
    try {
      await deleteTopic(key);
      const t = await refreshTopics();
      const keys = Object.keys(t);
      if (selectedRef.current === key) {
        generateAbortRef.current?.abort();
        generateAbortRef.current = null;
        setGenerating(false);
        setGenProgress("");
        setSelected(keys.length > 0 ? keys[0] : null);
      }
      toast.success("领域已删除");
    } catch (e: unknown) {
      toast.error("删除失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      deletingTopicRef.current.delete(key);
      setDeletingTopic((cur) => (cur === key ? null : cur));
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
        deletingTopic={deletingTopic}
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
                    AI 出题和评分的参考依据，编辑后影响该领域的题目质量。支持 .md / .txt / .py 格式。也可直接上传 .md 文件（单文件最大 32MB，单次总计最大 45MB，最多 20 个文件）。
                  </div>
                  <div className="flex gap-2 mb-4">
                    {showNewFile ? (
                      <div className="flex gap-2 flex-1">
                        <Input
                          className="flex-1"
                          placeholder="文件名 (例: 装饰器.md, notes.txt)"
                          value={newFileName}
                          disabled={creatingFile}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setNewFileName(e.target.value)}
                          onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                            if (e.key === "Enter" && !e.nativeEvent.isComposing) void handleCreateFile();
                          }}
                        />
                        <Button
                          variant="default"
                          size="sm"
                          disabled={creatingFile || !newFileName.trim()}
                          onClick={() => void handleCreateFile()}
                        >
                          {creatingFile ? "创建中..." : "创建"}
                        </Button>
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={creatingFile}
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
                        const draft = coreDrafts[f.filename];
                        const fileDirty = Boolean(draft && draft.content !== f.content);
                        const conflict = fileDirty && (!draft.baseVersion || draft.baseVersion !== f.version);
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
                                  type="button"
                                  disabled={deletingFile === f.filename || coreSaving === f.filename}
                                  className="text-dim cursor-pointer p-1 rounded opacity-50 hover:text-red hover:opacity-100 transition-all disabled:opacity-30 disabled:pointer-events-none"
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
                                  <>
                                    {conflict && <p role="alert" className="text-sm text-dim mb-2">{conflictNotice}</p>}
                                    <CoreFileEditor
                                      filename={f.filename}
                                      savedContent={f.content}
                                      initialDraft={draft?.content}
                                      conflict={conflict}
                                      saving={coreSaving}
                                      onSync={handleSyncDraft}
                                      onSave={(fn, c) => void handleSaveCore(fn, c)}
                                    />
                                  </>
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
                      {hfConflict && <p role="alert" className="text-sm text-dim mb-2">{conflictNotice}</p>}
                      <textarea
                        className="w-full min-h-[300px] md:min-h-[500px] p-3 rounded-md border border-border bg-bg text-text text-[13px] font-mono leading-relaxed resize-y focus:outline-none focus:border-primary"
                        value={highFreqDraft}
                        onChange={e => {
                          const content = e.target.value;
                          setHfEdit(prev => content === highFreq ? null : { content, baseVersion: prev ? prev.baseVersion : highFreqVersion ?? null });
                        }}
                        placeholder={
                          "# 高频题\n\n## 1. xxx原理是什么？为什么这样设计？\n\n## 2. 实际项目中遇到xxx问题怎么解决？"
                        }
                      />
                      <div className="flex gap-2 mt-3 justify-end">
                        {hfSaving && <span className="text-xs text-dim self-center mr-3">保存中...</span>}
                        {highFreqDraft !== highFreq && (
                          <Button variant="outline" size="sm" onClick={() => setHfEdit(null)}>
                            撤销修改
                          </Button>
                        )}
                        <Button
                          variant="default"
                          size="sm"
                          onClick={() => void handleSaveHighFreq()}
                          disabled={highFreqDraft === highFreq || hfSaving || hfConflict}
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
