import { useState, useEffect, useCallback, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import {
  getTopics,
  getCoreKnowledge,
  getHiddenBuiltins,
  restoreCoreKnowledge,
  updateCoreKnowledge,
  createCoreKnowledge,
  getCoreKnowledgeFile,
  deleteCoreKnowledge,
  getHighFreq,
  updateHighFreq,
  createTopic,
  deleteTopic,
  updateTopic,
  batchUpdateTopicsEnabled,
  generateKnowledge,
  getKnowledgeStats,
  getKnowledgeOverview,
  uploadCoreKnowledgeFiles,
  getChunkCounts,
  type HiddenBuiltinFile,
  type KnowledgeStats,
  type KnowledgeOverviewResponse,
  type ChunkCounts,
} from "../api/interview";
import useDraftPersist, { readDraft } from "../hooks/useDraftPersist";
import { userDraftKey } from "../lib/userDrafts";
import { safeStorageRemove } from "../lib/utils";
import { useAuth } from "../contexts/AuthContext";
import type { TopicInfo } from "../types/api";
import {
  ALLOWED_KNOWLEDGE_UPLOAD_EXTS,
  normalizeUploadSavedItems,
  type CoreFile,
} from "../features/knowledge/knowledgeUtils";
import { CreateTopicModal, type EditingTopicInfo } from "../features/knowledge/CreateTopicModal";
import { KnowledgeOverviewGrid } from "../features/knowledge/KnowledgeOverviewGrid";
import {
  KnowledgeTopicWorkspace,
  type KnowledgeDraft,
} from "../features/knowledge/KnowledgeTopicWorkspace";
import { useIndexRebuildPolling } from "../features/knowledge/useIndexRebuildPolling";

const conflictNotice =
  "服务器内容已更新，不能用旧草稿覆盖。请先复制需要保留的修改，再撤销草稿、以最新内容为基础合并。";

export default function Knowledge() {
  const { user } = useAuth();
  const userId = user?.id;
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedParam = searchParams.get("topic");

  const [topics, setTopics] = useState<Record<string, TopicInfo>>({});
  const [topicsLoaded, setTopicsLoaded] = useState(false);
  const [topicsLoadError, setTopicsLoadError] = useState<string | null>(null);
  const [overview, setOverview] = useState<KnowledgeOverviewResponse | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [chunkCounts, setChunkCounts] = useState<ChunkCounts | null>(null);

  const [showCreateModal, setShowCreateModal] = useState(false);
  const [editingTopic, setEditingTopic] = useState<EditingTopicInfo | null>(null);
  const [togglingTopics, setTogglingTopics] = useState<Record<string, boolean>>({});
  const [batchToggling, setBatchToggling] = useState(false);
  const [deletingTopic, setDeletingTopic] = useState<string | null>(null);

  const selected =
    selectedParam && topicsLoaded && selectedParam in topics ? selectedParam : null;

  const [tab, setTab] = useState<"core" | "high_freq">("core");

  const [coreFiles, setCoreFiles] = useState<CoreFile[]>([]);
  const [coreLoading, setCoreLoading] = useState(false);
  const [coreLoadError, setCoreLoadError] = useState<string | null>(null);
  const [coreLoadedTopic, setCoreLoadedTopic] = useState<string | null>(null);
  const [activeFilename, setActiveFilename] = useState<string | null>(null);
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

  const [newFileName, setNewFileName] = useState("");
  const [showNewFile, setShowNewFile] = useState(false);
  const [creatingFile, setCreatingFile] = useState(false);
  const [deletingFile, setDeletingFile] = useState<string | null>(null);
  const [hiddenBuiltins, setHiddenBuiltins] = useState<HiddenBuiltinFile[]>([]);
  const [restoringFile, setRestoringFile] = useState<string | null>(null);
  const [restoreNonce, setRestoreNonce] = useState(0);
  const [generating, setGenerating] = useState(false);
  const [genProgress, setGenProgress] = useState("");
  const [uploading, setUploading] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const creatingFileRef = useRef(false);
  const deletingFileRef = useRef<Set<string>>(new Set());
  const restoringFileRef = useRef<Set<string>>(new Set());
  const deletingTopicRef = useRef<Set<string>>(new Set());
  const generateAbortRef = useRef<AbortController | null>(null);
  const topicGenerationRef = useRef(0);
  const coreFileRequestRef = useRef(0);
  const coreListRequestRef = useRef(0);
  const hiddenBuiltinsRequestRef = useRef(0);
  const highFreqRequestRef = useRef(0);
  const selectedRef = useRef<string | null>(null);
  const prevSelectedRef = useRef<string | null>(selected);
  const activeFilenameRef = useRef<string | null>(null);
  const coreDraftsRef = useRef(coreDrafts);
  coreDraftsRef.current = coreDrafts;
  const hfEditRef = useRef(hfEdit);
  hfEditRef.current = hfEdit;
  const hydratedCoreTopic = useRef<string | null>(null);

  const clearWorkspaceState = useCallback((nextSelected: string | null) => {
    generateAbortRef.current?.abort();
    generateAbortRef.current = null;
    setGenerating(false);
    setGenProgress("");
    selectedRef.current = nextSelected;
    hydratedCoreTopic.current = null;
    activeFilenameRef.current = null;
    setCoreFiles([]);
    setCoreDrafts({});
    setActiveFilename(null);
    setCoreLoadingFile(null);
    setCoreLoadError(null);
    setCoreLoadedTopic(null);
    setHighFreq("");
    setHfEdit(null);
    setHighFreqMtime(0);
    setHighFreqVersion(undefined);
    setHighFreqLoadError(null);
    setHighFreqLoadedTopic(null);
    setHiddenBuiltins([]);
    setRestoringFile(null);
    setStats(null);
    setShowNewFile(false);
    setNewFileName("");
  }, []);

  useEffect(() => () => {
    generateAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    selectedRef.current = selected;
  }, [selected]);

  useEffect(() => {
    activeFilenameRef.current = activeFilename;
  }, [activeFilename]);

  const refreshTopics = useCallback(async () => {
    const t = await getTopics();
    setTopics(t);
    setTopicsLoaded(true);
    return t;
  }, []);

  const loadOverview = useCallback(async () => {
    setOverviewLoading(true);
    try {
      const data = await getKnowledgeOverview();
      setOverview(data);
    } catch {
      /* best-effort fallback when overview endpoint is absent in mocked tests */
    } finally {
      setOverviewLoading(false);
    }
  }, []);

  const loadChunkCounts = useCallback(async () => {
    try {
      setChunkCounts(await getChunkCounts());
    } catch {
      /* best-effort */
    }
  }, []);

  const loadTopicsAndOverview = useCallback(async () => {
    try {
      await refreshTopics();
      setTopicsLoadError(null);
    } catch (error: unknown) {
      setTopicsLoaded(true);
      setTopicsLoadError(error instanceof Error ? error.message : "无法加载训练领域");
    }
  }, [refreshTopics]);

  useEffect(() => {
    void loadTopicsAndOverview();
    void loadOverview();
    void loadChunkCounts();
  }, [loadTopicsAndOverview, loadOverview, loadChunkCounts]);

  // If URL points to an unknown topic after topics finish loading, return to overview.
  useEffect(() => {
    if (!topicsLoaded || !selectedParam || topicsLoadError) return;
    if (!(selectedParam in topics)) {
      setSearchParams({}, { replace: true });
    }
  }, [topicsLoaded, selectedParam, topics, topicsLoadError, setSearchParams]);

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
                origin: data?.origin ?? file.origin,
                restorable: data?.restorable ?? file.restorable,
              }
            : file,
        ),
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

  const loadCore = useCallback(
    async (topic: string, generation = topicGenerationRef.current, preferredFile?: string | null) => {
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
        if (hydratedCoreTopic.current !== topic) {
          const stored = readDraft<Record<string, KnowledgeDraft>>(
            userDraftKey(userId, `knowledge:core:${topic}`),
          );
          setCoreDrafts(stored || {});
          hydratedCoreTopic.current = topic;
        }
        setCoreLoadedTopic(topic);
        setCoreLoadError(null);

        const prevActive = activeFilenameRef.current;
        const targetFile =
          (preferredFile && files.find((f) => f.filename === preferredFile)) ||
          (prevActive && files.find((f) => f.filename === prevActive)) ||
          files[0] ||
          null;
        const targetFilename = targetFile?.filename ?? null;
        activeFilenameRef.current = targetFilename;
        setActiveFilename(targetFilename);

        if (targetFile && targetFile.content === undefined) {
          void loadCoreFile(topic, targetFile.filename, generation);
        }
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
    },
    [userId, loadCoreFile],
  );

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

  const loadHiddenBuiltins = useCallback(async (topic: string, generation = topicGenerationRef.current) => {
    if (generation !== topicGenerationRef.current || selectedRef.current !== topic) return;
    const requestId = ++hiddenBuiltinsRequestRef.current;
    try {
      const res = await getHiddenBuiltins(topic);
      if (
        requestId !== hiddenBuiltinsRequestRef.current ||
        generation !== topicGenerationRef.current ||
        selectedRef.current !== topic
      ) {
        return;
      }
      setHiddenBuiltins(Array.isArray(res?.items) ? res.items : []);
    } catch {
      if (
        requestId === hiddenBuiltinsRequestRef.current &&
        generation === topicGenerationRef.current &&
        selectedRef.current === topic
      ) {
        setHiddenBuiltins([]);
      }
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
    const prev = prevSelectedRef.current;
    prevSelectedRef.current = selected;
    if (prev !== null && prev !== selected) {
      topicGenerationRef.current += 1;
      coreFileRequestRef.current += 1;
      coreListRequestRef.current += 1;
      hiddenBuiltinsRequestRef.current += 1;
      highFreqRequestRef.current += 1;
      clearWorkspaceState(selected);
    }
  }, [selected, clearWorkspaceState]);

  useEffect(() => {
    if (!selected) return;
    const generation = ++topicGenerationRef.current;
    coreFileRequestRef.current += 1;
    coreListRequestRef.current += 1;
    hiddenBuiltinsRequestRef.current += 1;
    highFreqRequestRef.current += 1;
    selectedRef.current = selected;
    void loadCore(selected, generation);
    void loadHiddenBuiltins(selected, generation);
    void loadHighFreq(selected, generation);
    void loadStats(selected, generation);
  }, [selected, loadCore, loadHiddenBuiltins, loadHighFreq, loadStats]);

  const handleSelectCoreFile = (file: CoreFile) => {
    activeFilenameRef.current = file.filename;
    setActiveFilename(file.filename);
    if (file.content === undefined && selected) {
      void loadCoreFile(selected, file.filename, topicGenerationRef.current);
    }
  };

  const hfDirty = highFreqLoadedTopic === selected && highFreqDraft !== highFreq;
  const hfConflict = hfDirty && (!hfEdit?.baseVersion || hfEdit.baseVersion !== highFreqVersion);
  const anyDirty = Object.keys(coreDrafts).length > 0 || hfDirty;

  const { clear: clearCoreDraft } = useDraftPersist({
    key: selected && selected === coreLoadedTopic ? userDraftKey(userId, `knowledge:core:${selected}`) : null,
    value: coreDrafts,
    isEmpty: (obj) => Object.keys(obj).length === 0,
  });

  const { clear: clearHfDraft } = useDraftPersist({
    key: selected && selected === highFreqLoadedTopic ? userDraftKey(userId, `knowledge:hf:${selected}`) : null,
    value: hfEdit,
    isEmpty: (draft) => !draft,
  });

  const handleSyncDraft = useCallback(
    (filename: string, value: string) => {
      if (selected !== selectedRef.current) return;
      const file = coreFiles.find((f) => f.filename === filename);
      if (!file || file.content === undefined) return;
      setCoreDrafts((prev) => {
        const next = { ...prev };
        if (value === file.content) delete next[filename];
        else {
          next[filename] = {
            content: value,
            baseVersion: prev[filename] ? prev[filename].baseVersion : file.version ?? null,
          };
        }
        return next;
      });
    },
    [coreFiles, selected],
  );

  const handleSaveCore = async (filename: string, content: string) => {
    const topic = selected;
    const generation = topicGenerationRef.current;
    if (!topic) return;
    setCoreSaving(filename);
    try {
      const currentFile = coreFiles.find((file) => file.filename === filename);
      const baseVersion = coreDrafts[filename] ? coreDrafts[filename].baseVersion : currentFile?.version;
      if (!baseVersion || baseVersion !== currentFile?.version) {
        toast.error(conflictNotice);
        return;
      }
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
                origin: result.origin ?? (f.origin === "builtin" ? "modified" : f.origin),
                restorable: result.restorable ?? (f.origin === "builtin" ? true : f.restorable),
              }
            : f,
        ),
      );
      const nextDraftsSnapshot = { ...coreDraftsRef.current };
      if (nextDraftsSnapshot[filename]?.content === content) delete nextDraftsSnapshot[filename];
      else if (nextDraftsSnapshot[filename]) nextDraftsSnapshot[filename] = { ...nextDraftsSnapshot[filename], baseVersion: result.version };
      if (Object.keys(nextDraftsSnapshot).length === 0) {
        clearCoreDraft();
      }
      setCoreDrafts((prev) => {
        const next = { ...prev };
        if (next[filename]?.content === content) delete next[filename];
        else if (next[filename]) next[filename] = { ...next[filename], baseVersion: result.version };
        if (Object.keys(next).length === 0) {
          const coreDraftKey = userDraftKey(userId, `knowledge:core:${topic}`);
          if (coreDraftKey) safeStorageRemove(coreDraftKey);
        }
        return next;
      });
      void loadStats(topic, generation);
      void loadOverview();
      notifyTopicMutation(topic);
      toast.success(`${filename} 已保存，正在更新索引…`);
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
    if (hfConflict || !hfEdit.baseVersion) {
      toast.error(conflictNotice);
      return;
    }
    setHfSaving(true);
    try {
      const content = highFreqDraft;
      const result = await updateHighFreq(topic, content, hfEdit.baseVersion);
      if (selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setHighFreq(content);
      setHighFreqMtime(result.mtime);
      setHighFreqVersion(result.version);
      const hasNewerEdits = hfEditRef.current && hfEditRef.current.content !== content;
      setHfEdit((prev) => (prev && prev.content !== content ? { ...prev, baseVersion: result.version } : null));
      if (!hasNewerEdits) {
        clearHfDraft();
      }
      void loadStats(topic, generation);
      void loadOverview();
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
      await loadCore(topic, generation, fname);
      void loadStats(topic, generation);
      void loadOverview();
      notifyTopicMutation(topic);
      toast.success(`已创建 ${fname}，正在更新索引…`);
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
    const unsupportedNames: string[] = [];
    const oversizedNames: string[] = [];
    const validFiles: File[] = [];
    for (const f of all) {
      const lower = f.name.toLowerCase();
      if (!ALLOWED_KNOWLEDGE_UPLOAD_EXTS.some((ext) => lower.endsWith(ext))) {
        unsupportedNames.push(f.name);
        continue;
      }
      if (f.size > 32 * 1024 * 1024) {
        oversizedNames.push(f.name);
        continue;
      }
      validFiles.push(f);
    }
    if (unsupportedNames.length > 0) {
      toast.error(
        unsupportedNames.length === 1
          ? `${unsupportedNames[0]} 不是受支持的格式（仅支持 .md / .txt / .py），已跳过`
          : `已跳过 ${unsupportedNames.length} 个不支持格式的文件（仅支持 .md / .txt / .py）`,
      );
    }
    if (oversizedNames.length > 0) {
      toast.error(
        oversizedNames.length === 1
          ? `${oversizedNames[0]} 超过 32MB，已跳过`
          : `已跳过 ${oversizedNames.length} 个超过 32MB 的文件`,
      );
    }
    if (validFiles.length === 0) {
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }
    if (validFiles.length > 50) {
      toast.error("单次最多上传 50 个文件");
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
      const savedItems = normalizeUploadSavedItems(
        result,
        validFiles.map((f) => f.name),
      );
      const savedCount = savedItems.length;
      if (savedCount > 0) {
        await loadCore(topic, generation, savedItems[0]?.savedAs ?? null);
        void loadStats(topic, generation);
        void loadOverview();
        notifyTopicMutation(topic);
        const renamedItems = savedItems.filter((item) => item.renamed);
        if (savedCount === 1 && renamedItems.length === 1) {
          toast.success(
            `已存在同名文件，已另存为「${renamedItems[0].savedAs}」，正在更新索引…（如需替换内置文档，请打开原文件编辑）`,
          );
        } else {
          toast.success(`已上传 ${savedCount} 个文件，正在更新索引…`);
          if (renamedItems.length > 0) {
            toast.info(
              `已存在同名文件，已另存为：${renamedItems.map((r) => `「${r.savedAs}」`).join("、")}（如需替换内置文档，请打开原文件编辑）`,
            );
          }
        }
      }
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
    const generation = topicGenerationRef.current;
    if (!topic) return;
    const lockKey = `${topic}:${file.filename}`;
    if (deletingFileRef.current.has(lockKey)) return;
    const confirmMsg =
      file.origin === "builtin"
        ? `隐藏内置文档「${file.filename}」？它将不再参与你的出题与检索，可在「已隐藏的内置文档」中恢复。`
        : file.origin === "modified"
          ? `删除「${file.filename}」会同时丢弃你的修改并隐藏内置版本。只想撤销修改请用「恢复内置版本」。确定继续吗？`
          : `确定删除「${file.filename}」？此操作不可撤销。`;
    if (!window.confirm(confirmMsg)) return;
    deletingFileRef.current.add(lockKey);
    setDeletingFile(file.filename);
    try {
      await deleteCoreKnowledge(topic, file.filename, file.version);
      if (selectedRef.current !== topic) return;
      setCoreFiles((prev) => {
        const remaining = prev.filter((f) => f.filename !== file.filename);
        setActiveFilename((current) => {
          if (current !== file.filename) return current;
          const next = remaining[0]?.filename ?? null;
          activeFilenameRef.current = next;
          if (next && remaining[0]?.content === undefined) {
            void loadCoreFile(topic, next, topicGenerationRef.current);
          }
          return next;
        });
        return remaining;
      });
      setCoreDrafts((prev) => {
        const next = { ...prev };
        delete next[file.filename];
        return next;
      });
      if (file.origin === "builtin" || file.origin === "modified") {
        void loadHiddenBuiltins(topic, generation);
      }
      void loadStats(topic, generation);
      void loadOverview();
      notifyTopicMutation(topic);
      if (file.origin === "builtin") {
        toast.success(`已隐藏内置文档「${file.filename}」，正在更新索引…`);
      } else if (file.origin === "modified") {
        toast.success(`已删除修改并隐藏内置文档「${file.filename}」，正在更新索引…`);
      } else {
        toast.success("文件已删除，正在更新索引…");
      }
    } catch (e: unknown) {
      toast.error("删除失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      deletingFileRef.current.delete(lockKey);
      setDeletingFile((cur) => (cur === file.filename ? null : cur));
    }
  };

  const handleRestoreFile = async (filename: string, confirmOverwrite: boolean) => {
    const topic = selected;
    const generation = topicGenerationRef.current;
    if (!topic) return;
    const lockKey = `${topic}:${filename}`;
    if (restoringFileRef.current.has(lockKey)) return;
    if (
      confirmOverwrite &&
      !window.confirm(`将丢弃你对「${filename}」的修改并恢复为内置版本，确定吗？`)
    ) {
      return;
    }
    const currentFile = coreFiles.find((f) => f.filename === filename);
    restoringFileRef.current.add(lockKey);
    setRestoringFile(filename);
    try {
      await restoreCoreKnowledge(topic, filename, confirmOverwrite ? currentFile?.version : undefined);
      if (selectedRef.current !== topic || generation !== topicGenerationRef.current) return;
      setCoreDrafts((prev) => {
        if (!(filename in prev)) return prev;
        const next = { ...prev };
        delete next[filename];
        return next;
      });
      await loadCore(topic, generation, filename);
      setRestoreNonce((n) => n + 1);
      void loadHiddenBuiltins(topic, generation);
      void loadStats(topic, generation);
      void loadOverview();
      notifyTopicMutation(topic);
      toast.success(
        confirmOverwrite
          ? `已恢复「${filename}」为内置版本，正在更新索引…`
          : `已恢复内置文档「${filename}」，正在更新索引…`,
      );
    } catch (e: unknown) {
      toast.error("恢复失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      restoringFileRef.current.delete(lockKey);
      setRestoringFile((cur) => (cur === filename ? null : cur));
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
      await generateKnowledge(
        topic,
        {
          onProgress: (msg) => {
            if (!controller.signal.aborted && selectedRef.current === topic && generation === topicGenerationRef.current) {
              setGenProgress(msg);
            }
          },
        },
        controller.signal,
      );
      if (controller.signal.aborted || selectedRef.current !== topic || generation !== topicGenerationRef.current) {
        return;
      }
      await loadCore(topic, generation, "README.md");
      if (controller.signal.aborted || selectedRef.current !== topic || generation !== topicGenerationRef.current) {
        return;
      }
      await loadCoreFile(topic, "README.md", generation);
      void loadStats(topic, generation);
      void loadOverview();
      notifyTopicMutation(topic);
      toast.success("AI 已生成基础内容，正在更新索引…");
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
    if (selected && anyDirty && !window.confirm("当前领域有未保存的修改，切换会丢失。是否继续？")) {
      return;
    }
    clearWorkspaceState(key);
    setTab("core");
    setSearchParams({ topic: key });
  };

  const handleBackToOverview = () => {
    if (selected && anyDirty && !window.confirm("当前领域有未保存的修改，返回会丢失。是否继续？")) {
      return;
    }
    clearWorkspaceState(null);
    setSearchParams({});
  };

  const handleCreateTopic = async (name: string, icon: string, enabled: boolean) => {
    try {
      const result = await createTopic(name, icon, enabled);
      await Promise.all([refreshTopics(), loadOverview(), loadChunkCounts()]);
      handleSelectTopic(result.key);
      toast.success(`已添加领域：${name}`);
      return true;
    } catch (e: unknown) {
      toast.error("添加失败: " + (e instanceof Error ? e.message : String(e)));
      return false;
    }
  };

  const handleUpdateTopic = async (key: string, name: string, icon: string) => {
    try {
      const res = await updateTopic(key, { name, icon });
      setTopics((prev) => ({ ...prev, [key]: res.topic }));
      setOverview((prev) => {
        if (!prev || !prev.topics[key]) return prev;
        return {
          ...prev,
          topics: {
            ...prev.topics,
            [key]: { ...prev.topics[key], name: res.topic.name, icon: res.topic.icon },
          },
        };
      });
      toast.success(`已更新领域「${res.topic.name}」`);
      return true;
    } catch (e: unknown) {
      toast.error("更新失败: " + (e instanceof Error ? e.message : String(e)));
      return false;
    }
  };

  const handleDeleteTopic = async (key: string) => {
    if (deletingTopicRef.current.has(key)) return;
    if (!window.confirm(`确定删除「${topics[key]?.name || key}」？该领域的全部文档与向量索引将被移除。`)) {
      return;
    }
    deletingTopicRef.current.add(key);
    setDeletingTopic(key);
    try {
      await deleteTopic(key);
      if (selectedRef.current === key) {
        clearWorkspaceState(null);
        setSearchParams({}, { replace: true });
      }
      const coreDraftKey = userDraftKey(userId, "knowledge:core:" + key);
      const hfDraftKey = userDraftKey(userId, "knowledge:hf:" + key);
      if (coreDraftKey) safeStorageRemove(coreDraftKey);
      if (hfDraftKey) safeStorageRemove(hfDraftKey);
      await Promise.all([refreshTopics(), loadOverview(), loadChunkCounts()]);
      toast.success("领域已删除");
    } catch (e: unknown) {
      toast.error("删除失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      deletingTopicRef.current.delete(key);
      setDeletingTopic((cur) => (cur === key ? null : cur));
    }
  };

  const handleToggleTopic = async (key: string, enabled: boolean) => {
    if (togglingTopics[key]) return;
    const prevEnabled = topics[key]?.enabled !== false;
    setTogglingTopics((prev) => ({ ...prev, [key]: true }));
    setTopics((prev) =>
      prev[key] ? { ...prev, [key]: { ...prev[key], enabled } } : prev,
    );
    setOverview((prev) => {
      if (!prev || !prev.topics[key]) return prev;
      const nextTopics = { ...prev.topics, [key]: { ...prev.topics[key], enabled } };
      return {
        topics: nextTopics,
        summary: {
          ...prev.summary,
          enabled_topics: Object.values(nextTopics).filter((t) => t.enabled).length,
        },
      };
    });
    try {
      const res = await updateTopic(key, { enabled });
      setTopics((prev) => ({ ...prev, [key]: res.topic }));
      toast.success(
        enabled
          ? `已启用「${res.topic.name}」参与训练`
          : `已停用「${res.topic.name}」，暂不参与训练`,
      );
    } catch (e: unknown) {
      // Roll back optimistic state on error
      setTopics((prev) =>
        prev[key] ? { ...prev, [key]: { ...prev[key], enabled: prevEnabled } } : prev,
      );
      setOverview((prev) => {
        if (!prev || !prev.topics[key]) return prev;
        const nextTopics = { ...prev.topics, [key]: { ...prev.topics[key], enabled: prevEnabled } };
        return {
          topics: nextTopics,
          summary: {
            ...prev.summary,
            enabled_topics: Object.values(nextTopics).filter((t) => t.enabled).length,
          },
        };
      });
      toast.error("切换失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setTogglingTopics((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
    }
  };

  const handleBatchToggle = async (enabled: boolean) => {
    if (batchToggling) return;
    setBatchToggling(true);
    try {
      const res = await batchUpdateTopicsEnabled(enabled);
      setTopics(res.topics);
      setOverview((prev) => {
        if (!prev) return prev;
        const nextTopics = { ...prev.topics };
        for (const k of Object.keys(nextTopics)) {
          if (k in res.topics) {
            nextTopics[k] = { ...nextTopics[k], enabled: res.topics[k].enabled };
          }
        }
        return {
          topics: nextTopics,
          summary: {
            ...prev.summary,
            enabled_topics: Object.values(nextTopics).filter((t) => t.enabled).length,
          },
        };
      });
      toast.success(enabled ? "已开启全部领域参与训练" : "已暂停全部领域参与训练");
    } catch (e: unknown) {
      toast.error("批量操作失败: " + (e instanceof Error ? e.message : String(e)));
    } finally {
      setBatchToggling(false);
    }
  };

  const isSharedSeed = Boolean(
    overview?.is_shared_seed ||
      Object.values(overview?.topics ?? {}).some((t) => t.is_shared_seed === true) ||
      coreFiles.some((f) => f.origin === "builtin" || f.origin === "modified" || f.origin === "custom"),
  );

  const {
    rebuildTasks,
    submitting,
    hasActiveTask,
    nowSec,
    refreshStatus,
    notifyTopicMutation,
    rebuildTopic,
    rebuildAll,
  } = useIndexRebuildPolling({
    selected,
    topics,
    isSharedSeed,
    onTopicCompleted: (t) => {
      void loadStats(t);
    },
    onAnyCompleted: () => {
      void loadChunkCounts();
      void loadOverview();
    },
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

  if (!topicsLoaded && selectedParam) {
    return (
      <div className="sig-page flex flex-1 items-center justify-center">
        <div className="flex items-center gap-2 text-sm text-dim">
          <Loader2 size={16} className="animate-spin text-primary" /> 正在加载知识领域...
        </div>
      </div>
    );
  }

  return (
    <>
      {selected ? (
        <KnowledgeTopicWorkspace
          topics={topics}
          selected={selected}
          tab={tab}
          onTabChange={setTab}
          onBackToOverview={handleBackToOverview}
          onSelectTopic={handleSelectTopic}
          onEditTopic={(t) => setEditingTopic(t)}
          onToggleTopic={(k, next) => void handleToggleTopic(k, next)}
          togglingTopic={Boolean(togglingTopics[selected])}
          anyDirty={anyDirty}
          stats={stats}
          overviewTopic={overview?.topics?.[selected] ?? null}
          chunkCounts={chunkCounts}
          onRefreshStats={() => void loadStats(selected)}
          rebuildTasks={rebuildTasks}
          submitting={submitting}
          hasActiveTask={hasActiveTask}
          isSharedSeed={isSharedSeed}
          nowSec={nowSec}
          onRebuildCurrent={(force = false) =>
            void rebuildTopic(selected, topics[selected]?.name || selected, force, isSharedSeed)
          }
          onRebuildAll={() => void rebuildAll(Object.keys(topics).length, isSharedSeed)}
          onRefreshRebuildStatus={() => void refreshStatus()}
          coreFiles={coreFiles}
          coreLoading={coreLoading}
          coreLoadError={coreLoadError}
          coreLoadedTopic={coreLoadedTopic}
          activeFilename={activeFilename}
          coreDrafts={coreDrafts}
          coreSaving={coreSaving}
          coreLoadingFile={coreLoadingFile}
          coreIsEmpty={coreIsEmpty}
          conflictNotice={conflictNotice}
          onSelectCoreFile={handleSelectCoreFile}
          onRetryLoadCore={() => void loadCore(selected)}
          onRetryLoadCoreFile={(fn) => void loadCoreFile(selected, fn, topicGenerationRef.current)}
          onSyncCoreDraft={handleSyncDraft}
          onSaveCoreFile={(fn, c) => void handleSaveCore(fn, c)}
          onDeleteCoreFile={(f) => void handleDeleteFile(f)}
          deletingFile={deletingFile}
          hiddenBuiltins={hiddenBuiltins}
          restoringFile={restoringFile}
          restoreNonce={restoreNonce}
          onRestoreModifiedFile={(fn) => void handleRestoreFile(fn, true)}
          onRestoreHiddenBuiltin={(fn) => void handleRestoreFile(fn, false)}
          showNewFile={showNewFile}
          newFileName={newFileName}
          creatingFile={creatingFile}
          onToggleNewFile={setShowNewFile}
          onNewFileNameChange={setNewFileName}
          onCreateFile={() => void handleCreateFile()}
          fileInputRef={fileInputRef}
          uploading={uploading}
          onUploadFiles={(fl) => void handleUploadFiles(fl)}
          generating={generating}
          genProgress={genProgress}
          onGenerateCore={() => void handleGenerate()}
          highFreq={highFreq}
          highFreqDraft={highFreqDraft}
          highFreqMtime={highFreqMtime}
          highFreqLoading={highFreqLoading}
          highFreqLoadError={highFreqLoadError}
          highFreqLoadedTopic={highFreqLoadedTopic}
          hfConflict={hfConflict}
          hfSaving={hfSaving}
          onRetryLoadHighFreq={() => void loadHighFreq(selected)}
          onHighFreqChange={(content) =>
            setHfEdit((prev) =>
              content === highFreq
                ? null
                : { content, baseVersion: prev ? prev.baseVersion : highFreqVersion ?? null },
            )
          }
          onResetHighFreq={() => {
            clearHfDraft();
            setHfEdit(null);
          }}
          onSaveHighFreq={() => void handleSaveHighFreq()}
        />
      ) : (
        <KnowledgeOverviewGrid
          topics={topics}
          overview={overview}
          overviewLoading={overviewLoading}
          chunkCounts={chunkCounts}
          topicsLoadError={topicsLoadError}
          rebuildTasks={rebuildTasks}
          submitting={submitting}
          hasActiveTask={hasActiveTask}
          isSharedSeed={isSharedSeed}
          nowSec={nowSec}
          togglingTopics={togglingTopics}
          batchToggling={batchToggling}
          deletingTopic={deletingTopic}
          onRetryLoad={() => {
            void loadTopicsAndOverview();
            void loadOverview();
          }}
          onSelectTopic={handleSelectTopic}
          onOpenCreateModal={() => {
            setEditingTopic(null);
            setShowCreateModal(true);
          }}
          onEditTopic={(t) => setEditingTopic(t)}
          onToggleTopic={(k, next) => void handleToggleTopic(k, next)}
          onBatchToggle={(next) => void handleBatchToggle(next)}
          onDeleteTopic={(k) => void handleDeleteTopic(k)}
          onRebuildTopic={(k, name) => void rebuildTopic(k, name, false, isSharedSeed)}
          onRebuildAll={() => void rebuildAll(Object.keys(topics).length, isSharedSeed)}
          onRefreshRebuildStatus={() => void refreshStatus()}
        />
      )}

      <CreateTopicModal
        open={showCreateModal || editingTopic !== null}
        editingTopic={editingTopic}
        onClose={() => {
          setShowCreateModal(false);
          setEditingTopic(null);
        }}
        onCreateTopic={handleCreateTopic}
        onUpdateTopic={handleUpdateTopic}
      />
    </>
  );
}
