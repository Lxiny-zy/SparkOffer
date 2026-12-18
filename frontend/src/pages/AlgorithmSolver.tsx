import { useState, useRef, useEffect } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import {
  AlertTriangle, ChevronDown, ChevronUp, Code2, Send, Save, Play, Library, Loader2, RefreshCw, X,
} from "lucide-react";
import { toast } from "sonner";
import { ApiError } from "../api/client";
import { solveAlgorithm, chatAlgorithm, saveAlgorithmCard } from "../api/interview";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import ChatBubble, { Markdown } from "@/components/ChatBubble";
import { scrollToElement } from "@/lib/utils";
import useDraftPersist, { readDraft } from "../hooks/useDraftPersist";
import type { ChatMessage } from "../types/api";
import { useAuth } from "../contexts/AuthContext";
import { userDraftKey } from "../lib/userDrafts";

const LANGUAGES = [
  { value: "python", label: "Python" },
  { value: "java", label: "Java" },
  { value: "cpp", label: "C++" },
  { value: "javascript", label: "JavaScript" },
  { value: "go", label: "Go" },
  { value: "typescript", label: "TypeScript" },
];

function safeHttpUrl(raw?: string | null): string | null {
  const trimmed = (raw || "").trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

export default function AlgorithmSolver() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const chatEndRef = useRef<HTMLDivElement>(null);
  // Solve and follow-up chat have independent request lifecycles. The UI keeps
  // them mutually exclusive, while request identity checks protect against a
  // late SSE callback from an aborted request writing into a newer session.
  const solveAbortRef = useRef<AbortController | null>(null);
  const chatAbortRef = useRef<AbortController | null>(null);
  const solveRequestRef = useRef(0);
  const chatRequestRef = useRef(0);
  const mountedRef = useRef(false);
  const seededFromStateRef = useRef(false);
  const userIdRef = useRef(user?.id);
  userIdRef.current = user?.id;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      solveAbortRef.current?.abort();
      chatAbortRef.current?.abort();
    };
  }, []);

  // Input state
  const [problemText, setProblemText] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [language, setLanguage] = useState("python");

  // Session state
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [solution, setSolution] = useState("");
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  // Read-only review mode: re-opened from collection, showing the saved flow.
  const [reviewing, setReviewing] = useState(false);
  const [problemCollapsed, setProblemCollapsed] = useState(false);

  // Loading states
  const [solving, setSolving] = useState(false);
  const [solveProgress, setSolveProgress] = useState("");
  const [solveError, setSolveError] = useState<string | null>(null);
  const [chatLoading, setChatLoading] = useState(false);
  const [chatProgress, setChatProgress] = useState("");
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);

  // Save dialog
  const [showSave, setShowSave] = useState(false);
  const [saveTitle, setSaveTitle] = useState("");
  const [saveDifficulty, setSaveDifficulty] = useState("");
  const [saveTags, setSaveTags] = useState("");
  const [saveNote, setSaveNote] = useState("");

  // Save dialog is modal: close on Escape (backdrop click + role/aria live on
  // the JSX below).
  useEffect(() => {
    if (!showSave) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !savingRef.current) setShowSave(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [showSave]);

  // Pre-fill from navigation state (re-open from collection)
  useEffect(() => {
    const s = location.state as any;
    if (s?.problemText) {
      solveRequestRef.current += 1;
      chatRequestRef.current += 1;
      solveAbortRef.current?.abort();
      solveAbortRef.current = null;
      chatAbortRef.current?.abort();
      chatAbortRef.current = null;
      seededFromStateRef.current = true;
      setSessionId(null);
      setSolving(false);
      setSolveProgress("");
      setChatLoading(false);
      setChatProgress("");
      setSolveError(null);
      setShowSave(false);
      setChatInput("");
      setProblemText(s.problemText);
      setSourceUrl(s.sourceUrl || "");
      setLanguage(s.language || "python");
      // Restore the full saved flow so re-opening a collected card shows the
      // original solve + chat (read-only review), not just the problem text.
      // No sessionId is set, so the save/chat/restart actions stay hidden.
      if (s.solution || (s.conversationHistory && s.conversationHistory.length)) {
        setSolution(s.solution || "");
        setChatMessages(
          (s.conversationHistory || []).map((m: any) => ({
            role: m.role === "user" ? "user" : "assistant",
            content: m.content,
          })),
        );
        setReviewing(true);
      } else {
        setSolution("");
        setChatMessages([]);
        setReviewing(false);
      }
    } else if (seededFromStateRef.current) {
      solveRequestRef.current += 1;
      chatRequestRef.current += 1;
      solveAbortRef.current?.abort();
      solveAbortRef.current = null;
      chatAbortRef.current?.abort();
      chatAbortRef.current = null;
      seededFromStateRef.current = false;
      setReviewing(false);
      setProblemCollapsed(false);
      setSessionId(null);
      setSolving(false);
      setSolveProgress("");
      setChatLoading(false);
      setChatProgress("");
      setSolution("");
      setChatMessages([]);
      setSolveError(null);
      setShowSave(false);
      setChatInput("");
      setSourceUrl("");
      setLanguage("python");
      const draft = readDraft<string>(userDraftKey(userIdRef.current, "algo:draft:problem"));
      setProblemText(draft || "");
    }
  }, [location.state]);

  // Auto-scroll chat
  useEffect(() => {
    scrollToElement(chatEndRef.current);
  }, [chatMessages, solution]);

  // Draft persistence — backup the unsubmitted problem description. Disabled
  // once a session starts (problem submitted) or in read-only review mode.
  const { clear: clearProblemDraft } = useDraftPersist({
    key: !sessionId && !reviewing ? userDraftKey(user?.id, "algo:draft:problem") : null,
    value: problemText,
    onRestore: (restored) => setProblemText((cur) => cur || restored),
    isEmpty: (text) => !text.trim(),
  });

  const handleSolve = async () => {
    if (!problemText.trim() || solving) return;
    const trimmedUrl = sourceUrl.trim();
    if (trimmedUrl && !safeHttpUrl(trimmedUrl)) {
      toast.error("题目链接仅支持 http:// 或 https:// 开头的有效网址");
      return;
    }
    setSolving(true);
    setSolveProgress("");
    setSolveError(null);
    setChatLoading(false);
    setChatProgress("");
    setSolution("");
    setChatMessages([]);
    setSessionId(null);
    setReviewing(false);
    chatAbortRef.current?.abort();
    solveAbortRef.current?.abort();
    const controller = new AbortController();
    solveAbortRef.current = controller;
    const requestId = ++solveRequestRef.current;
    try {
      const data = await solveAlgorithm(problemText.trim(), language, sourceUrl.trim(), {
        onProgress: (msg) => { if (mountedRef.current && solveRequestRef.current === requestId) setSolveProgress(msg); },
        onContent: (delta) => { if (mountedRef.current && solveRequestRef.current === requestId) setSolution((prev) => prev + delta); },
      }, controller.signal);
      if (!mountedRef.current || controller.signal.aborted || solveRequestRef.current !== requestId) return;
      setSessionId(data.session_id);
      setSolution(data.solution);
      clearProblemDraft(); // Problem committed — clear draft
    } catch (e) {
      if (controller.signal.aborted || !mountedRef.current || solveRequestRef.current !== requestId) return;
      const errMsg = e instanceof Error && e.message ? e.message : "解题请求失败，请检查模型配置或稍后重试。";
      console.error("解题失败:", e);
      setSolution("");
      setSolveError(errMsg);
      toast.error(errMsg);
    } finally {
      if (solveAbortRef.current === controller) {
        solveAbortRef.current = null;
        if (mountedRef.current && solveRequestRef.current === requestId) setSolving(false);
      }
    }
  };

  const handleChat = async () => {
    if (!chatInput.trim() || !sessionId || chatLoading || solving) return;
    const userMsg = chatInput.trim();
    setChatInput("");
    // 预置一个空的 assistant 气泡，随 content 增量逐字填充（真流式）
    setChatMessages((prev) => [...prev, { role: "user", content: userMsg }, { role: "assistant", content: "" }]);
    setChatLoading(true);
    setChatProgress("");
    const appendToLast = (delta: string) =>
      setChatMessages((prev) => {
        const next = [...prev];
        const last = next[next.length - 1];
        if (last && last.role === "assistant") next[next.length - 1] = { ...last, content: last.content + delta };
        return next;
      });
    solveAbortRef.current?.abort();
    chatAbortRef.current?.abort();
    const controller = new AbortController();
    chatAbortRef.current = controller;
    const requestId = ++chatRequestRef.current;
    try {
      const data = await chatAlgorithm(sessionId, userMsg, {
        onProgress: (msg) => { if (mountedRef.current && chatRequestRef.current === requestId) setChatProgress(msg); },
        onContent: (delta) => { if (mountedRef.current && chatRequestRef.current === requestId) appendToLast(delta); },
      }, controller.signal);
      if (!mountedRef.current || controller.signal.aborted || chatRequestRef.current !== requestId) return;
      // 用 complete 事件的完整文本兜底校正（防止逐字增量在边界丢字）
      setChatMessages((prev) => {
        const next = [...prev];
        const last = next[next.length - 1];
        if (last && last.role === "assistant") next[next.length - 1] = { role: "assistant", content: data.message };
        return next;
      });
    } catch (e) {
      if (controller.signal.aborted || !mountedRef.current || chatRequestRef.current !== requestId) return;
      const errMsg = e instanceof Error && e.message ? e.message : "请求失败，请重试。";
      console.error("对话失败:", e);
      toast.error(errMsg);
      setChatMessages((prev) => {
        const next = [...prev];
        const last = next[next.length - 1];
        if (last && last.role === "assistant" && !last.content.trim()) {
          next[next.length - 1] = { role: "assistant", content: errMsg };
        }
        return next;
      });
    } finally {
      if (chatAbortRef.current === controller) {
        chatAbortRef.current = null;
        if (mountedRef.current && chatRequestRef.current === requestId) setChatLoading(false);
      }
    }
  };

  const handleSave = async () => {
    if (!saveTitle.trim() || !sessionId || saving || savingRef.current || chatLoading) return;
    savingRef.current = true;
    setSaving(true);
    try {
      const tags = saveTags.split(/[,，\s]+/).filter(Boolean);
      await saveAlgorithmCard(sessionId, saveTitle.trim(), saveDifficulty, tags, saveNote.trim());
      setShowSave(false);
      toast.success("已保存到算法收藏");
      navigate("/algorithm/collection");
    } catch (e: unknown) {
      if (e instanceof ApiError && e.status === 404) {
        toast.error("保存失败：当前解题会话已过期，请重新解题后再保存");
      } else {
        toast.error("保存失败: " + (e instanceof Error ? e.message : "请稍后重试"));
      }
    } finally {
      savingRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  };

  const handleReset = () => {
    solveRequestRef.current += 1;
    chatRequestRef.current += 1;
    solveAbortRef.current?.abort();
    solveAbortRef.current = null;
    chatAbortRef.current?.abort();
    chatAbortRef.current = null;
    seededFromStateRef.current = false;
    setSolving(false);
    setSolveProgress("");
    setSolveError(null);
    setChatLoading(false);
    setChatProgress("");
    setProblemText("");
    setSourceUrl("");
    setSolution("");
    setChatMessages([]);
    setSessionId(null);
    setChatInput("");
    setShowSave(false);
    setReviewing(false);
    setProblemCollapsed(false);
    clearProblemDraft();
  };

  const isProblemCollapsed = problemCollapsed && Boolean(solution || reviewing);

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-3.5 py-4 pb-[max(2.5rem,calc(env(safe-area-inset-bottom,0px)+1.5rem))] md:px-6 md:py-10 max-w-4xl mx-auto w-full">
      {/* Header */}
      <div className="mb-4 md:mb-8 animate-fade-in">
        <div className="sig-kicker mb-2">// 算法解题 / ALGORITHM</div>
        <div className="flex items-center justify-between gap-2 flex-wrap mb-1">
          <div className="flex items-center gap-2">
            <Code2 size={20} className="text-[color:var(--sig-accent)] shrink-0" />
            <h1 className="sig-display text-2xl md:text-[28px]">算法竞技场<span className="sig-accent-c">.</span></h1>
          </div>
          <Button variant="outline" size="sm" className="shrink-0" onClick={() => navigate("/algorithm/collection")}>
            <Library size={14} /> 算法收藏
          </Button>
        </div>
        <p className="text-sm text-dim">粘贴算法题目，AI 帮你分析解答，支持多轮对话修改</p>
      </div>

      {/* Input Section */}
      <Card className="mb-6 animate-fade-in">
        <CardContent className="p-4 md:p-5 space-y-3">
          {(solution || reviewing) && (
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0 flex-1 truncate text-xs font-medium text-dim">
                {isProblemCollapsed
                  ? problemText.trim().split("\n")[0] || "算法题目描述"
                  : "题目描述与参数"}
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                {isProblemCollapsed && (sessionId || reviewing) && (
                  <Button variant="ghost" size="sm" onClick={handleReset} className="h-7 px-2 text-xs text-dim">
                    <X size={13} /> 重新开始
                  </Button>
                )}
                <button
                  type="button"
                  aria-expanded={!isProblemCollapsed}
                  onClick={() => setProblemCollapsed((v) => !v)}
                  className="inline-flex min-h-[28px] items-center gap-1 rounded px-2 py-1 text-xs text-dim hover:bg-secondary hover:text-text transition-colors cursor-pointer"
                >
                  {isProblemCollapsed ? (
                    <>
                      展开题目 <ChevronDown size={13} />
                    </>
                  ) : (
                    <>
                      收起题目 <ChevronUp size={13} />
                    </>
                  )}
                </button>
              </div>
            </div>
          )}
          {!isProblemCollapsed && (
            <>
              <Textarea
                id="algorithm-problem"
                aria-label="算法题目描述"
                placeholder="在这里粘贴算法题目描述..."
                className="min-h-[128px] sm:min-h-[160px] text-base sm:text-sm leading-relaxed resize-y"
                value={problemText}
                onChange={(e) => setProblemText(e.target.value)}
                disabled={solving}
              />
              <div className="flex flex-wrap items-center gap-2 sm:flex-nowrap sm:gap-3">
                <Input
                  id="algorithm-source-url"
                  type="url"
                  aria-label="题目链接"
                  placeholder="题目链接 (可选，http:// 或 https://)"
                  className="basis-full sm:basis-auto sm:flex-1 sm:min-w-0 h-10 sm:h-9 text-base sm:text-sm"
                  value={sourceUrl}
                  onChange={(e) => setSourceUrl(e.target.value)}
                  disabled={solving}
                />
                <select
                  id="algorithm-language"
                  aria-label="编程语言"
                  className="h-10 sm:h-9 flex-1 min-w-[110px] sm:flex-none sm:w-40 shrink-0 rounded border bg-transparent px-3 text-base sm:text-sm transition-colors focus:outline-none focus:border-[color:var(--sig-accent)]"
                  style={{ borderColor: "var(--sig-line-2)", color: "var(--sig-fg)" }}
                  value={language}
                  onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setLanguage(e.target.value)}
                  disabled={solving}
                >
                  {LANGUAGES.map((l) => (
                    <option key={l.value} value={l.value}>{l.label}</option>
                  ))}
                </select>
                <Button onClick={handleSolve} disabled={!problemText.trim() || solving} className="flex-1 min-w-[110px] sm:flex-none sm:w-auto shrink-0 h-10 sm:h-9 whitespace-nowrap">
                  {solving ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
                  {solving ? "解题中..." : "开始解题"}
                </Button>
                {(sessionId || reviewing) && (
                  <Button variant="ghost" size="sm" onClick={handleReset} className="ml-auto sm:ml-0 shrink-0">
                    <X size={14} /> 重新开始
                  </Button>
                )}
              </div>
            </>
          )}
        </CardContent>
      </Card>

      {solveError && !solving && (
        <div
          role="alert"
          className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-[6px] border border-red/30 bg-red/8 px-4 py-3 text-sm text-red animate-fade-in"
        >
          <div className="flex items-start gap-2 min-w-0 flex-1">
            <AlertTriangle size={16} className="shrink-0 mt-0.5" />
            <span className="break-words">{solveError}</span>
          </div>
          <Button
            variant="outline"
            size="sm"
            className="shrink-0 gap-1.5"
            disabled={!problemText.trim()}
            onClick={() => void handleSolve()}
          >
            <RefreshCw size={13} /> 重试解题
          </Button>
        </div>
      )}

      {/* Solution Display */}
      {(solution || solving || reviewing) && (
        <div className="animate-fade-in">
          {/* Solution Header */}
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-lg font-semibold">AI 解答</h2>
              <Badge variant="secondary">{LANGUAGES.find((l) => l.value === language)?.label}</Badge>
              {reviewing && <Badge variant="outline">复习模式 · 收藏记录</Badge>}
            </div>
            {sessionId && !solving && (
              <Button
                size="sm"
                disabled={chatLoading || saving}
                onClick={() => {
                  setShowSave(true);
                  const firstLine = problemText.split("\n")[0].slice(0, 60);
                  setSaveTitle(firstLine);
                }}
              >
                <Save size={14} /> 保存到收藏
              </Button>
            )}
          </div>

          {/* Solution Content */}
          {solving && !solution ? (
            <Card>
              <CardContent className="p-6 flex items-center justify-center gap-3 text-dim">
                <Loader2 size={20} className="animate-spin" />
                <span>{solveProgress || "AI 正在分析题目并生成解答..."}</span>
              </CardContent>
            </Card>
          ) : (
            <Card className="mb-6">
              <CardContent className="p-4 md:p-5">
                <div className="md-content text-[15px] leading-[1.8]">
                  <Markdown>{solution}</Markdown>
                  {solving && <span className="inline-block w-1.5 h-4 align-text-bottom bg-current opacity-50 animate-pulse" />}
                </div>
              </CardContent>
            </Card>
          )}

          {/* Chat Messages */}
          {chatMessages.length > 0 && (
            <div className="space-y-4 mb-6">
              {chatMessages.map((msg, i) => (
                <ChatBubble key={i} role={msg.role} content={msg.content} />
              ))}
              {chatLoading && (chatMessages[chatMessages.length - 1]?.content ?? "") === "" && (
                <div className="flex items-center gap-2 text-dim text-sm">
                  <Loader2 size={14} className="animate-spin" />
                  <span>{chatProgress || "AI 正在思考..."}</span>
                </div>
              )}
              <div ref={chatEndRef} />
            </div>
          )}

          {/* Chat Input */}
          {sessionId && !solving && (
            <div className="flex items-center gap-2">
              <Input
                id="algorithm-follow-up"
                aria-label="追问或修改要求"
                placeholder="追问或要求修改解答..."
                className="flex-1 h-11 sm:h-10 text-base sm:text-sm"
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && void handleChat()}
                disabled={chatLoading}
              />
              <Button onClick={handleChat} disabled={!chatInput.trim() || chatLoading} size="icon" className="h-11 w-11 sm:h-10 sm:w-10 shrink-0" aria-label="发送追问">
                <Send size={16} />
              </Button>
            </div>
          )}
        </div>
      )}

      {/* Save Dialog */}
      {showSave && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 overflow-y-auto"
          style={{ background: "var(--sig-overlay)" }}
          onClick={() => { if (!saving) setShowSave(false); }}
        >
          <Card
            role="dialog"
            aria-modal="true"
            aria-label="保存到算法收藏"
            className="w-full max-w-md max-h-[calc(100dvh-2rem)] overflow-y-auto animate-fade-in"
            onClick={(e) => e.stopPropagation()}
          >
            <CardContent className="p-5 space-y-4">
              <div className="flex items-center justify-between">
                <h3 className="text-lg font-semibold">保存到算法收藏</h3>
                <Button variant="ghost" size="icon" className="h-8 w-8" onClick={() => setShowSave(false)} disabled={saving} aria-label="关闭保存对话框">
                  <X size={16} />
                </Button>
              </div>
              <div className="space-y-3">
                <div>
                  <label htmlFor="algorithm-save-title" className="text-sm font-medium text-dim mb-1 block">标题</label>
                  <Input
                    id="algorithm-save-title"
                    className="text-base sm:text-sm"
                    value={saveTitle}
                    onChange={(e) => setSaveTitle(e.target.value)}
                    placeholder="例: 两数之和"
                    autoFocus
                  />
                </div>
                <div>
                  <label htmlFor="algorithm-save-difficulty" className="text-sm font-medium text-dim mb-1 block">难度</label>
                  <select
                    id="algorithm-save-difficulty"
                    className="sig-field w-full px-3 py-2 text-base sm:text-sm"
                    value={saveDifficulty}
                    onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setSaveDifficulty(e.target.value)}
                  >
                    <option value="">未指定</option>
                    <option value="easy">简单 Easy</option>
                    <option value="medium">中等 Medium</option>
                    <option value="hard">困难 Hard</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="algorithm-save-tags" className="text-sm font-medium text-dim mb-1 block">标签 (逗号分隔)</label>
                  <Input
                    id="algorithm-save-tags"
                    className="text-base sm:text-sm"
                    value={saveTags}
                    onChange={(e) => setSaveTags(e.target.value)}
                    placeholder="例: 数组, 哈希表, 双指针"
                  />
                </div>
                <div>
                  <label htmlFor="algorithm-save-note" className="text-sm font-medium text-dim mb-1 block">笔记 (可选)</label>
                  <Textarea
                    id="algorithm-save-note"
                    value={saveNote}
                    onChange={(e) => setSaveNote(e.target.value)}
                    placeholder="你的理解和心得..."
                    className="min-h-[80px] text-base sm:text-sm"
                  />
                </div>
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="outline" onClick={() => setShowSave(false)} disabled={saving}>取消</Button>
                <Button onClick={handleSave} disabled={!saveTitle.trim() || saving}>
                  {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
                  {saving ? "保存中..." : "保存"}
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
