import { useState, useRef, useEffect, useCallback } from "react";
import { Eraser, FileText, Loader2, PanelLeftOpen } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import useDraftPersist from "../hooks/useDraftPersist";
import { useAuth } from "../contexts/AuthContext";
import { userDraftKey } from "../lib/userDrafts";
import {
  createQASession,
  listQASessions,
  deleteQASession,
  renameQASession,
  loadQAMessages,
  clearQAMessages,
  streamQAChat,
  regenerateQAChat,
  generateQASummary,
  ingestQACardToKnowledge,
  type QASession,
  type QAMessage,
  type QASummaryResult,
} from "../api/qa_arena";
import {
  ACCEPTED_IMAGE_TYPES,
  createQAIngestIdempotencyKey,
  MAX_IMAGE_BYTES,
  MAX_IMAGES,
  readFileAsDataURL,
} from "../features/qa-arena/qaArenaUtils";
import { ArenaSessionSidebar } from "../features/qa-arena/ArenaSessionSidebar";
import {
  ArenaMessageStream,
  EmptyChat,
  EmptyWelcome,
  LoadFailure,
} from "../features/qa-arena/ArenaMessageList";
import { ArenaComposer, ArenaSummaryDrawer } from "../features/qa-arena/ArenaComposerAndDrawer";

export default function QAArena() {
  const { user } = useAuth();
  const [sessions, setSessions] = useState<QASession[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<QAMessage[]>([]);
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState<{ preview: string; dataUrl: string }[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [streamStage, setStreamStage] = useState("");
  const [imageContextNotice, setImageContextNotice] = useState("");
  const [isSummarizing, setIsSummarizing] = useState(false);
  const [summaryProgress, setSummaryProgress] = useState("");
  const [summaryResult, setSummaryResult] = useState<QASummaryResult | null>(null);
  const [summarySessionId, setSummarySessionId] = useState<string | null>(null);
  const [showSummary, setShowSummary] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [ingestResult, setIngestResult] = useState<{ ok: boolean; topic: string | null; reason: string } | null>(null);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [sessionListBusy, setSessionListBusy] = useState(false);
  const [sessionListError, setSessionListError] = useState<string | null>(null);
  const [sessionLoadError, setSessionLoadError] = useState<string | null>(null);
  const [sessionListReloadGeneration, setSessionListReloadGeneration] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [loaded, setLoaded] = useState(false);

  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const rafRef = useRef<number | null>(null);
  const isStreamingRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const summaryAbortRef = useRef<AbortController | null>(null);
  const summaryGenerationRef = useRef(0);
  const ingestGenerationRef = useRef(0);
  const ingestingRef = useRef(false);
  const ingestAbortRef = useRef<AbortController | null>(null);
  const ingestRequestKeyRef = useRef<string | null>(null);
  const streamGenerationRef = useRef(0);
  const attachmentGenerationRef = useRef(0);
  const sessionLoadingRef = useRef(false);
  const sessionListBusyRef = useRef(false);
  const sessionLoadGenerationRef = useRef(0);
  const sessionsMutationGenerationRef = useRef(0);
  const mountedRef = useRef(false);
  const messageObjectUrlsRef = useRef<Set<string>>(new Set());
  const attachmentObjectUrlsRef = useRef<Set<string>>(new Set());
  const activeIdRef = useRef<string | null>(null);
  const switchReqRef = useRef<string | null>(null);

  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);

  const cancelSummaryWork = useCallback(() => {
    summaryGenerationRef.current += 1;
    summaryAbortRef.current?.abort();
    summaryAbortRef.current = null;
    setIsSummarizing(false);
    setSummaryProgress("");
  }, []);

  const cancelIngestWork = useCallback(() => {
    ingestGenerationRef.current += 1;
    const controller = ingestAbortRef.current;
    ingestAbortRef.current = null;
    ingestRequestKeyRef.current = null;
    ingestingRef.current = false;
    controller?.abort();
    setIngesting(false);
  }, []);

  const cancelStreamForTransition = useCallback(() => {
    streamGenerationRef.current += 1;
    const controller = abortRef.current;
    abortRef.current = null;
    controller?.abort();
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    isStreamingRef.current = false;
    setIsStreaming(false);
    setStreamStage("");
  }, []);

  const revokeMessageObjectUrls = useCallback(() => {
    messageObjectUrlsRef.current.forEach((url) => URL.revokeObjectURL(url));
    messageObjectUrlsRef.current.clear();
  }, []);

  const revokeAttachmentObjectUrl = useCallback((url: string) => {
    attachmentObjectUrlsRef.current.delete(url);
    URL.revokeObjectURL(url);
  }, []);

  const discardAttachments = useCallback(() => {
    attachmentGenerationRef.current += 1;
    attachmentObjectUrlsRef.current.forEach((url) => URL.revokeObjectURL(url));
    attachmentObjectUrlsRef.current.clear();
    setAttachments([]);
  }, []);

  useEffect(() => {
    const attachmentObjectUrls = attachmentObjectUrlsRef.current;
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      streamGenerationRef.current += 1;
      summaryGenerationRef.current += 1;
      ingestGenerationRef.current += 1;
      attachmentGenerationRef.current += 1;
      ingestingRef.current = false;
      ingestRequestKeyRef.current = null;
      abortRef.current?.abort();
      summaryAbortRef.current?.abort();
      ingestAbortRef.current?.abort();
      ingestAbortRef.current = null;
      revokeMessageObjectUrls();
      attachmentObjectUrls.forEach((url) => URL.revokeObjectURL(url));
      attachmentObjectUrls.clear();
    };
  }, [revokeMessageObjectUrls]);

  useEffect(() => {
    if (!scrollRef.current || isStreamingRef.current) return;
    scrollRef.current.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages]);

  useEffect(() => {
    if (activeId && window.matchMedia?.("(min-width: 768px) and (hover: hover)").matches) {
      inputRef.current?.focus();
    }
  }, [activeId]);

  const { clear: clearDraft } = useDraftPersist({
    key: activeId ? userDraftKey(user?.id, `qa:draft:${activeId}`) : null,
    value: input,
    onRestore: (restored) => setInput(restored),
    isEmpty: (text) => !text.trim(),
  });

  const switchSession = useCallback(
    async (id: string) => {
      cancelStreamForTransition();
      cancelSummaryWork();
      cancelIngestWork();
      const requestGeneration = ++sessionLoadGenerationRef.current;
      sessionLoadingRef.current = true;
      setSessionLoading(true);
      activeIdRef.current = id;
      switchReqRef.current = id;
      setActiveId(id);
      revokeMessageObjectUrls();
      discardAttachments();
      setMessages([]);
      setSummaryResult(null);
      setSummarySessionId(null);
      setShowSummary(false);
      setIngestResult(null);
      setSessionLoadError(null);
      setStreamError(null);
      setImageContextNotice("");
      setInput("");
      try {
        const msgs = await loadQAMessages(id);
        if (
          mountedRef.current &&
          sessionLoadGenerationRef.current === requestGeneration &&
          switchReqRef.current === id
        ) {
          setMessages(msgs);
          setSessionLoadError(null);
        }
      } catch (error: unknown) {
        if (
          mountedRef.current &&
          sessionLoadGenerationRef.current === requestGeneration &&
          switchReqRef.current === id
        ) {
          setMessages([]);
          setSessionLoadError(error instanceof Error ? error.message : "无法加载会话消息");
        }
      } finally {
        if (mountedRef.current && sessionLoadGenerationRef.current === requestGeneration) {
          sessionLoadingRef.current = false;
          setSessionLoading(false);
        }
      }
    },
    [cancelIngestWork, cancelStreamForTransition, cancelSummaryWork, discardAttachments, revokeMessageObjectUrls]
  );

  useEffect(() => {
    let active = true;
    listQASessions()
      .then((data) => {
        if (!active) return;
        setSessionListError(null);
        setSessions(data.sessions);
        setLoaded(true);
        if (data.sessions.length > 0) {
          void switchSession(data.sessions[0].id);
        }
      })
      .catch((error: unknown) => {
        if (active) setSessionListError(error instanceof Error ? error.message : "无法加载会话列表");
      })
      .finally(() => {
        if (active) setLoaded(true);
      });
    return () => {
      active = false;
      sessionLoadGenerationRef.current += 1;
      sessionLoadingRef.current = false;
      switchReqRef.current = null;
    };
  }, [sessionListReloadGeneration, switchSession]);

  const retrySessionList = useCallback(() => {
    setLoaded(false);
    setSessionListError(null);
    setSessionListReloadGeneration((generation) => generation + 1);
  }, []);

  const handleNewSession = async () => {
    if (sessionLoadingRef.current || sessionListBusyRef.current) return;
    sessionListBusyRef.current = true;
    setSessionListBusy(true);
    const previousId = activeIdRef.current;
    cancelStreamForTransition();
    cancelSummaryWork();
    cancelIngestWork();
    sessionsMutationGenerationRef.current += 1;
    const requestGeneration = ++sessionLoadGenerationRef.current;
    sessionLoadingRef.current = true;
    setSessionLoading(true);
    switchReqRef.current = null;
    activeIdRef.current = null;
    setSummaryResult(null);
    setSummarySessionId(null);
    setShowSummary(false);
    setIngestResult(null);
    try {
      const session = await createQASession();
      if (!mountedRef.current || sessionLoadGenerationRef.current !== requestGeneration) return;
      setSessions((prev) => [session, ...prev]);
      switchReqRef.current = session.id;
      activeIdRef.current = session.id;
      setActiveId(session.id);
      sessionLoadingRef.current = false;
      setSessionLoading(false);
      revokeMessageObjectUrls();
      discardAttachments();
      setMessages([]);
      setImageContextNotice("");
      setInput("");
      setIngesting(false);
      setSessionLoadError(null);
      setStreamError(null);
      if (window.matchMedia?.("(min-width: 768px) and (hover: hover)").matches) {
        inputRef.current?.focus();
      }
    } catch (error: unknown) {
      if (!mountedRef.current || sessionLoadGenerationRef.current !== requestGeneration) return;
      switchReqRef.current = previousId;
      activeIdRef.current = previousId;
      sessionLoadingRef.current = false;
      setSessionLoading(false);
      toast.error(error instanceof Error ? error.message : "无法创建新会话");
    } finally {
      sessionListBusyRef.current = false;
      if (mountedRef.current && sessionLoadGenerationRef.current === requestGeneration) {
        setSessionListBusy(false);
      }
    }
  };

  const handleDeleteSession = async (id: string) => {
    const deletingActive = activeIdRef.current === id;
    if (sessionLoadingRef.current || sessionListBusyRef.current) return;
    sessionListBusyRef.current = true;
    setSessionListBusy(true);
    sessionsMutationGenerationRef.current += 1;
    if (deletingActive) {
      cancelStreamForTransition();
      cancelSummaryWork();
      cancelIngestWork();
      sessionLoadGenerationRef.current += 1;
      sessionLoadingRef.current = true;
      setSessionLoading(true);
      activeIdRef.current = null;
      switchReqRef.current = null;
      setSummaryResult(null);
      setSummarySessionId(null);
      setShowSummary(false);
      setIngestResult(null);
    }
    try {
      await deleteQASession(id);
    } catch (error: unknown) {
      sessionListBusyRef.current = false;
      if (!mountedRef.current) return;
      if (deletingActive) {
        activeIdRef.current = id;
        switchReqRef.current = id;
        sessionLoadingRef.current = false;
        setSessionLoading(false);
      }
      setSessionListBusy(false);
      toast.error(error instanceof Error ? error.message : "无法删除会话");
      return;
    }
    if (!mountedRef.current) {
      sessionListBusyRef.current = false;
      return;
    }
    const remaining = sessions.filter((s) => s.id !== id);
    setSessions(remaining);
    sessionListBusyRef.current = false;
    setSessionListBusy(false);
    if (deletingActive) {
      revokeMessageObjectUrls();
      if (remaining.length > 0) {
        void switchSession(remaining[0].id);
      } else {
        cancelSummaryWork();
        cancelIngestWork();
        discardAttachments();
        switchReqRef.current = null;
        activeIdRef.current = null;
        sessionLoadingRef.current = false;
        setSessionLoading(false);
        setActiveId(null);
        setMessages([]);
        setInput("");
        setSummaryResult(null);
        setSummarySessionId(null);
        setShowSummary(false);
        setIngestResult(null);
        setSessionLoadError(null);
      }
    }
  };

  const handleRename = async (id: string) => {
    if (sessionLoadingRef.current || sessionListBusyRef.current) return;
    const title = editTitle.trim();
    if (!title) {
      setEditingId(null);
      return;
    }
    sessionListBusyRef.current = true;
    setSessionListBusy(true);
    sessionsMutationGenerationRef.current += 1;
    try {
      await renameQASession(id, title);
      if (!mountedRef.current) return;
      sessionsMutationGenerationRef.current += 1;
      setSessions((prev) => prev.map((s) => (s.id === id ? { ...s, title } : s)));
      setEditingId(null);
    } catch (error: unknown) {
      if (mountedRef.current) {
        toast.error(error instanceof Error ? error.message : "无法重命名会话");
      }
    } finally {
      sessionListBusyRef.current = false;
      if (mountedRef.current) setSessionListBusy(false);
    }
  };

  // ``restoreOnFailure``: the reply the server keeps when a regeneration fails or
  // is stopped; show it again instead of the partial/empty attempt.
  const consumeStream = useCallback(async (
    sid: string,
    makeStream: (signal: AbortSignal) => AsyncGenerator<any>,
    restoreOnFailure?: QAMessage,
  ) => {
    const streamGeneration = ++streamGenerationRef.current;
    const sessionsMutationGeneration = sessionsMutationGenerationRef.current;
    setIsStreaming(true);
    isStreamingRef.current = true;
    setStreamError(null);
    setStreamStage("");

    const controller = new AbortController();
    abortRef.current = controller;

    let assistantContent = "";
    let assistantReasoning = "";
    let pendingUpdate = false;
    let errMsg: string | null = null;
    let aborted = false;

    const flushUpdate = () => {
      rafRef.current = null;
      pendingUpdate = false;
      if (streamGenerationRef.current !== streamGeneration || activeIdRef.current !== sid) return;
      setMessages((prev) => {
        const updated = [...prev];
        updated[updated.length - 1] = {
          role: "assistant",
          content: assistantContent,
          created_at: "",
          reasoning: assistantReasoning,
        };
        return updated;
      });
      if (scrollRef.current) {
        scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
      }
    };

    const scheduleFlush = () => {
      if (!pendingUpdate) {
        pendingUpdate = true;
        rafRef.current = requestAnimationFrame(flushUpdate);
      }
    };

    try {
      for await (const event of makeStream(controller.signal)) {
        if (event.type === "token") {
          assistantContent += event.content;
          scheduleFlush();
        } else if (event.type === "reasoning") {
          assistantReasoning += event.content;
          scheduleFlush();
        } else if (event.type === "stage") {
          if (streamGenerationRef.current === streamGeneration) {
            const message = event.message || "";
            setStreamStage(message);
            const noticeStart = message.indexOf("；本次模型请求图片上限");
            if (noticeStart >= 0) {
              setImageContextNotice(`图片上下文提示：${message.slice(noticeStart + 1)}`);
            }
          }
        } else if (event.type === "error") {
          errMsg = event.message || "生成失败，请点击重新生成";
          break;
        } else if (event.type === "done") {
          break;
        }
      }
    } catch (err: any) {
      if (err?.name !== "AbortError") {
        errMsg = err?.message || "网络异常，请点击重新生成";
      } else {
        aborted = true;
      }
    } finally {
      if (streamGenerationRef.current === streamGeneration && rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      if (streamGenerationRef.current === streamGeneration && activeIdRef.current === sid) {
        const restored = (errMsg || aborted) && restoreOnFailure ? restoreOnFailure : null;
        setMessages((prev) => {
          const updated = [...prev];
          updated[updated.length - 1] = restored ?? {
            role: "assistant",
            content: assistantContent,
            created_at: "",
            reasoning: assistantReasoning,
          };
          return updated;
        });
      }
      if (streamGenerationRef.current === streamGeneration && abortRef.current === controller) {
        abortRef.current = null;
        isStreamingRef.current = false;
        setIsStreaming(false);
        setStreamStage("");
        if (errMsg && activeIdRef.current === sid) setStreamError(errMsg);
      }
      if (streamGenerationRef.current === streamGeneration && activeIdRef.current === sid) {
        listQASessions()
          .then((data) => {
            if (
              streamGenerationRef.current === streamGeneration &&
              activeIdRef.current === sid &&
              sessionsMutationGenerationRef.current === sessionsMutationGeneration
            ) {
              setSessions(data.sessions);
            }
          })
          .catch(() => {});
      }
    }
  }, []);

  const addImageFiles = useCallback(
    async (files: FileList | File[] | null) => {
      if (!files) return;
      const attachmentGeneration = attachmentGenerationRef.current;
      const list = Array.from(files).filter((f) => f.type.startsWith("image/"));
      if (list.length === 0) return;
      const accepted: { preview: string; dataUrl: string }[] = [];
      for (const file of list) {
        if (!ACCEPTED_IMAGE_TYPES.includes(file.type)) {
          toast.error(`不支持的图片格式：${file.name || file.type}`);
          continue;
        }
        if (file.size > MAX_IMAGE_BYTES) {
          toast.error(`图片过大（需 ≤ 6MB）：${file.name}`);
          continue;
        }
        try {
          const dataUrl = await readFileAsDataURL(file);
          if (attachmentGenerationRef.current !== attachmentGeneration) {
            accepted.forEach((item) => revokeAttachmentObjectUrl(item.preview));
            return;
          }
          const preview = URL.createObjectURL(file);
          attachmentObjectUrlsRef.current.add(preview);
          accepted.push({ preview, dataUrl });
        } catch {
          if (attachmentGenerationRef.current === attachmentGeneration) {
            toast.error(`读取图片失败：${file.name}`);
          }
        }
      }
      if (accepted.length === 0) return;
      setAttachments((prev) => {
        if (attachmentGenerationRef.current !== attachmentGeneration) {
          accepted.forEach((item) => revokeAttachmentObjectUrl(item.preview));
          return prev;
        }
        const room = MAX_IMAGES - prev.length;
        if (room <= 0) {
          toast.error(`最多上传 ${MAX_IMAGES} 张图片`);
          accepted.forEach((item) => revokeAttachmentObjectUrl(item.preview));
          return prev;
        }
        if (accepted.length > room) {
          toast.error(`最多上传 ${MAX_IMAGES} 张图片，多余的已忽略`);
          accepted.slice(room).forEach((item) => revokeAttachmentObjectUrl(item.preview));
        }
        return [...prev, ...accepted.slice(0, room)];
      });
    },
    [revokeAttachmentObjectUrl]
  );

  const removeAttachment = useCallback(
    (idx: number) => {
      setAttachments((prev) => {
        const a = prev[idx];
        if (a) revokeAttachmentObjectUrl(a.preview);
        return prev.filter((_, i) => i !== idx);
      });
    },
    [revokeAttachmentObjectUrl]
  );

  const handleSend = async (overrideText?: string) => {
    const text = (overrideText || input).trim();
    const imgs = attachments;
    if (
      (!text && imgs.length === 0) ||
      isStreamingRef.current ||
      sessionLoadingRef.current ||
      !!sessionLoadError ||
      !activeId ||
      activeIdRef.current !== activeId
    ) {
      return;
    }
    const sid = activeId;
    attachmentGenerationRef.current += 1;

    cancelSummaryWork();
    cancelIngestWork();
    setImageContextNotice("");
    setSummaryResult(null);
    setSummarySessionId(null);
    setShowSummary(false);
    setIngestResult(null);

    const previews = imgs.map((a) => a.preview);
    const dataUrls = imgs.map((a) => a.dataUrl);
    previews.forEach((url) => {
      if (url.startsWith("blob:")) {
        attachmentObjectUrlsRef.current.delete(url);
        messageObjectUrlsRef.current.add(url);
      }
    });

    setMessages((prev) => [
      ...prev,
      { role: "user", content: text, created_at: new Date().toISOString(), images: previews },
      { role: "assistant", content: "", created_at: "" },
    ]);
    setInput("");
    clearDraft();
    setAttachments([]);
    if (inputRef.current) inputRef.current.style.height = "auto";

    await consumeStream(sid, (signal) => streamQAChat(sid, text, dataUrls, signal));
  };

  const handleRegenerate = async () => {
    if (
      !activeId ||
      activeIdRef.current !== activeId ||
      sessionLoadingRef.current ||
      isStreamingRef.current ||
      !!sessionLoadError ||
      messages.length === 0
    ) {
      return;
    }
    const sid = activeId;
    const lastMessage = messages[messages.length - 1];
    const previousReply = lastMessage?.role === "assistant" && lastMessage.content ? lastMessage : undefined;
    cancelSummaryWork();
    cancelIngestWork();
    setImageContextNotice("");
    setSummaryResult(null);
    setSummarySessionId(null);
    setShowSummary(false);
    setIngestResult(null);

    setMessages((prev) => {
      if (prev.length === 0) return prev;
      const last = prev[prev.length - 1];
      if (last.role === "assistant") {
        const updated = [...prev];
        updated[updated.length - 1] = { role: "assistant", content: "", created_at: "" };
        return updated;
      }
      return [...prev, { role: "assistant", content: "", created_at: "" }];
    });

    await consumeStream(sid, (signal) => regenerateQAChat(sid, signal), previousReply);
  };

  const handleClearMessages = async () => {
    if (
      !activeId ||
      activeIdRef.current !== activeId ||
      sessionLoadingRef.current ||
      isStreamingRef.current ||
      !!sessionLoadError
    ) {
      return;
    }
    const sid = activeId;
    const requestGeneration = ++sessionLoadGenerationRef.current;
    sessionLoadingRef.current = true;
    setSessionLoading(true);
    cancelSummaryWork();
    cancelIngestWork();
    setSummaryResult(null);
    setSummarySessionId(null);
    setShowSummary(false);
    setIngestResult(null);
    setImageContextNotice("");
    try {
      await clearQAMessages(sid);
      if (sessionLoadGenerationRef.current === requestGeneration && activeIdRef.current === sid) {
        revokeMessageObjectUrls();
        setMessages([]);
        setStreamError(null);
      }
    } catch (error: unknown) {
      if (sessionLoadGenerationRef.current === requestGeneration) {
        toast.error(error instanceof Error ? error.message : "无法清空会话消息");
      }
    } finally {
      if (sessionLoadGenerationRef.current === requestGeneration) {
        sessionLoadingRef.current = false;
        setSessionLoading(false);
      }
    }
  };

  const handleGenerateSummary = async () => {
    if (
      !activeId ||
      activeIdRef.current !== activeId ||
      sessionLoadingRef.current ||
      isStreamingRef.current ||
      summaryAbortRef.current !== null ||
      !!sessionLoadError
    ) {
      return;
    }
    const sid = activeId;
    const requestGeneration = ++summaryGenerationRef.current;
    cancelIngestWork();
    summaryAbortRef.current?.abort();
    const controller = new AbortController();
    summaryAbortRef.current = controller;
    setIsSummarizing(true);
    setSummarySessionId(null);
    setIngestResult(null);
    setSummaryProgress("正在分析对话内容...");
    try {
      const result = await generateQASummary(
        sid,
        (msg) => {
          if (summaryGenerationRef.current === requestGeneration && activeIdRef.current === sid) {
            setSummaryProgress(msg);
          }
        },
        controller.signal
      );
      if (summaryGenerationRef.current !== requestGeneration || activeIdRef.current !== sid) return;
      setSummaryResult(result);
      setSummarySessionId(sid);
      setShowSummary(true);
    } catch (err: any) {
      if (
        err?.name !== "AbortError" &&
        summaryGenerationRef.current === requestGeneration &&
        activeIdRef.current === sid
      ) {
        toast.error(err?.message || "总结生成失败，请重试");
      }
    } finally {
      if (summaryGenerationRef.current === requestGeneration) {
        summaryAbortRef.current = null;
        setIsSummarizing(false);
        setSummaryProgress("");
      }
    }
  };

  const handleIngestKnowledge = async () => {
    if (
      !activeId ||
      activeIdRef.current !== activeId ||
      sessionLoadingRef.current ||
      summarySessionId !== activeId ||
      !summaryResult ||
      ingestingRef.current ||
      ingestAbortRef.current !== null ||
      ingestRequestKeyRef.current !== null ||
      ingestResult?.ok
    ) {
      return;
    }
    const sid = activeId;
    const content = summaryResult.content;
    const requestGeneration = ++ingestGenerationRef.current;
    const controller = new AbortController();
    ingestAbortRef.current = controller;
    ingestingRef.current = true;
    setIngesting(true);
    setIngestResult(null);
    try {
      const idempotencyKey = await createQAIngestIdempotencyKey(sid, content);
      if (
        ingestGenerationRef.current !== requestGeneration ||
        ingestAbortRef.current !== controller ||
        controller.signal.aborted
      ) {
        return;
      }
      ingestRequestKeyRef.current = idempotencyKey;
      const r = await ingestQACardToKnowledge(sid, content, {
        signal: controller.signal,
        idempotencyKey,
      });
      if (ingestGenerationRef.current === requestGeneration && activeIdRef.current === sid) {
        setIngestResult(r);
      }
    } catch (e: any) {
      if (
        e?.name !== "AbortError" &&
        !controller.signal.aborted &&
        ingestGenerationRef.current === requestGeneration &&
        activeIdRef.current === sid
      ) {
        setIngestResult({ ok: false, topic: null, reason: e.message || "收录失败" });
      }
    } finally {
      if (ingestGenerationRef.current === requestGeneration && ingestAbortRef.current === controller) {
        ingestAbortRef.current = null;
        ingestRequestKeyRef.current = null;
        ingestingRef.current = false;
        setIngesting(false);
      }
    }
  };

  const activeSession = sessions.find((s) => s.id === activeId);

  if (!loaded) {
    return (
      <div className="flex-1 flex items-center justify-center">
        <Loader2 className="w-6 h-6 animate-spin" style={{ color: "var(--sig-accent)" }} />
      </div>
    );
  }

  return (
    <div className="sig-page sig-workspace flex flex-1 min-h-0 overflow-hidden">
      <ArenaSessionSidebar
        sessions={sessions}
        activeId={activeId}
        editingId={editingId}
        editTitle={editTitle}
        busy={sessionLoading || sessionListBusy}
        listError={sessionListError}
        sidebarOpen={sidebarOpen}
        onCloseSidebar={() => setSidebarOpen(false)}
        onNewSession={() => void handleNewSession()}
        onSelectSession={(id, fromMobile) => {
          if (!sessionLoadingRef.current && !sessionListBusyRef.current) {
            if (id !== activeId) void switchSession(id);
            if (fromMobile) setSidebarOpen(false);
          }
        }}
        onEditTitleChange={setEditTitle}
        onRename={(id) => void handleRename(id)}
        onCancelEdit={() => setEditingId(null)}
        onStartEdit={(id, title) => {
          setEditingId(id);
          setEditTitle(title);
        }}
        onDelete={(id) => void handleDeleteSession(id)}
      />

      <div className="sig-workspace-main flex-1 flex flex-col min-w-0 min-h-0">
        <div className="sig-workspace-header px-3 py-2.5 md:px-4 border-b border-border flex flex-nowrap items-center gap-2">
          <button
            type="button"
            onClick={() => setSidebarOpen(!sidebarOpen)}
            className="p-1.5 rounded hover:bg-secondary text-dim lg:hidden shrink-0"
            aria-label="打开会话列表"
          >
            <PanelLeftOpen className="w-5 h-5" />
          </button>
          <div className="sig-workspace-heading flex-1 min-w-0">
            <span className="sig-kicker hidden sm:block">// Q&amp;A / LIVE</span>
            <h2 className="sig-workspace-title truncate">{activeSession?.title || "问答演练场"}</h2>
          </div>
          {activeId && (
            <div className="sig-workspace-toolbar flex items-center gap-1 shrink-0 w-auto ml-auto justify-end">
              <Button
                variant="ghost"
                size="sm"
                className="gap-1 text-dim whitespace-nowrap hidden sm:inline-flex"
                onClick={() => void handleClearMessages()}
                disabled={sessionLoading || isStreaming || messages.length === 0}
              >
                <Eraser className="w-4 h-4" /> 清空
              </Button>
              <Button
                variant="ghost"
                size="icon"
                className="sm:hidden h-9 w-9 text-dim"
                onClick={() => void handleClearMessages()}
                disabled={sessionLoading || isStreaming || messages.length === 0}
                aria-label="清空消息"
                title="清空消息"
              >
                <Eraser className="w-4 h-4" />
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="gap-1 hidden sm:inline-flex"
                onClick={() => void handleGenerateSummary()}
                disabled={sessionLoading || isStreaming || isSummarizing || messages.length < 2}
              >
                {isSummarizing ? <Loader2 className="w-4 h-4 animate-spin" /> : <FileText className="w-4 h-4" />}
                生成知识卡片
              </Button>
              <Button
                variant="outline"
                size="icon"
                className="sm:hidden h-9 w-9"
                onClick={() => void handleGenerateSummary()}
                disabled={sessionLoading || isStreaming || isSummarizing || messages.length < 2}
                aria-label="生成知识卡片"
                title="生成知识卡片"
              >
                {isSummarizing ? <Loader2 className="w-4 h-4 animate-spin" /> : <FileText className="w-4 h-4" />}
              </Button>
              {isSummarizing && summaryProgress && (
                <span className="text-xs text-dim hidden lg:inline">{summaryProgress}</span>
              )}
            </div>
          )}
        </div>

        <div ref={scrollRef} className="sig-workspace-scroll flex-1 overflow-y-auto px-3 md:px-8 py-6">
          {sessionLoading ? (
            <div className="h-full flex items-center justify-center">
              <Loader2 className="w-5 h-5 animate-spin text-dim" />
            </div>
          ) : !activeId ? (
            sessionListError ? (
              <LoadFailure message={sessionListError} onRetry={retrySessionList} />
            ) : (
              <EmptyWelcome onNewSession={() => void handleNewSession()} />
            )
          ) : sessionLoadError ? (
            <LoadFailure message={sessionLoadError} onRetry={() => void switchSession(activeId)} />
          ) : messages.length === 0 ? (
            <EmptyChat onSend={(q) => void handleSend(q)} />
          ) : (
            <ArenaMessageStream
              messages={messages}
              isStreaming={isStreaming}
              streamStage={streamStage}
              imageContextNotice={imageContextNotice}
              sessionLoading={sessionLoading}
              onRegenerate={() => void handleRegenerate()}
            />
          )}
        </div>

        {activeId && !sessionLoadError && (
          <ArenaComposer
            inputRef={inputRef}
            input={input}
            attachments={attachments}
            isStreaming={isStreaming}
            sessionLoading={sessionLoading}
            sessionLoadError={sessionLoadError}
            streamError={streamError}
            onInputChange={setInput}
            onAddImageFiles={(f) => void addImageFiles(f)}
            onRemoveAttachment={removeAttachment}
            onSend={() => void handleSend()}
            onStop={() => abortRef.current?.abort()}
          />
        )}
      </div>

      {showSummary && summaryResult && (
        <ArenaSummaryDrawer
          summaryResult={summaryResult}
          sessionLoading={sessionLoading}
          ingesting={ingesting}
          ingestResult={ingestResult}
          onIngestKnowledge={() => void handleIngestKnowledge()}
          onClose={() => setShowSummary(false)}
        />
      )}
    </div>
  );
}
