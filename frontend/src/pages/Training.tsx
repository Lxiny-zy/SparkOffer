import React, { useState, useEffect, useRef, useCallback } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { FileText, ArrowRight, ArrowUpRight, Target, Zap, BriefcaseBusiness, CheckCircle2, Brain, AlertCircle } from "lucide-react";
import { toast } from "sonner";
import TopicCard from "../components/TopicCard";
import { ApiError } from "../api/client";
import { getTopics, getProfile, getDueReviews, getKnowledgeOverview, startInterview, startInterviewStream, getResumeStatus, uploadResume } from "../api/interview";
import { cn } from "@/lib/utils";
import { formatQuestionLabel } from "@/lib/question";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { PipelineTimeline, applyStageEvent, type PipelineStages } from "@/components/PipelineTimeline";
import { RAGMetricsPanel } from "@/components/RAGMetricsPanel";
import type { Question, TopicInfo, Profile, DueReview } from "../types/api";
import { mergeQuestion, type QuestionQuality } from "../types/generation";
import { QuestionQualityNotice } from "../components/QuestionQualityNotice";
import { useAuth } from "../contexts/AuthContext";

interface ModeCard {
  mode: string;
  icon: React.ComponentType<any>;
  title: string;
  desc: string;
  tag: string;
  href?: string;
}

const MODE_CARDS: ModeCard[] = [
  {
    mode: "resume",
    icon: FileText,
    title: "模拟面试",
    desc: "AI 读取你的简历，模拟真实面试官。从自我介绍到项目深挖，完整走一遍面试流程。",
    tag: "沉浸体验",
  },
  {
    mode: "topic_drill",
    icon: Target,
    title: "专项训练",
    desc: "选一个领域集中训练，AI 根据你的回答动态调整难度，精准定位薄弱点。",
    tag: "精准打击",
  },
  {
    mode: "job_prep",
    icon: BriefcaseBusiness,
    title: "岗位训练",
    desc: "贴入岗位 JD，AI 拆解岗位重点，结合简历生成高概率问题和岗位匹配复盘。",
    tag: "定向突破",
    href: "/job-prep",
  },
  {
    mode: "knowledge_training",
    icon: Brain,
    title: "知识复习",
    desc: "AI 把知识库拆成记忆卡片，正反翻面强化记忆，三档深度循序渐进，配合 SM-2 到期复习。",
    tag: "记忆强化",
    href: "/knowledge-training",
  },
];

const MAX_RESUME_SIZE_BYTES = 30 * 1024 * 1024;
const START_REQUEST_STORAGE_PREFIX = "training:start-request:v1:";

interface PendingStartRequest {
  signature: string;
  requestKey: string;
}

function readPendingStartRequest(storageKey: string | null): PendingStartRequest | null {
  if (!storageKey) return null;
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    if (parsed && typeof parsed === "object") {
      const record = parsed as Partial<PendingStartRequest>;
      if (typeof record.signature === "string" && typeof record.requestKey === "string") return record as PendingStartRequest;
    }
  } catch { /* sessionStorage may be unavailable */ }
  return null;
}

function writePendingStartRequest(storageKey: string | null, value: PendingStartRequest | null) {
  if (!storageKey) return;
  try {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
    else sessionStorage.removeItem(storageKey);
  } catch { /* continue with the in-memory key when storage is unavailable */ }
}

function isTerminalStartError(err: unknown): boolean {
  if (err instanceof ApiError && [400, 404, 409, 422].includes(err.status)) return true;
  const msg = err instanceof Error ? err.message : String(err ?? "");
  return msg.includes("已删除");
}

type TopicIndexState = "ready" | "building" | "queued" | "failed";

interface TopicReadinessInfo {
  index_state?: TopicIndexState;
  queue_position?: number | null;
}

const INDEX_STATE_META: Record<TopicIndexState, { label: string; className: string }> = {
  ready: {
    label: "可检索",
    className: "border-green/35 bg-green/10 text-green",
  },
  building: {
    label: "准备中",
    className: "border-primary/35 bg-primary/10 text-primary",
  },
  queued: {
    label: "排队中",
    className: "border-orange/35 bg-orange/10 text-orange",
  },
  failed: {
    label: "失败",
    className: "border-red/35 bg-red/10 text-red",
  },
};

export default function Training() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [searchParams] = useSearchParams();
  const [mode, setMode] = useState<string | null>(() => searchParams.get("mode") || "topic_drill");
  const [topics, setTopics] = useState<Record<string, TopicInfo>>({});
  const [topicReadiness, setTopicReadiness] = useState<Record<string, TopicReadinessInfo>>({});
  const [questionCount, setQuestionCount] = useState(10);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [dueReviews, setDueReviews] = useState<DueReview[]>([]);
  const [selectedTopic, setSelectedTopic] = useState<string | null>(() => searchParams.get("topic"));
  const [loading, setLoading] = useState(false);
  const [startProgress, setStartProgress] = useState("");
  const [resumeFile, setResumeFile] = useState<{ filename: string; size: number } | null>(null);
  const [uploading, setUploading] = useState(false);
  const [pageLoading, setPageLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [streamingQuestions, setStreamingQuestions] = useState<Question[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [pipelineStages, setPipelineStages] = useState<PipelineStages>({});
  const [runId, setRunId] = useState<string | null>(null);
  const [readyToStart, setReadyToStart] = useState<{
    session_id: string;
    mode: string;
    topic: string;
    questions: Question[];
    quality?: QuestionQuality;
  } | null>(null);
  const streamedQuestionsRef = useRef<Question[]>([]);
  const pipelineStagesRef = useRef<PipelineStages>({});
  // Generation counter + abort handle for the question / start stream. resetStreaming
  // bumps the generation so callbacks from a superseded stream are ignored,
  // and aborts the fetch so the old SSE connection is actually released.
  const streamGenRef = useRef(0);
  const streamAbortRef = useRef<AbortController | null>(null);
  const startingRef = useRef(false);
  const startRequestRef = useRef<PendingStartRequest | null>(null);
  const startRequestStorageKey = user?.id ? `${START_REQUEST_STORAGE_PREFIX}${user.id}` : null;

  const getStartRequest = (signature: string): PendingStartRequest => {
    const saved = startRequestRef.current?.signature === signature
      ? startRequestRef.current
      : readPendingStartRequest(startRequestStorageKey);
    const next = saved?.signature === signature
      ? saved
      : { signature, requestKey: crypto.randomUUID() };
    startRequestRef.current = next;
    writePendingStartRequest(startRequestStorageKey, next);
    return next;
  };

  const clearStartRequest = (request: PendingStartRequest) => {
    if (startRequestRef.current?.requestKey === request.requestKey) startRequestRef.current = null;
    if (readPendingStartRequest(startRequestStorageKey)?.requestKey === request.requestKey) {
      writePendingStartRequest(startRequestStorageKey, null);
    }
  };

  useEffect(() => {
    if (!startRequestStorageKey) return;
    startRequestRef.current = readPendingStartRequest(startRequestStorageKey);
  }, [startRequestStorageKey]);
  const resumeInputRef = useRef<HTMLInputElement>(null);
  const warnedDeepLinkTopicRef = useRef<string | null>(null);
  const modeRef = useRef(mode);
  modeRef.current = mode;
  const prevUrlModeRef = useRef<string>(searchParams.get("mode") || "topic_drill");
  const prevUrlTopicRef = useRef<string | null>(searchParams.get("topic"));

  const resetStreaming = useCallback(() => {
    streamGenRef.current += 1;
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    startingRef.current = false;
    setIsStreaming(false);
    setLoading(false);
    setStartProgress("");
    setRunId(null);
    setReadyToStart(null);
    setPipelineStages({});
    setStreamingQuestions([]);
    pipelineStagesRef.current = {};
    streamedQuestionsRef.current = [];
  }, []);

  // Abort any in-flight question stream on unmount. Bump the generation too so
  // the abort doesn't surface as a "启动失败" toast from the catch block.
  useEffect(() => () => {
    startingRef.current = false;
    streamGenRef.current += 1;
    streamAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    const requestedMode = searchParams.get("mode");
    const urlTopic = searchParams.get("topic");
    if (requestedMode === "job_prep") {
      prevUrlModeRef.current = "job_prep";
      prevUrlTopicRef.current = urlTopic;
      resetStreaming();
      navigate("/job-prep", { replace: true });
      return;
    }
    if (requestedMode === "knowledge_training") {
      prevUrlModeRef.current = "knowledge_training";
      prevUrlTopicRef.current = urlTopic;
      resetStreaming();
      navigate("/knowledge-training", { replace: true });
      return;
    }
    const nextMode = requestedMode === "resume" ? "resume" : "topic_drill";
    const modeChanged =
      nextMode !== modeRef.current || nextMode !== prevUrlModeRef.current;
    const topicChanged = urlTopic !== prevUrlTopicRef.current;
    prevUrlModeRef.current = nextMode;
    prevUrlTopicRef.current = urlTopic;
    if (modeChanged || topicChanged) {
      resetStreaming();
    }
    if (nextMode !== modeRef.current) {
      setMode(nextMode);
    }
  }, [navigate, searchParams, resetStreaming]);

  useEffect(() => {
    let active = true;
    const deepLinkedTopic = searchParams.get("topic");
    Promise.all([getTopics(), getResumeStatus()]).then(([t, s]) => {
      if (!active) return;
      setTopics(t);
      const allKeys = Object.keys(t || {});
      const firstEnabled = allKeys.find((k) => t[k]?.enabled !== false) ?? null;
      if (deepLinkedTopic && warnedDeepLinkTopicRef.current !== deepLinkedTopic) {
        const linkedInfo = t?.[deepLinkedTopic];
        if (linkedInfo && linkedInfo.enabled === false) {
          warnedDeepLinkTopicRef.current = deepLinkedTopic;
          const fallbackLabel = (firstEnabled && t[firstEnabled]?.name) || firstEnabled || "可用领域";
          toast.warning(`领域「${linkedInfo.name || deepLinkedTopic}」未启用参与训练，已切换至「${fallbackLabel}」`);
        } else if (!linkedInfo && allKeys.length > 0) {
          warnedDeepLinkTopicRef.current = deepLinkedTopic;
          toast.warning(`未找到训练领域「${deepLinkedTopic}」，已自动切换可用领域`);
        }
      }
      setSelectedTopic((prev) => {
        if (deepLinkedTopic && t[deepLinkedTopic] && t[deepLinkedTopic].enabled !== false) {
          return deepLinkedTopic;
        }
        if (prev && t[prev] && t[prev].enabled !== false) return prev;
        return firstEnabled;
      });
      if (s.has_resume) setResumeFile({ filename: s.filename, size: s.size });
    }).catch((error: Error) => {
      if (active) setLoadError(error.message);
    }).finally(() => { if (active) setPageLoading(false); });
    Promise.allSettled([getProfile(), getDueReviews(), getKnowledgeOverview()]).then(([profileResult, dueResult, overviewResult]) => {
      if (!active) return;
      if (profileResult.status === "fulfilled") setProfile(profileResult.value);
      if (dueResult.status === "fulfilled") setDueReviews(Array.isArray(dueResult.value) ? dueResult.value : []);
      if (overviewResult.status === "fulfilled" && overviewResult.value?.topics) {
        const nextReadiness: Record<string, TopicReadinessInfo> = {};
        for (const [k, item] of Object.entries(overviewResult.value.topics as Record<string, any>)) {
          if (item && typeof item === "object" && item.index_state) {
            nextReadiness[k] = {
              index_state: item.index_state as TopicIndexState,
              queue_position: item.queue_position ?? null,
            };
          }
        }
        setTopicReadiness(nextReadiness);
      }
    });
    return () => { active = false; };
  }, [searchParams]);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (uploading || loading || startingRef.current) {
      e.target.value = "";
      return;
    }
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      toast.error("仅支持上传 PDF 格式简历");
      e.target.value = "";
      return;
    }
    if (file.size > MAX_RESUME_SIZE_BYTES) {
      toast.error("简历文件不能超过 30MB");
      e.target.value = "";
      return;
    }
    setUploading(true);
    try {
      const data = await uploadResume(file);
      setResumeFile({ filename: data.filename, size: data.size });
      toast.success("简历上传成功");
    } catch (err: any) {
      toast.error("上传失败: " + err.message);
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  };

  const handleStart = async () => {
    if (!mode || startingRef.current || uploading) return;
    if (mode === "job_prep") { navigate("/job-prep"); return; }
    if (mode === "knowledge_training") { navigate("/knowledge-training"); return; }
    if (mode === "topic_drill" && !selectedTopic) return;
    if (mode === "resume" && !resumeFile) return;

    if (mode === "topic_drill") {
      startingRef.current = true;
      setLoading(true);
      setIsStreaming(true);
      setRunId(null);
      streamedQuestionsRef.current = [];
      setStreamingQuestions([]);
      setPipelineStages({});
      pipelineStagesRef.current = {};
      // Tag this stream with a generation; any callback from a stream that has
      // been superseded (mode/topic switch, unmount) is dropped.
      const gen = ++streamGenRef.current;
      const startRequest = getStartRequest(JSON.stringify({ mode, topic: selectedTopic, questionCount,
        weak_point_id: selectedTopic === searchParams.get("topic") ? searchParams.get("weak_point_id") : null }));
      streamAbortRef.current?.abort();
      const controller = new AbortController();
      streamAbortRef.current = controller;
      const isCurrent = () => streamGenRef.current === gen;
      try {
        await startInterviewStream(mode, selectedTopic, {
          onRun: id => { if (isCurrent()) setRunId(id); },
          onSnapshot: snapshot => {
            if (!isCurrent()) return;
            streamedQuestionsRef.current = snapshot.questions || [];
            setStreamingQuestions(streamedQuestionsRef.current);
            const stages = Object.values(snapshot.stages || {}).reduce(applyStageEvent, {} as PipelineStages);
            pipelineStagesRef.current = stages;
            setPipelineStages(stages);
          },
          onQuestion: (q: Question) => {
            if (!isCurrent()) return;
            streamedQuestionsRef.current = mergeQuestion(streamedQuestionsRef.current, q);
            setStreamingQuestions((prev) => mergeQuestion(prev, q));
          },
          onQuestionUpdate: (q: Question) => {
            if (!isCurrent()) return;
            // Validator repair / difficulty calibration replaces by id rather
            // than appends. Without this branch the user would see duplicate
            // cards (one repaired, one original).
            const updateById = (list: Question[]) => mergeQuestion(list, q);
            streamedQuestionsRef.current = updateById(streamedQuestionsRef.current);
            setStreamingQuestions((prev) => updateById(prev));
          },
          onStage: (evt) => {
            if (!isCurrent()) return;
            setPipelineStages((prev) => {
              const next = applyStageEvent(prev, evt);
              pipelineStagesRef.current = next;
              return next;
            });
          },
          onDone: (event: any) => {
            if (!isCurrent()) return;
            startingRef.current = false;
            clearStartRequest(startRequest);
            setIsStreaming(false);
            setLoading(false);
            // Stash the timing breakdown so the Interview page (or future
            // analytics) can read the last run without re-fetching.
            try {
              sessionStorage.setItem(
                `drill:lastPipeline:${event.session_id}`,
                JSON.stringify({
                  topic: event.topic,
                  stages: pipelineStagesRef.current,
                  finishedAt: Date.now(),
                }),
              );
            } catch {
              // sessionStorage may be unavailable in private mode — ignore.
            }
            setReadyToStart({
              session_id: event.session_id,
              mode: event.mode,
              topic: event.topic,
              questions: event.questions ?? streamedQuestionsRef.current,
              quality: event.quality,
            });
          },
          onError: (msg: string) => {
            if (!isCurrent()) return;
            startingRef.current = false;
            if (msg.includes("已删除")) clearStartRequest(startRequest);
            setIsStreaming(false);
            setLoading(false);
            setRunId(null);
            setReadyToStart(null);
            toast.error("出题失败: " + msg);
          },
        }, controller.signal, questionCount, selectedTopic === searchParams.get("topic") && searchParams.get("weak_point_id") ? { weak_point_id: searchParams.get("weak_point_id")! } : undefined, startRequest.requestKey);
      } catch (err: any) {
        // A superseded / aborted stream is not a user-facing failure.
        if (!isCurrent() || err?.name === "AbortError") return;
        if (isTerminalStartError(err)) clearStartRequest(startRequest);
        setRunId(null);
        if (err?.handled) return;
        startingRef.current = false;
        setIsStreaming(false);
        setLoading(false);
        toast.error("启动失败: " + err.message);
      } finally {
        if (streamAbortRef.current === controller) streamAbortRef.current = null;
        if (isCurrent()) startingRef.current = false;
      }
      return;
    }

    startingRef.current = true;
    setLoading(true);
    setStartProgress("");
    setRunId(null);
    const gen = ++streamGenRef.current;
    const startRequest = getStartRequest(JSON.stringify({
      mode,
      topic: selectedTopic,
      ...(mode === "resume"
        ? { resume: resumeFile ? { filename: resumeFile.filename, size: resumeFile.size } : null }
        : {}),
    }));
    streamAbortRef.current?.abort();
    const controller = new AbortController();
    streamAbortRef.current = controller;
    const isCurrent = () => streamGenRef.current === gen;
    try {
      const data = await startInterview(mode, selectedTopic, {
        onRun: (id) => {
          if (isCurrent()) setRunId(id);
        },
        onProgress: (msg) => {
          if (isCurrent()) setStartProgress(msg);
        },
      }, undefined, controller.signal, startRequest.requestKey);
      if (!isCurrent()) return;
      clearStartRequest(startRequest);
      navigate(`/interview/${data.session_id}`, { state: data });
    } catch (err: any) {
      if (!isCurrent() || err?.name === "AbortError") return;
      if (isTerminalStartError(err)) clearStartRequest(startRequest);
      setRunId(null);
      toast.error("启动失败: " + err.message);
    } finally {
      if (streamAbortRef.current === controller) streamAbortRef.current = null;
      if (isCurrent()) {
        startingRef.current = false;
        setLoading(false);
      }
    }
  };

  const canStart = (mode === "resume" && resumeFile) || (mode === "topic_drill" && selectedTopic) || mode === "job_prep" || mode === "knowledge_training";
  const activeModeCard = MODE_CARDS.find((card) => card.mode === mode);

  return (
    <div className="sig-page training-page flex-1 overflow-y-auto min-h-0 px-4 pt-4 pb-24 md:px-8 md:py-6">
      <div className="mx-auto w-full max-w-[820px] flex flex-col items-center">
        <header className="w-full mb-4 md:mb-6 flex items-center justify-between gap-4">
          <h1 className="text-2xl font-semibold">训练</h1>
          <Button variant="ghost" onClick={() => navigate("/workspace")}>返回今日任务</Button>
        </header>
        <div className="training-modes w-full" role="group" aria-label="训练模式">
          {MODE_CARDS.map((card) => {
            const Icon = card.icon;
            return (
              <button
                key={card.mode}
                type="button"
                aria-pressed={card.href ? undefined : mode === card.mode}
                onClick={() => {
                  if (card.href) {
                    resetStreaming();
                    navigate(card.href);
                    return;
                  }
                  if (mode !== card.mode) resetStreaming();
                  setMode(card.mode);
                  if (card.mode !== "topic_drill") setSelectedTopic(null);
                }}
              >
                <Icon size={17} />
                <span>{card.title}</span>
                {card.href && <ArrowUpRight size={13} className="opacity-55" aria-hidden="true" />}
              </button>
            );
          })}
        </div>
        {activeModeCard && (
          <div className="w-full mb-4 md:mb-6 px-3.5 py-2.5 border-b border-[color:var(--sig-line)] bg-[color:var(--sig-surface)]/60 flex items-baseline gap-3">
            <span className="sig-badge sig-badge-accent shrink-0">{activeModeCard.tag}</span>
            <p className="text-xs md:text-[13px] text-dim leading-relaxed">{activeModeCard.desc}</p>
          </div>
        )}
        {selectedTopic === searchParams.get("topic") && searchParams.get("weak_point_id") && <p className="w-full text-sm text-primary mb-4">定向复练：围绕所选重点练习，完成后可查看两次回答。</p>}
        {pageLoading && (
          <div role="status" className="w-full mb-6">
            <span className="sr-only">正在加载训练资料...</span>
            <div className="grid grid-cols-2 md:grid-cols-[repeat(auto-fill,minmax(220px,1fr))] gap-2.5 md:gap-3">
              {Array.from({ length: 6 }).map((_, idx) => (
                <div key={idx} className="sig-card p-4 space-y-3">
                  <div className="flex items-start justify-between">
                    <Skeleton className="w-9 h-9" />
                    <Skeleton className="w-12 h-5" />
                  </div>
                  <div className="space-y-2">
                    <Skeleton className="h-4 w-28" />
                    <Skeleton className="h-[3px] w-full" />
                  </div>
                  <Skeleton className="h-3 w-20" />
                </div>
              ))}
            </div>
          </div>
        )}
        {loadError && <div role="alert" className="workspace-error w-full mb-4"><AlertCircle size={16} />{loadError}</div>}
        {runId && !readyToStart && <div className="w-full mb-4 text-xs text-dim flex flex-wrap items-center justify-between gap-3"><span>训练已登记，离开页面后仍会继续准备。</span><Button size="sm" variant="outline" className="min-h-9 md:min-h-8" onClick={() => navigate("/workspace")}>去工作台查看结果</Button></div>}
      {/* Resume upload */}
      {!pageLoading && mode === "resume" && (
        <div className="w-full mb-8 animate-fade-in">
          {resumeFile ? (
            <Card>
              <CardContent className="p-4 md:p-5 flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5 text-sm text-text min-w-0">
                  <div className="w-9 h-9 rounded-lg bg-primary/10 flex items-center justify-center shrink-0">
                    <FileText size={18} className="text-primary" />
                  </div>
                  <div className="min-w-0">
                    <div className="font-medium truncate">{resumeFile.filename}</div>
                    <div className="text-xs text-dim">{(resumeFile.size / 1024).toFixed(0)} KB · 支持文字版 PDF（最大 30MB）</div>
                  </div>
                </div>
                <input
                  ref={resumeInputRef}
                  type="file"
                  accept=".pdf,application/pdf"
                  className="hidden"
                  onChange={handleUpload}
                  disabled={uploading || loading}
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="shrink-0"
                  disabled={uploading || loading}
                  onClick={() => resumeInputRef.current?.click()}
                >
                  {uploading ? "上传中..." : "重新上传"}
                </Button>
              </CardContent>
            </Card>
          ) : (
            <label className={cn(
              "flex flex-col items-center gap-3 px-5 py-8 bg-card border-2 border-dashed border-[color:var(--sig-line-2)] rounded-[6px] cursor-pointer transition-all text-sm text-dim hover:border-primary/50 hover:bg-card/80",
              (uploading || loading) && "opacity-50 pointer-events-none"
            )}>
              <div className="w-12 h-12 rounded-[6px] bg-secondary flex items-center justify-center">
                <FileText size={24} className="text-dim" />
              </div>
              <div className="text-center space-y-1">
                <div className="font-medium text-text">{uploading ? "正在上传..." : "点击上传简历（PDF）"}</div>
                <div className="text-xs text-dim">支持文字版 PDF，文件大小不超过 30MB</div>
              </div>
              <input type="file" accept=".pdf,application/pdf" className="hidden" onChange={handleUpload} disabled={uploading || loading} />
            </label>
          )}
        </div>
      )}

      {/* Topic selection */}
      {!pageLoading && mode === "topic_drill" && (() => {
        const allEntries = Object.entries(topics);
        const enabledEntries = allEntries.filter(([, info]) => info?.enabled !== false);
        const disabledCount = allEntries.length - enabledEntries.length;
        return (
          <div className="w-full animate-fade-in">
            <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
              <div className="flex items-center gap-2">
                <Zap size={18} className="text-green" />
                <span className="text-lg font-semibold">选择训练领域</span>
              </div>
              {disabledCount > 0 && (
                <div className="text-xs text-dim flex items-center gap-1.5">
                  <span>已隐藏 {disabledCount} 个未启用训练的领域</span>
                  <Link to="/knowledge" className="text-primary hover:underline">
                    去知识库管理
                  </Link>
                </div>
              )}
            </div>
            <div className="grid grid-cols-3 gap-2 mb-4 md:flex md:flex-wrap" role="group" aria-label="训练时长">
              {[5, 10, 15].map((count) => {
                const tierLabel = count === 5 ? "短自测" : count === 10 ? "标准训练" : "深入练习";
                return (
                  <Button
                    key={count}
                    size="sm"
                    variant={questionCount === count ? "default" : "outline"}
                    aria-pressed={questionCount === count}
                    disabled={isStreaming}
                    className="h-auto min-h-[52px] py-2 px-1.5 flex-col gap-0.5 whitespace-normal text-center md:h-8 md:min-h-0 md:py-0 md:px-4 md:flex-row md:gap-1.5 md:whitespace-nowrap"
                    onClick={() => {
                      resetStreaming();
                      setQuestionCount(count);
                    }}
                  >
                    <span className="text-xs font-medium">{tierLabel}</span>
                    <span className="hidden md:inline">·</span>
                    <span className="text-[11px] md:text-xs opacity-85 md:opacity-100">{count} 题 / 约 {count * 3} 分钟</span>
                  </Button>
                );
              })}
            </div>
            {enabledEntries.length === 0 ? (
              <Card interactive={false} className="mb-8 border-dashed">
                <CardContent className="p-6 text-center space-y-2">
                  <p className="text-sm font-medium text-text">暂无已启用参与训练的知识领域</p>
                  <p className="text-xs text-dim">
                    你可以在自有知识库中开启需要训练的领域开关，已停用领域的文档与历史记录均会保留。
                  </p>
                  <div className="pt-2">
                    <Button asChild size="sm" variant="outline">
                      <Link to="/knowledge">前往自有知识库开启</Link>
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ) : (
              <div className="grid grid-cols-2 md:grid-cols-[repeat(auto-fill,minmax(220px,1fr))] gap-2.5 md:gap-3 mb-6 md:mb-8 stagger-children">
                {enabledEntries.map(([key, info]) => {
                  const readiness = topicReadiness[key];
                  const stateMeta = readiness?.index_state ? INDEX_STATE_META[readiness.index_state] : null;
                  return (
                  <div key={key} className="relative flex flex-col gap-1">
                    <TopicCard
                      topicKey={key}
                      name={info.name || (key === "resume_gaps" ? "简历补充知识" : key)}
                      icon={info.icon}
                      selected={selectedTopic === key}
                      mastery={profile?.topic_mastery?.[key]?.score}
                      lastAssessed={profile?.topic_mastery?.[key]?.last_assessed}
                      dueCount={dueReviews.filter(item => item.topic === key).length}
                      onClick={() => {
                        if (selectedTopic !== key) resetStreaming();
                        setSelectedTopic(key);
                      }}
                    />
                    {(stateMeta || key === "resume_gaps") && (
                      <div className="flex flex-wrap items-center justify-between gap-1 px-1 text-[10px]">
                        {stateMeta && <span className="text-dim">索引状态</span>}
                        <div className="flex items-center gap-1 flex-wrap ml-auto justify-end">
                          {key === "resume_gaps" && (
                            <span
                              title="由简历缺口 AI 补写的知识模块"
                              className="sig-badge border border-orange/35 bg-orange/10 text-orange text-[10px] py-0 px-1.5"
                            >
                              AI 补全
                            </span>
                          )}
                          {stateMeta && (
                            <span className={cn("sig-badge border text-[10px] py-0 px-1.5", stateMeta.className)}>
                              {stateMeta.label}
                              {readiness.index_state === "queued" && readiness.queue_position != null && readiness.queue_position > 1
                                ? ` · 前面 ${readiness.queue_position - 1} 个`
                                : ""}
                            </span>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                  );
                })}
              </div>
            )}
            {selectedTopic && topicReadiness[selectedTopic]?.index_state && topicReadiness[selectedTopic].index_state !== "ready" && (
              <div className="mb-4 rounded-md border border-orange/35 bg-orange/10 px-3 py-2 text-xs text-orange">
                当前领域索引状态：{INDEX_STATE_META[topicReadiness[selectedTopic].index_state!]?.label}。
                {topicReadiness[selectedTopic].index_state === "failed"
                  ? "向量索引构建失败，本次出题将先尝试关键词检索，可在知识库页面重试重建。"
                  : "向量索引正在后台准备，本次出题会先使用关键词检索。"}
              </div>
            )}
          </div>
        );
      })()}

      {/* Streaming progress */}
      {isStreaming && (
        <Card className="w-full mb-6 animate-fade-in">
          <CardContent className="p-4 md:p-5 space-y-3">
            <div className="flex items-center gap-2">
              <div className="flex gap-1.5">
                <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse" />
                <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse [animation-delay:0.2s]" />
                <div className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse [animation-delay:0.4s]" />
              </div>
              <span className="text-sm font-medium">
                AI 正在出题... ({streamingQuestions.length}/{questionCount})
              </span>
            </div>

            <PipelineTimeline stages={pipelineStages} />
            {pipelineStages.retrieve?.rag_metrics && (
              <RAGMetricsPanel metrics={pipelineStages.retrieve.rag_metrics} />
            )}

            {streamingQuestions.length > 0 && (
              <>
                <div className="sig-progress">
                  <div className="sig-progress-fill" style={{ width: `${Math.min(100, streamingQuestions.length / questionCount * 100)}%` }} />
                </div>
                <div className="flex flex-col gap-1.5">
                  {streamingQuestions.map((q) => (
                    <div key={q.id} className="flex items-center gap-2 text-[13px] text-dim animate-fade-in">
                      <Badge variant="outline" className="text-xs shrink-0">{formatQuestionLabel(q.id)}</Badge>
                      <span className="truncate">{q.question}</span>
                    </div>
                  ))}
                </div>
              </>
            )}
          </CardContent>
        </Card>
      )}

      {/* Ready to start — 出题完成后等用户确认 */}
      {readyToStart && (
        <Card className="w-full mb-6 animate-fade-in">
          <CardContent className="p-4 md:p-5 space-y-3">
            <QuestionQualityNotice quality={readyToStart.quality} />
            <div className="flex items-center gap-2">
              <CheckCircle2 size={18} style={{ color: "var(--sig-success)" }} />
              <span className="text-sm font-medium">
                出题完成 · {readyToStart.questions.length} 道题已准备就绪
              </span>
            </div>

            <PipelineTimeline stages={pipelineStages} />
            {pipelineStages.retrieve?.rag_metrics && (
              <RAGMetricsPanel metrics={pipelineStages.retrieve.rag_metrics} />
            )}

            <div className="flex items-center gap-2 text-[12px] text-dim flex-wrap">
              <span className="mr-1">难度分布：</span>
              {(() => {
                const dist = readyToStart.questions.reduce(
                  (acc, q) => {
                    const d = q.difficulty ?? 3;
                    if (d <= 2) acc.easy++;
                    else if (d === 3) acc.medium++;
                    else acc.hard++;
                    return acc;
                  },
                  { easy: 0, medium: 0, hard: 0 },
                );
                return (
                  <>
                    <Badge variant="outline" className="font-mono">简单 {dist.easy}</Badge>
                    <Badge variant="outline" className="font-mono">中等 {dist.medium}</Badge>
                    <Badge variant="outline" className="font-mono">困难 {dist.hard}</Badge>
                  </>
                );
              })()}
            </div>

            <Button
              variant="cta"
              size="lg"
              className="w-full"
              onClick={() => {
                const payload = readyToStart;
                setReadyToStart(null);
                navigate(`/interview/${payload.session_id}`, {
                  state: {
                    session_id: payload.session_id,
                    mode: payload.mode,
                    topic: payload.topic,
                    questions: payload.questions,
                    quality: payload.quality,
                  },
                });
              }}
            >
              开始答题 <ArrowRight size={16} aria-hidden="true" />
            </Button>
          </CardContent>
        </Card>
      )}

      {/* Start button */}
      {mode && !readyToStart && (
        <div className="w-[calc(100%+2rem)] sticky bottom-0 z-10 -mx-4 px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom,0px))] bg-[color:color-mix(in_srgb,var(--sig-bg)_94%,transparent)] backdrop-blur-md border-t border-[color:var(--sig-line)] md:w-full md:static md:mx-0 md:p-0 md:bg-transparent md:backdrop-blur-none md:border-0 animate-fade-in-up">
          <Button
            variant="cta"
            size="xl"
            className="w-full"
            aria-label={mode === "topic_drill" && !isStreaming && !loading ? "开始面试" : undefined}
            disabled={!canStart || loading || uploading || pageLoading || !!loadError}
            onClick={handleStart}
          >
            {isStreaming
              ? `出题中 (${streamingQuestions.length}/${questionCount})...`
              : loading
                ? (startProgress || "正在初始化面试...")
                : mode === "job_prep"
                  ? "进入 JD 备面"
                  : mode === "knowledge_training"
                    ? "进入知识训练"
                    : mode === "topic_drill"
                      ? "开始专项训练"
                      : "开始面试"}
          </Button>
        </div>
      )}
      </div>
    </div>
  );
}
